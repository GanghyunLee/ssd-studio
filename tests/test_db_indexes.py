"""Index discovery uses only catalog rows, never an approved-query cursor."""

from unittest.mock import call, patch

import pytest

from ssd_studio.errors import InvalidRequestError, UnavailableError
from ssd_studio.services import db_driver as driver
from ssd_studio.services.db_models import DbEngine, DbIndexColumn, DbKey

from .test_db_driver import ORACLE_SCOPE, network, source

pytestmark = pytest.mark.parametrize("engine", ["mysql", "oracle"])


@pytest.mark.parametrize("composite", [False, True])
def test_ordered_keys_and_separate_backing_indexes(engine: DbEngine, composite: bool) -> None:
    table = "Order'--_이력"
    mysql = engine == "mysql"
    pk, uk = ("PRIMARY KEY", "UNIQUE") if mysql else ("P", "U")
    pk_name = "PRIMARY" if mysql else "PK"
    pk_index = "PRIMARY" if mysql else "IDX_PK"
    unique, ordinary = (0, 1) if mysql else ("UNIQUE", "NONUNIQUE")
    asc, desc = ("A", "D") if mysql else ("ASC", "DESC")
    pk_columns = ["TENANT", "ID"] if composite else ["ID"]
    uk_columns = ["LOT", "CODE"] if composite else ["CODE"]
    with patch.object(driver, "_connect") as connect:
        conn = connect.return_value
        cursor = conn.cursor.return_value
        cursor.__iter__.return_value = [(table,)]
        cursor.fetchmany.side_effect = [
            [(pk_name, i, col, pk, pk_index) for i, col in enumerate(pk_columns, 1)]
            + [("UK", i, col, uk, "UK") for i, col in enumerate(uk_columns, 1)],
            [
                ("BY_DATE", 1, "TENANT", ordinary, asc),
                ("BY_DATE", 2, "DATE", ordinary, desc),
                ("OTHER", 1, "CODE", unique, None),
                *[(pk_index, i, col, unique, asc) for i, col in enumerate(pk_columns, 1)],
                *[("UK", i, col, unique, asc) for i, col in enumerate(uk_columns, 1)],
            ],
        ]
        result = driver.inspect_indexes(source(engine), network(), table)
    assert result.table == table and result.engine == engine and not result.truncated
    assert result.primary_key == DbKey(name=pk_name, columns=pk_columns, index_name=pk_index)
    assert result.unique_keys == [DbKey(name="UK", columns=uk_columns, index_name="UK")]
    assert [idx.name for idx in result.indexes] == ["BY_DATE", "OTHER", pk_index, "UK"]
    assert [idx.unique for idx in result.indexes] == [False, True, True, True]
    assert result.indexes[0].columns == [
        DbIndexColumn(column="TENANT", direction="ASC"),
        DbIndexColumn(column="DATE", direction="DESC"),
    ]
    assert result.indexes[1].columns[0].direction is None
    reads = [c.args for c in cursor.execute.call_args_list if c.args[0].startswith("SELECT")]
    assert len(reads) == 3
    for sql, params in reads:
        assert params == (table,) and table not in sql
        assert ("DATABASE()" if mysql else ORACLE_SCOPE) in sql
    keys, indexes = reads[1][0], reads[2][0]
    for sql in (keys, indexes):
        assert sql.index("TABLE_NAME", sql.index("WHERE")) < sql.index("ORDER BY")
        assert sql.endswith("LIMIT 1001" if mysql else "FETCH FIRST 1001 ROWS ONLY")
    if mysql:
        assert "information_schema.TABLE_CONSTRAINTS" in keys
        assert all(
            "information_schema.STATISTICS" in q and "SUB_PART IS NULL" in q and "SEQ_IN_INDEX" in q
            for q in (keys, indexes)
        )
        assert "NON_UNIQUE" in indexes and "COLLATION" in indexes
    else:
        assert "SYS.USER_CONSTRAINTS" in keys and "SYS.USER_CONS_COLUMNS" in keys
        assert "c.POSITION" in keys and "NLSSORT(k.CONSTRAINT_NAME," in keys
        assert "SYS.USER_INDEXES" in indexes and "SYS.ALL_IND_COLUMNS" in indexes
        for sql, alias in ((keys, "k"), (indexes, "i")):
            assert (
                f"NLSSORT({alias}.TABLE_NAME, 'NLS_SORT=BINARY') = NLSSORT(:1, 'NLS_SORT=BINARY')"
            ) in sql
        for owner in ("k.INDEX_OWNER", "c.INDEX_OWNER", "c.TABLE_OWNER", "i.TABLE_OWNER"):
            assert f"NLSSORT({owner}, 'NLS_SORT=BINARY') = NLSSORT(USER, 'NLS_SORT=BINARY')" in (
                keys if owner.startswith("k.") else indexes
            )
        assert "ORDER BY NLSSORT(i.INDEX_NAME," in indexes
        assert "i.INDEX_TYPE IN" in indexes and "FUNCTION-BASED" not in indexes
        assert "i.JOIN_INDEX = 'NO'" in indexes
        assert "c.COLUMN_POSITION" in indexes and "c.DESCEND" in indexes
    assert cursor.fetchmany.call_args_list == [call(1001), call(1001)]
    conn.rollback.assert_called_once()
    conn.close.assert_called_once()


@pytest.mark.parametrize("boundary", [True, False])
def test_limits_drop_only_incomplete_groups(engine: DbEngine, boundary: bool) -> None:
    with patch.object(driver, "_connect") as connect, patch.object(driver, "MAX_ROWS", 3):
        cursor = connect.return_value.cursor.return_value
        cursor.__iter__.return_value = [("T",)]
        parts = [
            ("A", 1, "X"),
            ("A", 2, "Y"),
            ("B", 1, "X"),
            ("C", 1, "Z") if boundary else ("B", 2, "Z"),
        ]
        cursor.fetchmany.side_effect = [
            [(*part, "UNIQUE" if engine == "mysql" else "U", part[0]) for part in parts],
            [(*part, 0 if engine == "mysql" else "UNIQUE", None) for part in parts],
        ]
        result = driver.inspect_indexes(source(engine), network(), "T")
        assert cursor.fetchmany.call_args_list == [call(4), call(4)]
    assert result.truncated and result.primary_key is None
    expected = ["A", "B"] if boundary else ["A"]
    assert [key.name for key in result.unique_keys] == expected
    assert [index.name for index in result.indexes] == expected


def test_unsupported_or_missing_members_never_look_like_whole_columns(engine: DbEngine) -> None:
    with patch.object(driver, "_connect") as connect:
        cursor = connect.return_value.cursor.return_value
        cursor.__iter__.return_value = [("T",)]
        # SQL maps prefix and expression members to NULL, retaining their group.
        cursor.fetchmany.side_effect = [
            [("PK", 1, "X", "P", "I"), ("PK", 2, None, "P", "I")],
            [
                ("I", 1, "X", 0, "A"),
                ("I", 2, None, 0, "A"),
                ("J", 2, "Y", 0, None),
                ("K", 1, "Z", None, "unknown"),
            ],
        ]
        result = driver.inspect_indexes(source(engine), network(), "T")
    assert result.truncated and result.primary_key is None and not result.unique_keys
    assert [index.name for index in result.indexes] == ["K"]
    assert result.indexes[0].unique is None and result.indexes[0].columns[0].direction is None


def test_no_keys_is_distinct_from_missing_table_or_denied_catalog(engine: DbEngine) -> None:
    with patch.object(driver, "_connect") as connect:
        cursor = connect.return_value.cursor.return_value
        cursor.__iter__.return_value = [("t",)]
        with pytest.raises(InvalidRequestError):
            driver.inspect_indexes(source(engine), network(), "T")
        cursor.fetchmany.assert_not_called()
        cursor.__iter__.return_value = [("T",)]
        cursor.fetchmany.side_effect = [[], [], [], RuntimeError("private diagnostic")]
        result = driver.inspect_indexes(source(engine), network(), "T")
        assert not result.truncated and result.primary_key is None
        assert not result.unique_keys and not result.indexes
        with pytest.raises(UnavailableError) as error:
            driver.inspect_indexes(source(engine), network(), "T")
        assert "private" not in str(error.value)
