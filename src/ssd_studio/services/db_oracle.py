"""Oracle catalog statements for a source with an explicit owner/table selection."""

from typing import Any

from ssd_studio.services.db_models import DbCatalog, OracleSelection


def binary(expr: str) -> str:
    return f"NLSSORT({expr}, 'NLS_SORT=BINARY')"


def same(left: str, right: str) -> str:
    return f"{left} = {right} AND {binary(left)} = {binary(right)}"


# A qualified catalog name has exactly one separator, including for quoted names.
_NAMES = "INSTR(OWNER, '.') = 0 AND INSTR(TABLE_NAME, '.') = 0"


def catalog(
    cursor: Any, owner: str | None, search: str, offset: int, table_search: str
) -> DbCatalog:
    column = "OWNER" if owner is None else "TABLE_NAME"
    params: dict[str, str | int] = {"skip_rows": offset}
    own = "" if owner is None else f", CASE WHEN {same('OWNER', 'USER')} THEN 1 ELSE 0 END"
    sql = f"SELECT {column}{own} FROM SYS.ALL_TABLES WHERE {_NAMES}"
    if owner is not None:
        sql += f" AND {same('OWNER', ':owner')}"
        params["owner"] = owner
    if search:
        sql += f" AND INSTR(LOWER({column}), LOWER(:search)) > 0"
        params["search"] = search
    if table_search:
        sql += " AND INSTR(LOWER(TABLE_NAME), LOWER(:table_search)) > 0"
        params["table_search"] = table_search
    if owner is None:
        sql += f" GROUP BY OWNER, {binary('OWNER')}"
    sql += f" ORDER BY {binary(column)} OFFSET :skip_rows ROWS FETCH NEXT 101 ROWS ONLY"
    cursor.execute(sql, params)
    rows = cursor.fetchmany(101)
    return DbCatalog(
        names=[row[0] for row in rows[:100]],
        truncated=len(rows) > 100,
        own_schema=owner is not None and bool(rows) and rows[0][1] == 1,
    )


def selected(scope: tuple[OracleSelection, ...]) -> tuple[str, dict[str, str]]:
    """Filter before sorting, limiting or joining, including both ends of a foreign key."""
    params: dict[str, str] = {}
    predicates = []
    for i, item in enumerate(scope):
        params[f"o{i}"] = item.owner
        clause = same("OWNER", f":o{i}")
        if item.tables is not None:
            binds = []
            for j, table in enumerate(item.tables):
                key = f"t{i}_{j}"
                params[key] = table
                binds.append(binary(f":{key}"))
            clause += f" AND {binary('TABLE_NAME')} IN ({', '.join(binds)})"
        predicates.append(f"({clause})")
    where = " OR ".join(predicates) or "1 = 0"
    return (
        "WITH picked AS (SELECT OWNER, TABLE_NAME, OWNER || '.' || TABLE_NAME AS full_name "
        f"FROM SYS.ALL_TABLES WHERE {_NAMES} AND ({where})) ",
        params,
    )


def _join(left: str, right: str) -> str:
    return (
        same(f"{left}.OWNER", f"{right}.OWNER")
        + " AND "
        + same(f"{left}.TABLE_NAME", f"{right}.TABLE_NAME")
    )


COLUMNS = f" FROM picked t JOIN SYS.ALL_TAB_COLUMNS c ON {_join('t', 'c')}"
COMMENTS = (
    f" LEFT JOIN SYS.ALL_COL_COMMENTS cc ON {_join('t', 'cc')}"
    f" AND {same('cc.COLUMN_NAME', 'c.COLUMN_NAME')}"
)
TABLE_COMMENTS = (
    f" LEFT JOIN SYS.ALL_TAB_COMMENTS tc ON {_join('t', 'tc')} AND tc.TABLE_TYPE='TABLE'"
)
TARGET = same("t.full_name", ":target")


def columns(
    cursor: Any, scope: tuple[OracleSelection, ...], names: list[str]
) -> dict[str, set[str]]:
    # Only look up the referenced pairs, even when whole schemas are selected.
    requested = []
    for item in scope:
        tables = tuple(
            name.split(".", 1)[1]
            for name in names
            if name.startswith(item.owner + ".")
            and (item.tables is None or name.split(".", 1)[1] in item.tables)
        )
        if tables:
            requested.append(OracleSelection(owner=item.owner, tables=tables))
    prefix, params = selected(tuple(requested))
    cursor.execute(
        f"{prefix}SELECT t.full_name, c.COLUMN_NAME{COLUMNS} WHERE c.COLUMN_ID IS NOT NULL",
        params,
    )
    result: dict[str, set[str]] = {}
    for name, column in cursor.fetchmany(64_000):
        result.setdefault(name, set()).add(column)
    return result


KEYS = f"""
SELECT k.CONSTRAINT_NAME, c.POSITION, c.COLUMN_NAME, k.CONSTRAINT_TYPE,
       CASE WHEN {same("k.INDEX_OWNER", "t.OWNER")} THEN k.INDEX_NAME END AS INDEX_NAME
FROM picked t JOIN SYS.ALL_CONSTRAINTS k ON {_join("k", "t")}
LEFT JOIN SYS.ALL_CONS_COLUMNS c ON {_join("k", "c")}
 AND {same("c.CONSTRAINT_NAME", "k.CONSTRAINT_NAME")}
WHERE {TARGET} AND k.CONSTRAINT_TYPE IN ('P', 'U')
ORDER BY k.CONSTRAINT_TYPE, {binary("k.CONSTRAINT_NAME")}, c.POSITION"""

INDEXES = f"""
SELECT i.INDEX_NAME, c.COLUMN_POSITION,
       CASE WHEN i.JOIN_INDEX = 'NO'
             AND i.INDEX_TYPE IN ('NORMAL', 'NORMAL/REV', 'BITMAP', 'IOT - TOP')
            THEN c.COLUMN_NAME END AS COLUMN_NAME,
       i.UNIQUENESS, c.DESCEND
FROM picked t JOIN SYS.ALL_INDEXES i ON {_join("i", "t")} AND {same("i.TABLE_OWNER", "t.OWNER")}
LEFT JOIN SYS.ALL_IND_COLUMNS c ON {same("c.INDEX_OWNER", "i.OWNER")}
 AND {same("c.TABLE_OWNER", "t.OWNER")} AND {same("c.TABLE_NAME", "t.TABLE_NAME")}
 AND {same("c.INDEX_NAME", "i.INDEX_NAME")}
WHERE {TARGET}
ORDER BY {binary("i.INDEX_NAME")}, c.COLUMN_POSITION"""

RELATIONS = f"""
SELECT t.full_name, c.COLUMN_NAME, r.full_name AS ref_name,
       p.COLUMN_NAME AS ref_column, c.CONSTRAINT_NAME
FROM picked t JOIN SYS.ALL_CONSTRAINTS f ON {_join("t", "f")}
JOIN SYS.ALL_CONS_COLUMNS c ON {_join("f", "c")}
 AND {same("c.CONSTRAINT_NAME", "f.CONSTRAINT_NAME")}
JOIN SYS.ALL_CONS_COLUMNS p ON {same("p.OWNER", "f.R_OWNER")}
 AND {same("p.CONSTRAINT_NAME", "f.R_CONSTRAINT_NAME")} AND p.POSITION = c.POSITION
JOIN picked r ON {_join("p", "r")}
WHERE f.CONSTRAINT_TYPE = 'R'"""
