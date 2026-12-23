"""Short-lived, read-only MySQL and Oracle Thin connections for DB Studio."""

import re
import socket
import ssl
from base64 import b64encode
from collections.abc import Iterator
from contextlib import closing, contextmanager
from typing import Any
from urllib.parse import SplitResult, unquote, urlsplit

import oracledb
import pymysql

from ssd_studio.errors import InvalidRequestError, StudioError, UnavailableError
from ssd_studio.services.db_models import (
    DbColumn,
    DbGrid,
    DbNetwork,
    DbRelation,
    DbRelations,
    DbResult,
    DbSchema,
    DbSourceInput,
)
from ssd_studio.services.db_sql import MAX_ROWS, check_oracle_references, validate_sql

_CONNECT_TIMEOUT = 10
_CALL_TIMEOUT = 30
_MAX_CELL = 4096
_MAX_CHARS = 2_000_000


def _tunnel(source: DbSourceInput, proxy: SplitResult) -> socket.socket:
    assert proxy.hostname
    host = f"[{source.host}]" if ":" in source.host else source.host
    target = f"{host}:{source.port}"
    headers = f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n"
    if proxy.username is not None:
        credentials = f"{unquote(proxy.username)}:{unquote(proxy.password or '')}"
        headers += f"Proxy-Authorization: Basic {b64encode(credentials.encode()).decode()}\r\n"
    sock = socket.create_connection((proxy.hostname, proxy.port or 80), _CONNECT_TIMEOUT)
    try:
        sock.sendall((headers + "\r\n").encode("ascii"))
        # MySQL sends its greeting immediately. A buffered HTTP reader can
        # discard that greeting together with the last CONNECT header.
        with sock.makefile("rb", buffering=0) as response:
            status = response.readline(1024).split()
            if (
                len(status) < 2
                or status[0] not in (b"HTTP/1.0", b"HTTP/1.1")
                or status[1] != b"200"
            ):
                raise UnavailableError("DB 프록시 터널을 연결하지 못했습니다.")
            remaining = 16_384
            while remaining > 0:
                line = response.readline(remaining)
                if line == b"\r\n":
                    return sock
                if not line:
                    break
                remaining -= len(line)
        raise UnavailableError("DB 프록시 응답을 확인할 수 없습니다.")
    except BaseException:
        sock.close()
        raise


def _connect(source: DbSourceInput, network: DbNetwork) -> Any:
    proxy = urlsplit(network.proxy) if network.proxy else None
    if proxy and (proxy.scheme != "http" or not proxy.hostname):
        raise InvalidRequestError("DB 연결에는 HTTP CONNECT 프록시를 사용하세요.")
    context = network.ssl_context if source.tls else None
    if context and (not context.check_hostname or context.verify_mode != ssl.CERT_REQUIRED):
        raise InvalidRequestError("DB 서버 인증서와 호스트 이름 검증이 필요합니다.")
    if source.engine == "mysql":
        # Explicit SSLContext selects REQUIRED in PyMySQL >=1.2.4. Never use
        # the driver's default PREFERRED mode (it allows plaintext fallback).
        connection = pymysql.connect(
            host=source.host,
            port=source.port,
            user=source.username,
            password=source.password.get_secret_value().encode(),
            database=source.database,
            charset="utf8mb4",
            ssl=context,
            ssl_disabled=not source.tls,
            connect_timeout=_CONNECT_TIMEOUT,
            read_timeout=_CALL_TIMEOUT,
            write_timeout=_CALL_TIMEOUT,
            cursorclass=pymysql.cursors.SSCursor,
            local_infile=False,
            defer_connect=True,
        )
        connection.connect(sock=_tunnel(source, proxy) if proxy else None)
        return connection
    if not oracledb.is_thin_mode():
        raise UnavailableError("Oracle Thin 모드가 필요합니다.")
    if proxy and (not source.tls or proxy.username is not None):
        raise InvalidRequestError("Oracle 프록시는 TLS 연결과 인증 없는 HTTP CONNECT만 지원합니다.")
    return oracledb.connect(
        host=source.host,
        port=source.port,
        service_name=source.database,
        user=source.username,
        password=source.password.get_secret_value(),
        protocol="tcps" if source.tls else "tcp",
        ssl_context=context,
        ssl_server_dn_match=True,
        https_proxy=proxy.hostname if proxy else None,
        https_proxy_port=(proxy.port or 80) if proxy else None,
        tcp_connect_timeout=_CONNECT_TIMEOUT,
        retry_count=0,
    )


@contextmanager
def _cursor(source: DbSourceInput, network: DbNetwork) -> Iterator[Any]:
    try:
        with closing(_connect(source, network)) as connection:
            try:
                if source.engine == "oracle":
                    connection.call_timeout = _CALL_TIMEOUT * 1000
                with closing(connection.cursor()) as cursor:
                    if source.engine == "mysql":
                        cursor.execute(f"SET SESSION MAX_EXECUTION_TIME = {_CALL_TIMEOUT * 1000}")
                        cursor.execute("START TRANSACTION READ ONLY")
                    else:
                        cursor.execute("SET TRANSACTION READ ONLY")
                    yield cursor
            finally:
                connection.rollback()
    except StudioError:
        raise
    except Exception:
        # Vendor diagnostics can include SQL, connection details and credentials.
        raise UnavailableError(
            "DB 요청에 실패했습니다. 연결 설정, 읽기 권한, SQL과 제한 시간을 확인하세요.",
            code="db_request_failed",
        ) from None


def test_connection(source: DbSourceInput, network: DbNetwork) -> None:
    with _cursor(source, network) as cursor:
        cursor.execute("SELECT 1" if source.engine == "mysql" else "SELECT 1 FROM SYS.DUAL")
        if cursor.fetchone() is None:
            raise UnavailableError("DB 연결을 확인할 수 없습니다.")


_MYSQL_TABLES = "SELECT TABLE_NAME FROM information_schema.TABLES WHERE TABLE_SCHEMA = DATABASE()"
_ORACLE_TABLES = (
    "SELECT TABLE_NAME FROM SYS.USER_TABLES WHERE SYS_CONTEXT('USERENV', 'CURRENT_SCHEMA') = USER"
)


def inspect_schema(
    source: DbSourceInput,
    network: DbNetwork,
    table: str | None = None,
    search: str | None = None,
) -> DbSchema:
    with _cursor(source, network) as cursor:
        if table is None:
            mysql = source.engine == "mysql"
            sql = _MYSQL_TABLES if mysql else _ORACLE_TABLES
            if search:
                bind = "%s" if mysql else ":1"
                sql += f" AND INSTR(LOWER(TABLE_NAME), LOWER({bind})) > 0"
            sql += " ORDER BY TABLE_NAME"
            sql += " LIMIT 1001" if mysql else " FETCH FIRST 1001 ROWS ONLY"
            cursor.execute(sql, (search,) if search else None)
        elif source.engine == "mysql":
            cursor.execute(
                "SELECT COLUMN_NAME, DATA_TYPE FROM information_schema.COLUMNS "
                "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s "
                "ORDER BY ORDINAL_POSITION LIMIT 1001",
                (table,),
            )
        else:
            cursor.execute(
                "SELECT COLUMN_NAME, DATA_TYPE FROM SYS.USER_TAB_COLUMNS "
                "WHERE TABLE_NAME = :1 ORDER BY COLUMN_ID",
                (table,),
            )
        records = cursor.fetchmany(MAX_ROWS + 1)
        schema = DbSchema(engine=source.engine, truncated=len(records) > MAX_ROWS)
        for row in records[:MAX_ROWS]:
            if table is None:
                schema.tables.append(row[0])
            else:
                schema.columns.append(DbColumn(name=row[0], type=row[1]))
        return schema


def preview_sql(source: DbSourceInput, network: DbNetwork, table: str) -> str:
    """Resolve the exact catalog name without fetching any rows from the chosen table."""
    mysql = source.engine == "mysql"
    with _cursor(source, network) as cursor:
        sql = _MYSQL_TABLES if mysql else _ORACLE_TABLES
        sql += " AND TABLE_NAME = %s" if mysql else " AND TABLE_NAME = :1"
        cursor.execute(sql, (table,))
        # Catalog equality can be case-insensitive depending on the database collation.
        if not any(row[0] == table for row in cursor):
            raise InvalidRequestError(
                "현재 스키마에서 테이블을 찾을 수 없습니다. 목록을 새로 고치세요."
            )
    quote = "`" if mysql else '"'
    identifier = table.replace(quote, quote * 2)
    limit = "LIMIT 50" if mysql else "FETCH FIRST 50 ROWS ONLY"
    return f"SELECT * FROM {quote}{identifier}{quote} {limit}"


def inspect_relations(
    source: DbSourceInput, network: DbNetwork, table: str | None = None
) -> DbRelations:
    with _cursor(source, network) as cursor:
        if source.engine == "mysql":
            sql = (
                "SELECT TABLE_NAME, COLUMN_NAME, REFERENCED_TABLE_NAME, REFERENCED_COLUMN_NAME, "
                "CONSTRAINT_NAME "
                "FROM information_schema.KEY_COLUMN_USAGE WHERE TABLE_SCHEMA = DATABASE() "
                "AND REFERENCED_TABLE_SCHEMA = DATABASE()"
            )
            if table is not None:
                sql += " AND (TABLE_NAME = %s OR REFERENCED_TABLE_NAME = %s)"
            sql += f" ORDER BY TABLE_NAME, CONSTRAINT_NAME, ORDINAL_POSITION LIMIT {MAX_ROWS + 1}"
        else:
            # Position, not column name, pairs the members of composite keys.
            sql = (
                "SELECT c.TABLE_NAME, c.COLUMN_NAME, p.TABLE_NAME AS REFERENCED_TABLE_NAME, "
                "p.COLUMN_NAME AS REFERENCED_COLUMN_NAME, c.CONSTRAINT_NAME "
                "FROM SYS.USER_CONSTRAINTS f JOIN SYS.USER_CONS_COLUMNS c "
                "ON c.CONSTRAINT_NAME = f.CONSTRAINT_NAME JOIN SYS.USER_CONS_COLUMNS p "
                "ON p.CONSTRAINT_NAME = f.R_CONSTRAINT_NAME AND p.POSITION = c.POSITION "
                "WHERE f.CONSTRAINT_TYPE = 'R' AND f.R_OWNER = USER"
            )
            if table is not None:
                sql += " AND (c.TABLE_NAME = :1 OR p.TABLE_NAME = :2)"
            sql += (
                " ORDER BY c.TABLE_NAME, c.CONSTRAINT_NAME, c.POSITION"
                f" FETCH FIRST {MAX_ROWS + 1} ROWS ONLY"
            )
        cursor.execute(sql, (table, table) if table is not None else None)
        relations = [
            DbRelation(
                table=t, column=c, referenced_table=rt, referenced_column=rc, constraint_name=name
            )
            for t, c, rt, rc, name in cursor.fetchmany(MAX_ROWS + 1)
        ]
        truncated = len(relations) > MAX_ROWS
        if truncated:
            overflow = relations.pop()
            # The ERD keeps its flat row limit. A JOIN must never use part of a key.
            if table is not None:
                while relations and relations[-1].constraint_key == overflow.constraint_key:
                    relations.pop()
        return DbRelations(relations=relations, truncated=truncated)


def _cell(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, oracledb.LOB):
        if value.type == oracledb.DB_TYPE_BFILE:
            raise InvalidRequestError("외부 파일 열은 조회할 수 없습니다.")
        value = value.read(1, _MAX_CELL + 1)
    if isinstance(value, bytes):
        return "0x" + value[:_MAX_CELL].hex()
    return str(value)


def _read_grid(cursor: Any) -> DbGrid:
    if not cursor.description or len(cursor.description) > 256:
        raise InvalidRequestError("표시할 열을 1~256개로 지정하세요.")
    result = DbGrid(columns=[col[0] for col in cursor.description], rows=[])
    remaining = _MAX_CHARS
    for record in cursor:
        if len(result.rows) >= MAX_ROWS:
            result.truncated = True
            break
        row = [_cell(value) for value in record]
        for index, cell in enumerate(row):
            if cell is not None and len(cell) > _MAX_CELL:
                row[index] = cell[:_MAX_CELL]
                result.truncated = True
        remaining -= sum(len(value) for value in row if value)
        if remaining < 0:
            result.truncated = True
            break
        result.rows.append(row)
    return result


def _read_plan(cursor: Any, source: DbSourceInput, sql: str) -> DbGrid:
    if source.engine == "mysql":
        # Exhaust an unbuffered result before issuing EXPLAIN on the same connection.
        for _ in cursor:
            pass
        cursor.execute("EXPLAIN " + sql)
        plan = _read_grid(cursor)
    else:
        # The session is fresh. NULL selects its immediately preceding statement.
        # DISPLAY_CURSOR can return diagnostics as data when privileges are missing.
        cursor.execute(
            "SELECT PLAN_TABLE_OUTPUT FROM TABLE("
            "SYS.DBMS_XPLAN.DISPLAY_CURSOR(NULL, NULL, 'BASIC +ROWS +COST'))"
        )
        plan = _read_grid(cursor)
        for row in plan.rows:
            if re.match(r"^\| *Id *\|", row[0] or "", re.IGNORECASE):
                plan.columns = [row[0] or "PLAN_TABLE_OUTPUT"]
                break
        plan.rows = [row for row in plan.rows if re.match(r"^\|[ *]*\d+ *\|", row[0] or "")]
    if not plan.rows:
        raise UnavailableError("실행 계획을 확인할 수 없습니다.")
    return plan


def _oracle_columns(cursor: Any, names: list[str]) -> dict[str, set[str]]:
    # Use current-user base tables, excluding synonyms, views and invisible columns.
    binds = ", ".join(f":{index + 1}" for index in range(len(names)))
    cursor.execute(
        "SELECT t.TABLE_NAME, c.COLUMN_NAME FROM SYS.USER_TABLES t "
        "JOIN SYS.USER_TAB_COLUMNS c ON c.TABLE_NAME = t.TABLE_NAME "
        "WHERE SYS_CONTEXT('USERENV', 'CURRENT_SCHEMA') = USER AND c.COLUMN_ID IS NOT NULL "
        f"AND t.TABLE_NAME IN ({binds})",
        names,
    )
    tables: dict[str, set[str]] = {}
    for table, column in cursor.fetchmany(64_000):
        tables.setdefault(table, set()).add(column)
    return tables


def execute_query(
    source: DbSourceInput, network: DbNetwork, sql: str, *, include_plan: bool = False
) -> DbResult:
    if validate_sql(source.engine, sql) != sql:
        raise InvalidRequestError("검증된 SQL 초안을 다시 확인하세요.")
    with _cursor(source, network) as cursor:
        if source.engine == "oracle":
            check_oracle_references(sql, lambda names: _oracle_columns(cursor, names))
        cursor.execute(sql)
        grid = _read_grid(cursor)
        result = DbResult(columns=grid.columns, rows=grid.rows, truncated=grid.truncated)
        if include_plan:
            try:
                result.plan = _read_plan(cursor, source, sql)
            except Exception:
                result.plan_error = "실행 계획을 불러오지 못했습니다. 조회 권한을 확인하세요."
        return result
