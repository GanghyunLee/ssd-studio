"""Small SELECT dialect. Only the checked, regenerated statement is approved."""

import re
from collections.abc import Callable
from datetime import date
from typing import ClassVar

import sqlglot
from sqlglot import TokenType, exp
from sqlglot.generators.oracle import OracleGenerator
from sqlglot.optimizer.normalize_identifiers import normalize_identifiers
from sqlglot.optimizer.scope import Scope, traverse_scope

from ssd_studio.errors import InvalidRequestError
from ssd_studio.services.db_models import DbEngine, DbParameter, OracleScope

MAX_ROWS = 1_000
# Prefer a short, explicit grammar over categorizing every vendor extension.
# Anonymous functions, commands, INTO, parameters, locks and hints are absent.
_ALLOWED = frozenset(
    [
        "select",
        "distinct",
        "from",
        "table",
        "tablealias",
        "join",
        "where",
        "group",
        "having",
        "order",
        "ordered",
        "limit",
        "offset",
        "fetch",
        "limitoptions",
        "subquery",
        "exists",
        "with",
        "cte",
        "identifier",
        "column",
        "star",
        "alias",
        "literal",
        "null",
        "boolean",
        "paren",
        "and",
        "or",
        "not",
        "eq",
        "neq",
        "gt",
        "gte",
        "lt",
        "lte",
        "is",
        "in",
        "like",
        "between",
        "add",
        "sub",
        "mul",
        "div",
        "neg",
        "count",
        "avg",
        "sum",
        "min",
        "max",
        "round",
        "abs",
        "lower",
        "upper",
        "coalesce",
        "case",
        "if",
        "cast",
        "datatype",
        "datestrtodate",
        "strtodate",
    ]
)


def _invalid(
    reason: str = "SQL 구문을 확인하세요. 읽기 전용 SELECT 한 문장만 지원합니다.",
) -> InvalidRequestError:
    return InvalidRequestError(reason, code="db_sql_invalid")


def _unsupported(node: exp.Expr) -> InvalidRequestError:
    # Only report parser positions and known syntax, never user identifiers or literals.
    if isinstance(node, exp.Lock):
        return _invalid("행 잠금을 지원하지 않습니다. FOR UPDATE 등 잠금 절을 제거하세요.")
    if isinstance(node, exp.Into):
        return _invalid("INTO 절을 제거하고 SQL 결과 내보내기를 사용하세요.")
    if isinstance(node, exp.Window):
        return _invalid("OVER를 사용하는 윈도 함수는 지원하지 않습니다.")
    if isinstance(node, exp.Placeholder):
        return _invalid("값이 지정되지 않은 파라미터가 있습니다. 값을 입력하세요.")
    if isinstance(node, exp.Func):
        position = ""
        if "line" in node.meta and "col" in node.meta:
            position = f"{node.meta['line']}행 {node.meta['col']}열 부근에 "
        if node.key in {"year", "month", "day", "extract", "tochar", "timetostr"}:
            return _invalid(
                f"{position}지원하지 않는 날짜 함수가 있습니다. "
                "기간을 조회하려면 날짜 열을 DATE 'YYYY-MM-DD'와 직접 비교하세요."
            )
        return _invalid(
            f"{position}지원하지 않는 함수가 있습니다. "
            "원본 열이나 COUNT, SUM, AVG, MIN, MAX, COALESCE 등을 사용하세요."
        )
    return _invalid("지원하지 않는 SELECT 구문입니다. 조회 열과 조건을 확인하세요.")


def _literal(parameter: DbParameter) -> exp.Expr:
    value = parameter.value
    if parameter.type == "text":
        return exp.Literal.string(value)
    if parameter.type == "date":
        if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
            raise _invalid()
        date.fromisoformat(value)
        return exp.DateStrToDate(this=exp.Literal.string(value))
    if len(value) > 64 or not re.fullmatch(r"-?[0-9]+(?:\.[0-9]+)?", value):
        raise _invalid()
    magnitude = exp.Literal.number(value.removeprefix("-"))
    return exp.Neg(this=magnitude) if value.startswith("-") else magnitude


def _placeholders(
    engine: DbEngine, sql: str, parameters: dict[str, DbParameter]
) -> tuple[str, dict[str, DbParameter]]:
    """Rename only tokens, never strings. Keyword names like :from must parse too."""
    replacements: dict[str, DbParameter] = {}
    used: set[str] = set()
    chunks: list[str] = []
    start = 0
    value_chars = 0
    for token in sqlglot.tokenize(sql, read=engine):
        if token.token_type != TokenType.COLON:
            continue
        match = re.match(r"[A-Za-z_][A-Za-z_0-9]*", sql[token.end + 1 :])
        if not match or len(name := match.group()) > 64 or name not in parameters:
            raise _invalid()
        used.add(name)
        value_chars += len(parameters[name].value)
        if value_chars > 16_384:
            raise _invalid()
        key = f"dbp{len(replacements)}"
        replacements[key] = parameters[name]
        chunks.extend((sql[start : token.end + 1], key))
        start = token.end + 1 + len(name)
    if used != parameters.keys() or len(used) > 32:
        raise _invalid()
    chunks.append(sql[start:])
    return "".join(chunks), replacements


def _bind(query: exp.Select, replacements: dict[str, DbParameter]) -> None:
    # Identifiers, table names, aliases and structural arguments must never be supplied.
    for node in list(query.find_all(exp.Placeholder)):
        value: exp.Expr = node
        while isinstance(value.parent, exp.Paren):
            value = value.parent
        if not (
            isinstance(value.parent, (exp.Binary, exp.Between, exp.In, exp.Neg, exp.Func))
            or (isinstance(value.parent, exp.Select) and value.arg_key == "expressions")
            or (isinstance(value.parent, exp.Alias) and value.arg_key == "this")
        ):
            raise _invalid()
        node.replace(_literal(replacements.pop(node.name)))
    if replacements:
        raise _invalid()


def _parse(
    engine: DbEngine,
    sql: str,
    parameters: dict[str, DbParameter] | None = None,
    oracle_scope: OracleScope = None,
) -> exp.Select:
    if any(mark in sql for mark in ("/*", "--", "#")):
        raise _invalid("주석 기호(/*, --, #)를 제거하세요. 문자열 안에서도 허용되지 않습니다.")
    if ";" in sql:
        raise _invalid("SELECT 한 문장만 입력하세요. 세미콜론은 문장 끝에만 쓸 수 있습니다.")
    if "\\" in sql or "\x00" in sql:
        raise _invalid("SQL에 역슬래시나 널 문자를 사용할 수 없습니다.")
    if not re.match(r"(?i)^(select|with)\b", sql):
        raise _invalid("SELECT 또는 WITH로 시작하는 읽기 전용 조회만 입력하세요.")
    replacements: dict[str, DbParameter] = {}
    if parameters:
        sql, replacements = _placeholders(engine, sql, parameters)
    statements = sqlglot.parse(sql, read=engine)
    if len(statements) != 1:
        raise _invalid()
    query = statements[0]
    if isinstance(query, exp.SetOperation):
        raise _invalid("UNION, INTERSECT, EXCEPT 등으로 조회를 결합할 수 없습니다.")
    if not isinstance(query, exp.Select):
        raise _invalid()
    if replacements:
        _bind(query, replacements)
    for node in query.walk():
        if node.comments:
            raise _invalid("SQL 주석을 제거하세요.")
        if node.key not in _ALLOWED:
            raise _unsupported(node)
        if isinstance(node, exp.Select) and not node.expressions:
            raise _invalid("SELECT 뒤에 조회할 열을 지정하세요.")
        if (
            isinstance(node, (exp.Table, exp.Column))
            and (node.db or node.catalog)
            and not (
                engine == "oracle"
                and isinstance(node, exp.Table)
                and not node.catalog
                and ((node.db == "SYS" and node.name == "DUAL") or oracle_scope is not None)
            )
        ):
            if isinstance(node, exp.Column):
                raise _invalid("열 참조는 스키마명을 빼고 테이블 별칭.열 이름으로 작성하세요.")
            if engine == "oracle":
                raise _invalid(
                    "스키마·테이블 선택에서 조회 범위를 확인하고 목록의 이름을 사용하세요."
                )
            raise _invalid("현재 MySQL 데이터베이스의 테이블 이름만 사용하세요. DB명은 생략하세요.")
        if isinstance(node, exp.Table) and not isinstance(node.this, exp.Identifier):
            raise _invalid()
        if isinstance(node, exp.Identifier):
            if "@" in node.name:
                raise _invalid("DB 링크는 지원하지 않습니다. 현재 소스의 테이블을 사용하세요.")
            if node.name.upper() in ("NEXTVAL", "CURRVAL"):
                raise _invalid("시퀀스 참조는 지원하지 않습니다. NEXTVAL, CURRVAL을 제거하세요.")
            if not re.fullmatch(r"[\w$ ]+", node.name):
                raise _invalid(
                    "테이블명, 열 이름과 별칭에는 문자, 숫자, 공백, 밑줄, $만 허용됩니다."
                )
        if isinstance(node, exp.LimitOptions) and (
            node.args.get("percent") or node.args.get("with_ties")
        ):
            raise _invalid("행 제한에서 PERCENT와 WITH TIES를 제거하세요.")
        if isinstance(node, exp.Offset) and not (
            isinstance(node.expression, exp.Literal) and node.expression.is_int
        ):
            raise _invalid("OFFSET에 정수를 직접 입력하세요.")
        if isinstance(node, exp.With) and node.args.get("recursive"):
            raise _invalid("재귀 WITH 구문은 지원하지 않습니다.")
        if isinstance(node, exp.DataType) and node.this != exp.DataType.Type.DATE:
            raise _invalid("CAST는 DATE 형식으로만 변환할 수 있습니다.")
    if engine == "oracle" and oracle_scope is not None:
        _check_selection(query, oracle_scope)
    return query


def _check_selection(query: exp.Select, selection: OracleScope) -> None:
    assert selection is not None
    allowed = {item.owner: item.tables for item in selection}
    normalized = normalize_identifiers(query.copy(), dialect="oracle")
    for scope in traverse_scope(normalized):
        for _, source in scope.selected_sources.values():
            if not isinstance(source, exp.Table):
                continue  # CTE or subquery, checked in its own scope
            if source.name == "DUAL" and source.db in ("", "SYS"):
                continue
            if source.db not in allowed:
                raise InvalidRequestError(
                    "선택한 스키마와 테이블을 스키마.테이블 형식으로 지정하세요."
                )
            tables = allowed[source.db]
            if tables is not None and source.name not in tables:
                raise InvalidRequestError("조회 범위에 선택한 테이블만 사용할 수 있습니다.")


def _table_name(table: exp.Table) -> str:
    return f"{table.db}.{table.name}" if table.db else table.name


class _OracleGenerator(OracleGenerator):
    # Keep ANSI DATE literals independent of the session's NLS_CALENDAR.
    TRANSFORMS: ClassVar = {
        **OracleGenerator.TRANSFORMS,
        exp.DateStrToDate: lambda self, node: f"DATE {self.sql(node, 'this')}",
    }


def _dual_constant(value: exp.Expr) -> bool:
    value = value.unnest()
    if isinstance(value, exp.Literal):
        return True
    if isinstance(value, exp.Neg):
        operand = value.this.unnest()
        return isinstance(operand, exp.Literal) and operand.is_number
    if isinstance(value, exp.DateStrToDate) and isinstance(value.this, exp.Literal):
        literal = value.this
        if literal.is_string and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", literal.this):
            date.fromisoformat(literal.this)
            return True
    return False


def _oracle_dual(query: exp.Select) -> None:
    """A single constant SELECT may use Oracle's own DUAL, never a local synonym."""
    for table in query.find_all(exp.Table):
        if table.name.upper() == "DUAL":
            if (
                table.db not in ("", "SYS")
                or not isinstance(table.parent, exp.From)
                or table.parent.parent is not query
                or query.args.get("joins")
                or query.args.get("with_")
                or query.find(exp.Column, exp.Star, exp.Subquery)
                or any(not _dual_constant(item.unalias()) for item in query.expressions)
            ):
                raise _invalid("Oracle DUAL은 숫자, 문자열, 날짜 상수만 조회할 수 있습니다.")
            table.set("db", exp.to_identifier("SYS"))
            table.set("this", exp.to_identifier("DUAL"))


def _oracle_scope(
    scope: Scope,
    tables: dict[str, set[str]],
    outputs: dict[Scope, set[str]],
) -> set[str]:
    """Only verified source columns and bare ORDER BY projection aliases resolve."""
    select = scope.expression
    if not isinstance(select, exp.Select) or scope.outer_columns:
        raise _invalid()
    sources: dict[str, set[str]] = {}
    for alias, (_, source) in scope.selected_sources.items():
        if isinstance(source, Scope):
            sources[alias] = outputs[source]
        elif source.db == "SYS" and source.name == "DUAL":
            sources[alias] = set()
        elif _table_name(source) in tables:
            sources[alias] = tables[_table_name(source)]
        else:
            raise _invalid("Oracle에서 테이블을 확인할 수 없습니다. 조회 범위와 권한을 확인하세요.")
    # Reject unusual source structures instead of trusting a partially resolved scope.
    joins = select.args.get("joins") or []
    if len(sources) != int(bool(select.args.get("from_"))) + len(joins):
        raise _invalid()
    source_columns = list(sources.values())
    for index, join_node in enumerate(joins, start=1):
        for name in join_node.args.get("using") or ():
            if name.name not in source_columns[index] or not any(
                name.name in columns for columns in source_columns[:index]
            ):
                raise _invalid("JOIN 양쪽 테이블에 USING에 지정한 열이 있는지 확인하세요.")
    aliases = {item.alias for item in select.expressions if item.alias}
    for column in scope.find_all(exp.Column):
        if (
            not column.table
            and column.name in aliases
            and isinstance(column.parent, exp.Ordered)
            and column.parent.parent is select.args.get("order")
        ):
            continue
        visible = sources
        join = column.find_ancestor(exp.Join, exp.Select)
        if isinstance(join, exp.Join):
            visible = dict(list(sources.items())[: joins.index(join) + 2])
        if column.table:
            if column.table not in visible or (
                not column.is_star and column.name not in visible[column.table]
            ):
                raise _invalid(
                    "Oracle에서 열을 확인할 수 없습니다. 테이블 별칭과 열 이름을 확인하세요."
                )
        elif not any(column.name in names for names in visible.values()):
            if column.name == "ROWNUM":
                raise _invalid(
                    "ROWNUM 대신 쿼리 끝에 FETCH FIRST 10 ROWS ONLY처럼 행 수를 지정하세요."
                )
            raise _invalid(
                "Oracle에서 열을 확인할 수 없습니다. 스키마에 표시된 열 이름을 사용하세요."
            )
    # A derived table exposes its projected names, never every column of its inputs.
    names = set(aliases)
    for item in select.expressions:
        if isinstance(item, exp.Star):
            for columns in sources.values():
                names.update(columns)
        elif isinstance(item, exp.Column):
            if item.is_star:
                names.update(sources[item.table])
            else:
                names.add(item.name)
    return names


def check_oracle_references(
    sql: str, load: Callable[[list[str]], dict[str, set[str]]], oracle_scope: OracleScope = None
) -> None:
    """Reject unknown names that Oracle might interpret as parameterless functions."""
    query = normalize_identifiers(
        _parse("oracle", sql, oracle_scope=oracle_scope), dialect="oracle"
    )
    scopes = traverse_scope(query)
    names = {
        _table_name(source)
        for scope in scopes
        for _, source in scope.selected_sources.values()
        if isinstance(source, exp.Table) and not (source.db == "SYS" and source.name == "DUAL")
    }
    if len(names) > 64:
        raise _invalid("Oracle 쿼리 한 문장에 테이블을 최대 64개까지 지정할 수 있습니다.")
    if len(scopes) != len(list(query.find_all(exp.Select))):
        raise _invalid()
    tables = load(sorted(names)) if names else {}
    outputs: dict[Scope, set[str]] = {}
    for scope in scopes:
        outputs[scope] = _oracle_scope(scope, tables, outputs)


def validate_sql(
    engine: DbEngine,
    sql: str,
    *,
    export: bool = False,
    parameters: dict[str, DbParameter] | None = None,
    oracle_scope: OracleScope = None,
) -> str:
    """Only interactive grids need the overflow probe. Keep explicit export limits."""
    if len(sql) > 16_384:
        raise _invalid()
    try:
        query = _parse(engine, sql.strip().removesuffix(";").strip(), parameters, oracle_scope)
        if engine == "oracle":
            _oracle_dual(query)
        limit = query.args.get("limit")
        count = limit and (limit.args.get("count") or limit.expression)
        if limit and not (isinstance(count, exp.Literal) and count.is_int):
            raise _invalid("행 제한에는 정수를 직접 입력하세요.")
        if (
            export
            and engine == "mysql"
            and any(
                node.args.get("offset") and not node.args.get("limit")
                for node in query.find_all(exp.Select, exp.Subquery)
            )
        ):
            raise _invalid("MySQL에서 OFFSET을 사용해 내보내려면 LIMIT도 지정하세요.")
        if not export and (not count or int(count.this) > MAX_ROWS + 1):
            query = query.limit(MAX_ROWS + 1)
        if engine == "oracle":
            rendered = _OracleGenerator(
                dialect=engine, unsupported_level=sqlglot.ErrorLevel.RAISE
            ).generate(query)
        else:
            rendered = query.sql(dialect=engine, unsupported_level=sqlglot.ErrorLevel.RAISE)
        if len(rendered) > 16_384:
            raise _invalid()
        # Dialect generators can rewrite expressions. Recheck the actual bytes
        # to be submitted, including generated identifiers and function calls.
        _parse(engine, rendered, oracle_scope=oracle_scope)
        return rendered
    except InvalidRequestError:
        raise
    except Exception:
        # Parser errors can include the whole input and dialect-specific excerpts.
        raise _invalid() from None
