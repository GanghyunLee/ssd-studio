"""Short-lived, read-only MySQL and Oracle Thin connections for DB Studio."""

import asyncio
import re
import socket
import ssl
from base64 import b64encode
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager, nullcontext, suppress
from itertools import groupby
from operator import itemgetter
from threading import Event, Lock
from typing import Any, Literal
from urllib.parse import SplitResult, unquote, urlsplit

import oracledb
import pymysql

from ssd_studio.errors import ConflictError, InvalidRequestError, StudioError, UnavailableError
from ssd_studio.services import db_oracle as ora
from ssd_studio.services.db_models import (
    DbCatalog,
    DbColumn,
    DbColumnMatch,
    DbColumns,
    DbGrid,
    DbIndex,
    DbIndexColumn,
    DbIndexes,
    DbKey,
    DbNetwork,
    DbRelation,
    DbRelations,
    DbResult,
    DbSchema,
    DbSourceInput,
    OracleScope,
)
from ssd_studio.services.db_sql import MAX_ROWS, check_oracle_references, validate_sql

_CONNECT_TIMEOUT = 10
_ORACLE_TEST_TIMEOUT = 12
_CALL_TIMEOUT = 30
_EXPORT_CALL_TIMEOUT = 180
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


def _connect(
    source: DbSourceInput,
    network: DbNetwork,
    *,
    oracle_probe: Callable[[str], None] | None = None,
    read_timeout: int = _CALL_TIMEOUT,
) -> Any:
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
            read_timeout=read_timeout,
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
    connect = oracledb.connect_async if oracle_probe is not None else oracledb.connect
    return connect(
        host=source.host,
        port=source.port,
        service_name=None if source.oracle_sid else source.database,
        sid=source.database if source.oracle_sid else None,
        user=source.username,
        password=source.password.get_secret_value(),
        protocol="tcps" if source.tls else "tcp",
        ssl_context=context,
        ssl_server_dn_match=True,
        https_proxy=proxy.hostname if proxy else None,
        https_proxy_port=(proxy.port or 80) if proxy else None,
        tcp_connect_timeout=_CONNECT_TIMEOUT,
        retry_count=0,
        round_trip_callback=oracle_probe,
    )


class QueryCancellation:
    """Only interrupt the private connection while its worker owns the query."""

    def __init__(self) -> None:
        self.requested = Event()
        self._lock = Lock()
        self._interrupt: Callable[[], None] | None = None

    def check(self) -> None:
        if self.requested.is_set():
            raise ConflictError("조회를 취소했습니다.", code="db_query_cancelled")

    def interrupt(self) -> None:
        with self._lock:
            if self._interrupt:
                # Even if already closed, the worker still checks the flag.
                with suppress(Exception):
                    self._interrupt()

    @contextmanager
    def bind(self, connection: Any, engine: str) -> Iterator[None]:
        with self._lock:
            self.check()
            if engine == "oracle":
                self._interrupt = connection.cancel
            else:
                # PyMySQL has no per-query cancel API. Do not issue KILL on another session.
                self._interrupt = lambda: connection._sock.shutdown(socket.SHUT_RDWR)
        try:
            yield
        finally:
            with self._lock:
                self._interrupt = None


class _DiscardAfterExplain(Exception):
    """The SELECT is complete, but the optional EXPLAIN left the session unsafe to reuse."""


@contextmanager
def _cursor(
    source: DbSourceInput,
    network: DbNetwork,
    *,
    export: bool = False,
    cancel: QueryCancellation | None = None,
) -> Iterator[Any]:
    timeout = _EXPORT_CALL_TIMEOUT if export else _CALL_TIMEOUT
    abandon = False
    try:
        with closing(_connect(source, network, read_timeout=timeout)) as connection:
            try:
                if source.engine == "oracle":
                    connection.call_timeout = timeout * 1000
                # SSCursor.close can drain rows past the display limit. Keep it interruptible.
                binding = cancel.bind(connection, source.engine) if cancel else nullcontext()
                with binding, closing(connection.cursor()) as cursor:
                    if source.engine == "mysql":
                        if not export:
                            cursor.execute(
                                f"SET SESSION MAX_EXECUTION_TIME = {_CALL_TIMEOUT * 1000}"
                            )
                        cursor.execute("START TRANSACTION READ ONLY")
                    else:
                        cursor.execute("SET TRANSACTION READ ONLY")
                    try:
                        yield cursor
                    except _DiscardAfterExplain:
                        # A server error may precede socket loss. Avoid both drain and rollback.
                        abandon = True
                    except BaseException:
                        if source.engine == "mysql" and (
                            export or (cancel and cancel.requested.is_set())
                        ):
                            abandon = True
                        raise
                    finally:
                        # SSCursor.close drains even after a failed EXPLAIN fetch.
                        # A discarded or disconnected session cannot supply more packets.
                        if source.engine == "mysql" and (abandon or not connection.open):
                            result = getattr(cursor, "_result", None)
                            if result is not None:
                                result.unbuffered_active = False
            finally:
                if not abandon and (source.engine != "mysql" or connection.open):
                    connection.rollback()
    except StudioError:
        raise
    except Exception:
        # Vendor diagnostics can include SQL, connection details and credentials.
        raise UnavailableError(
            "DB 요청에 실패했습니다. 연결 설정, 읽기 권한, SQL과 제한 시간을 확인하세요.",
            code="db_request_failed",
        ) from None


_OracleStage = Literal["연결 준비", "Oracle 응답 대기", "확인 쿼리", "연결 종료"]


def _oracle_test_error(
    exc: Exception, source: DbSourceInput, network: DbNetwork, stage: _OracleStage
) -> UnavailableError:
    route = "HTTP 프록시" if network.proxy else "직접 연결"
    protocol = "TCPS" if source.tls else "TCP"
    target = "SID" if source.oracle_sid else "서비스 이름"
    prefix = f"Oracle ({protocol}, {target}, {route}) · {stage}"
    # DPY-6005 often wraps a more specific listener, TLS or socket error.
    # full_code itself can originate in a server message. Never echo free text.
    diagnostic = ""
    error_code = "db_request_failed"
    cause: BaseException | None = exc
    while cause is not None:
        code = getattr(cause.args[0], "full_code", None) if cause.args else None
        if isinstance(code, str) and re.fullmatch(r"DPY-[0-9]{4}|ORA-[0-9]{5}", code):
            diagnostic = f" ({code})"
        if isinstance(cause, TimeoutError):
            error_code = "db_test_timeout"
            hint = "시간 초과."
            if stage == "Oracle 응답 대기":
                hint += " 포트 연결 후 Oracle 응답이 지연됐습니다. 리스너와 서버 상태를 확인하세요."
            elif stage == "연결 준비":
                if network.proxy:
                    hint += " 프록시의 DB 포트 허용 여부와 프록시 제외 목록을 확인하세요."
                elif source.tls:
                    hint += " TCP 연결 또는 TLS 협상이 끝나지 않았습니다. TCPS 포트인지 확인하세요."
                else:
                    hint += " DB 포트까지의 네트워크 경로와 방화벽을 확인하세요."
            break
        if isinstance(cause, ConnectionRefusedError):
            hint = (
                "연결이 거부됐습니다. 프록시 서버와 포트를 확인하세요."
                if network.proxy
                else "연결이 거부됐습니다. DB 포트와 리스너 실행 여부를 확인하세요."
            )
            break
        if isinstance(cause, socket.gaierror):
            hint = "호스트 이름을 IP 주소로 변환하지 못했습니다. 호스트 이름과 DNS를 확인하세요."
            break
        if isinstance(cause, ssl.SSLCertVerificationError) or code in ("DPY-6002", "DPY-6006"):
            hint = "인증서 검증에 실패했습니다. 서버 이름과 신뢰할 CA 설정을 확인하세요."
            break
        if isinstance(cause, ssl.SSLError):
            hint = "TLS 협상에 실패했습니다. 서버의 TCPS 포트와 인증서 설정을 확인하세요."
            break
        if code in ("DPY-6001", "DPY-6003", "ORA-12505", "ORA-12514"):
            hint = "리스너에서 대상을 찾지 못했습니다. 서비스 이름과 SID를 확인하세요."
            break
        if code == "DPY-6004":
            hint = "프록시 연결에 실패했습니다. HTTP CONNECT 허용 여부와 제외 목록을 확인하세요."
            break
        if code == "ORA-01017":
            hint = "인증에 실패했습니다. 사용자 이름과 비밀번호를 확인하세요."
            break
        if code == "DPY-3010":
            hint = "Oracle Thin에서 지원하지 않는 DB 서버 버전입니다."
            break
        if code == "DPY-3015":
            hint = "Oracle Thin에서 지원하지 않는 계정 암호 검증 방식입니다."
            break
        if isinstance(cause, ConnectionResetError) or code == "DPY-4011":
            hint = "서버 또는 네트워크에서 연결을 끊었습니다. 리스너와 서버 로그를 확인하세요."
            break
        cause = cause.__cause__
    else:
        hint = "연결 테스트에 실패했습니다."
    return UnavailableError(f"{prefix}{diagnostic} · {hint}", code=error_code)


async def _test_oracle(source: DbSourceInput, network: DbNetwork) -> None:
    stage: _OracleStage = "연결 준비"

    def on_round_trip(name: str) -> None:
        nonlocal stage
        if name == "connect":
            stage = "Oracle 응답 대기"

    # The TCP connect timeout alone does not cover a silent TLS handshake.
    try:
        async with asyncio.timeout(_ORACLE_TEST_TIMEOUT):
            async with _connect(source, network, oracle_probe=on_round_trip) as connection:
                stage = "확인 쿼리"
                with connection.cursor() as cursor:
                    await cursor.execute("SET TRANSACTION READ ONLY")
                    await cursor.execute("SELECT 1 FROM SYS.DUAL")
                    if await cursor.fetchone() is None:
                        raise UnavailableError("DB 연결을 확인할 수 없습니다.")
                stage = "연결 종료"
                await connection.rollback()
    except StudioError:
        raise
    except Exception as exc:
        raise _oracle_test_error(exc, source, network, stage) from None


def test_connection(source: DbSourceInput, network: DbNetwork) -> None:
    if source.engine == "oracle":
        asyncio.run(_test_oracle(source, network))
        return
    with _cursor(source, network) as cursor:
        cursor.execute("SELECT 1")
        if cursor.fetchone() is None:
            raise UnavailableError("DB 연결을 확인할 수 없습니다.")


_MYSQL_TABLES = "SELECT TABLE_NAME FROM information_schema.TABLES WHERE TABLE_SCHEMA = DATABASE()"
# Compare quoted schema names exactly even in a case-insensitive Oracle session.
_ORACLE_SCOPE = (
    "NLSSORT(SYS_CONTEXT('USERENV', 'CURRENT_SCHEMA'), 'NLS_SORT=BINARY') "
    "= NLSSORT(USER, 'NLS_SORT=BINARY')"
)
_ORACLE_TABLES = f"SELECT TABLE_NAME FROM SYS.USER_TABLES WHERE {_ORACLE_SCOPE}"
_MAX_COMMENT = 512
_MYSQL_COLUMN_SOURCE = " FROM information_schema.COLUMNS c"
_MYSQL_COLUMN_SCOPE = " WHERE CAST(c.TABLE_SCHEMA AS BINARY) = CAST(DATABASE() AS BINARY)"
_ORACLE_COLUMN_SOURCE = (
    " FROM SYS.USER_TAB_COLUMNS c JOIN SYS.USER_TABLES t "
    "ON NLSSORT(c.TABLE_NAME, 'NLS_SORT=BINARY') = NLSSORT(t.TABLE_NAME, 'NLS_SORT=BINARY')"
)
_ORACLE_COLUMN_COMMENTS = (
    " LEFT JOIN SYS.USER_COL_COMMENTS cc "
    "ON NLSSORT(cc.TABLE_NAME, 'NLS_SORT=BINARY') = NLSSORT(c.TABLE_NAME, 'NLS_SORT=BINARY') "
    "AND NLSSORT(cc.COLUMN_NAME, 'NLS_SORT=BINARY') = NLSSORT(c.COLUMN_NAME, 'NLS_SORT=BINARY')"
)


def inspect_catalog(
    source: DbSourceInput,
    network: DbNetwork,
    *,
    owner: str | None,
    search: str,
    offset: int,
    table_search: str,
) -> DbCatalog:
    with _cursor(source, network) as cursor:
        return ora.catalog(cursor, owner, search, offset, table_search)


def _catalog_rows_with_comments(
    cursor: Any, sql: str, fallback_sql: str, value: str | dict[str, str]
) -> tuple[list[Any], bool]:
    params = (value,) if isinstance(value, str) else value
    try:
        cursor.execute(sql, params)
        return cursor.fetchmany(MAX_ROWS + 1), False
    except (oracledb.Error, pymysql.Error):
        cursor.execute(fallback_sql, params)
        return cursor.fetchmany(MAX_ROWS + 1), True


def _catalog_comment(value: str | None) -> tuple[str | None, bool]:
    if value is None or not value.strip():
        return None, False
    if len(value) > _MAX_COMMENT:
        return value[: _MAX_COMMENT - 1] + "…", True
    return value, False


def _inspect_table_columns(cursor: Any, source: DbSourceInput, table: str) -> DbSchema:
    values: str | dict[str, str] = table
    if source.engine == "mysql":
        select = "SELECT c.COLUMN_NAME, c.DATA_TYPE, c.IS_NULLABLE, "
        joins = (
            " LEFT JOIN information_schema.TABLES t "
            "ON CAST(t.TABLE_SCHEMA AS BINARY) = CAST(c.TABLE_SCHEMA AS BINARY) "
            "AND CAST(t.TABLE_NAME AS BINARY) = CAST(c.TABLE_NAME AS BINARY)"
        )
        tail = (
            f"{_MYSQL_COLUMN_SCOPE} AND CAST(c.TABLE_NAME AS BINARY) = CAST(%s AS BINARY)"
            f" ORDER BY c.ORDINAL_POSITION LIMIT {MAX_ROWS + 1}"
        )
        sql = f"{select}c.COLUMN_COMMENT, t.TABLE_COMMENT{_MYSQL_COLUMN_SOURCE}{joins}{tail}"
        fallback = f"{select}NULL, NULL{_MYSQL_COLUMN_SOURCE}{tail}"
        nullable_values = {"YES": True, "NO": False}
    elif source.oracle_scope is not None:
        prefix, values = ora.selected(source.oracle_scope)
        values["target"] = table
        select = prefix + "SELECT c.COLUMN_NAME, c.DATA_TYPE, c.NULLABLE, "
        tail = f" WHERE {ora.TARGET} ORDER BY c.COLUMN_ID FETCH FIRST {MAX_ROWS + 1} ROWS ONLY"
        sql = (
            f"{select}cc.COMMENTS, tc.COMMENTS AS TABLE_COMMENT{ora.COLUMNS}"
            f"{ora.COMMENTS}{ora.TABLE_COMMENTS}{tail}"
        )
        fallback = f"{select}NULL AS COLUMN_COMMENT, NULL AS TABLE_COMMENT{ora.COLUMNS}{tail}"
        nullable_values = {"Y": True, "N": False}
    else:
        select = "SELECT c.COLUMN_NAME, c.DATA_TYPE, c.NULLABLE, "
        joins = (
            f"{_ORACLE_COLUMN_COMMENTS} LEFT JOIN SYS.USER_TAB_COMMENTS tc "
            "ON NLSSORT(tc.TABLE_NAME, 'NLS_SORT=BINARY') "
            "= NLSSORT(c.TABLE_NAME, 'NLS_SORT=BINARY') AND tc.TABLE_TYPE = 'TABLE'"
        )
        tail = (
            f" WHERE {_ORACLE_SCOPE}"
            " AND NLSSORT(c.TABLE_NAME, 'NLS_SORT=BINARY') = NLSSORT(:1, 'NLS_SORT=BINARY')"
            f" ORDER BY c.COLUMN_ID FETCH FIRST {MAX_ROWS + 1} ROWS ONLY"
        )
        sql = (
            f"{select}cc.COMMENTS, tc.COMMENTS AS TABLE_COMMENT{_ORACLE_COLUMN_SOURCE}{joins}{tail}"
        )
        fallback = (
            f"{select}NULL AS COLUMN_COMMENT, NULL AS TABLE_COMMENT{_ORACLE_COLUMN_SOURCE}{tail}"
        )
        nullable_values = {"Y": True, "N": False}

    records, omitted_comments = _catalog_rows_with_comments(cursor, sql, fallback, values)
    table_comment, shortened = _catalog_comment(records[0][4] if records else None)
    schema = DbSchema(
        engine=source.engine,
        table_comment=table_comment,
        truncated=omitted_comments or shortened or len(records) > MAX_ROWS,
    )
    for name, data_type, flag, raw_comment, _ in records[:MAX_ROWS]:
        comment, shortened = _catalog_comment(raw_comment)
        schema.columns.append(
            DbColumn(name=name, type=data_type, nullable=nullable_values.get(flag), comment=comment)
        )
        schema.truncated |= shortened
    return schema


def inspect_schema(
    source: DbSourceInput,
    network: DbNetwork,
    table: str | None = None,
    search: str | None = None,
) -> DbSchema:
    with _cursor(source, network) as cursor:
        if table is not None:
            return _inspect_table_columns(cursor, source, table)

        if source.oracle_scope is not None:
            prefix, params = ora.selected(source.oracle_scope)
            sql = prefix + "SELECT full_name FROM picked"
            if search:
                sql += " WHERE INSTR(LOWER(full_name), LOWER(:search)) > 0"
                params["search"] = search
            cursor.execute(sql + " ORDER BY full_name FETCH FIRST 1001 ROWS ONLY", params)
        else:
            mysql = source.engine == "mysql"
            sql = _MYSQL_TABLES if mysql else _ORACLE_TABLES
            if search:
                bind = "%s" if mysql else ":1"
                sql += f" AND INSTR(LOWER(TABLE_NAME), LOWER({bind})) > 0"
            sql += " ORDER BY TABLE_NAME"
            sql += " LIMIT 1001" if mysql else " FETCH FIRST 1001 ROWS ONLY"
            cursor.execute(sql, (search,) if search else None)
        records = cursor.fetchmany(MAX_ROWS + 1)
        return DbSchema(
            engine=source.engine,
            tables=[row[0] for row in records[:MAX_ROWS]],
            truncated=len(records) > MAX_ROWS,
        )


def inspect_column_names(
    source: DbSourceInput, network: DbNetwork, terms: list[str], offset: int
) -> list[tuple[str, str]]:
    """Return a ranked page plus one lookahead row without reading column comments."""
    mysql = source.engine == "mysql"
    prefix = ""
    params: dict[str, str | int] = {"skip_rows": offset}
    if mysql:
        table = "c.TABLE_NAME"
        catalog = _MYSQL_COLUMN_SOURCE + _MYSQL_COLUMN_SCOPE
        order = "CAST(c.TABLE_NAME AS BINARY), c.ORDINAL_POSITION"
        limit = " LIMIT 101 OFFSET %(skip_rows)s"
    else:
        if source.oracle_scope is None:
            table = "c.TABLE_NAME"
            catalog = f"{_ORACLE_COLUMN_SOURCE} WHERE {_ORACLE_SCOPE}"
        else:
            prefix, scope = ora.selected(source.oracle_scope)
            params.update(scope)
            table = "t.full_name"
            catalog = f"{ora.COLUMNS} WHERE 1 = 1"
        catalog += " AND c.COLUMN_ID IS NOT NULL"
        order = f"{ora.binary(table)}, c.COLUMN_ID"
        limit = " OFFSET :skip_rows ROWS FETCH NEXT 101 ROWS ONLY"

    def lower(expr: str) -> str:
        return f"CAST(LOWER({expr}) AS BINARY)" if mysql else f"LOWER({expr})"

    def padded(expr: str) -> str:
        return f"CONCAT('_', {expr}, '_')" if mysql else f"('_' || {expr} || '_')"

    name = lower("c.COLUMN_NAME")

    def compact(expr: str) -> str:
        return f"REPLACE(REPLACE(REPLACE({expr}, '_', ''), ' ', ''), '-', '')"

    matches, exact, equivalents, words = [], [], [], []
    for i, term in enumerate(terms):
        key = f"term{i}"
        params[key] = term
        value = lower(f"%({key})s" if mysql else f":{key}")
        # Preserve punctuation-only literal searches. Empty normalized terms
        # would otherwise match every MySQL catalog entry.
        matches.append(f"INSTR({name}, {value}) > 0")
        if term.translate(str.maketrans("", "", " _-")):
            matches.append(f"INSTR({compact(name)}, {compact(value)}) > 0")
            equivalents.append(f"{compact(name)} = {compact(value)}")
        exact.append(f"{name} = {value}")
        words.append(f"INSTR({padded(name)}, {padded(value)}) > 0")
    sql = (
        f"{prefix}SELECT {table}, c.COLUMN_NAME{catalog} AND ({' OR '.join(matches)}) "
        f"ORDER BY CASE WHEN {' OR '.join(exact)} THEN 0 "
        f"WHEN {' OR '.join(equivalents) or '1 = 0'} THEN 1 "
        f"WHEN {' OR '.join(words)} THEN 2 ELSE 3 END, {order}{limit}"
    )
    with _cursor(source, network) as cursor:
        cursor.execute(sql, params)
        return list(cursor.fetchmany(101))


def inspect_columns(source: DbSourceInput, network: DbNetwork, search: str) -> DbColumns:
    values: str | dict[str, str] = search
    select = "SELECT c.TABLE_NAME, c.COLUMN_NAME, c.DATA_TYPE, "
    if source.engine == "mysql":
        tail = (
            f"{_MYSQL_COLUMN_SCOPE}"
            " AND INSTR(CAST(LOWER(c.COLUMN_NAME) AS BINARY), CAST(LOWER(%s) AS BINARY)) > 0"
            " ORDER BY c.TABLE_NAME, CAST(c.TABLE_NAME AS BINARY), c.ORDINAL_POSITION"
            f" LIMIT {MAX_ROWS + 1}"
        )
        sql = f"{select}c.COLUMN_COMMENT{_MYSQL_COLUMN_SOURCE}{tail}"
        fallback = f"{select}NULL{_MYSQL_COLUMN_SOURCE}{tail}"
    elif source.oracle_scope is not None:
        prefix, values = ora.selected(source.oracle_scope)
        values["search"] = search
        select = prefix + "SELECT t.full_name, c.COLUMN_NAME, c.DATA_TYPE, "
        tail = (
            " WHERE c.COLUMN_ID IS NOT NULL AND INSTR(LOWER(c.COLUMN_NAME), LOWER(:search)) > 0"
            f" ORDER BY {ora.binary('t.full_name')}, c.COLUMN_ID"
            f" FETCH FIRST {MAX_ROWS + 1} ROWS ONLY"
        )
        sql = f"{select}cc.COMMENTS{ora.COLUMNS}{ora.COMMENTS}{tail}"
        fallback = f"{select}NULL{ora.COLUMNS}{tail}"
    else:
        tail = (
            f" WHERE {_ORACLE_SCOPE} AND c.COLUMN_ID IS NOT NULL"
            " AND INSTR(LOWER(c.COLUMN_NAME), LOWER(:1)) > 0"
            " ORDER BY c.TABLE_NAME, NLSSORT(c.TABLE_NAME, 'NLS_SORT=BINARY'), c.COLUMN_ID"
            f" FETCH FIRST {MAX_ROWS + 1} ROWS ONLY"
        )
        sql = f"{select}cc.COMMENTS{_ORACLE_COLUMN_SOURCE}{_ORACLE_COLUMN_COMMENTS}{tail}"
        fallback = f"{select}NULL{_ORACLE_COLUMN_SOURCE}{tail}"

    with _cursor(source, network) as cursor:
        records, omitted_comments = _catalog_rows_with_comments(cursor, sql, fallback, values)
        result = DbColumns(
            engine=source.engine, columns=[], truncated=omitted_comments or len(records) > MAX_ROWS
        )
        for table, column, data_type, raw_comment in records[:MAX_ROWS]:
            comment, shortened = _catalog_comment(raw_comment)
            result.columns.append(
                DbColumnMatch(table=table, column=column, type=data_type, comment=comment)
            )
            result.truncated |= shortened
        return result


def _require_table(cursor: Any, source: DbSourceInput, table: str) -> None:
    if source.oracle_scope is not None:
        prefix, params = ora.selected(source.oracle_scope)
        cursor.execute(
            f"{prefix}SELECT t.full_name FROM picked t WHERE {ora.TARGET}",
            params | {"target": table},
        )
    else:
        mysql = source.engine == "mysql"
        sql = _MYSQL_TABLES if mysql else _ORACLE_TABLES
        sql += " AND TABLE_NAME = %s" if mysql else " AND TABLE_NAME = :1"
        if mysql:
            sql += " AND CAST(TABLE_SCHEMA AS BINARY) = CAST(DATABASE() AS BINARY)"
        cursor.execute(sql, (table,))
    # Catalog equality can ignore case. Drain the unbuffered cursor before reusing it.
    if table not in {row[0] for row in cursor}:
        raise InvalidRequestError(
            "소스의 조회 범위에서 테이블을 찾을 수 없습니다. 목록을 새로 고치세요."
        )


def preview_sql(source: DbSourceInput, network: DbNetwork, table: str) -> str:
    """Resolve the exact catalog name without fetching any rows from the chosen table."""
    mysql = source.engine == "mysql"
    with _cursor(source, network) as cursor:
        _require_table(cursor, source, table)
    quote = "`" if mysql else '"'
    identifier = table.replace(quote, quote * 2)
    if source.oracle_scope is not None:
        identifier = identifier.replace(".", '"."')
    limit = "LIMIT 50" if mysql else "FETCH FIRST 50 ROWS ONLY"
    return f"SELECT * FROM {quote}{identifier}{quote} {limit}"


# STATISTICS includes functional parts which KEY_COLUMN_USAGE can omit. Drive the
# members of *both* MySQL queries from it so a partial unique key cannot slip through.
_MYSQL_KEYS = """
SELECT k.CONSTRAINT_NAME, s.SEQ_IN_INDEX,
       CASE WHEN s.SUB_PART IS NULL THEN s.COLUMN_NAME END,
       k.CONSTRAINT_TYPE, s.INDEX_NAME
FROM information_schema.TABLE_CONSTRAINTS k
LEFT JOIN information_schema.STATISTICS s
  ON CAST(s.TABLE_SCHEMA AS BINARY) = CAST(k.TABLE_SCHEMA AS BINARY)
 AND CAST(s.TABLE_NAME AS BINARY) = CAST(k.TABLE_NAME AS BINARY)
 AND CAST(s.INDEX_NAME AS BINARY) = CAST(k.CONSTRAINT_NAME AS BINARY)
WHERE CAST(k.TABLE_SCHEMA AS BINARY) = CAST(DATABASE() AS BINARY)
  AND CAST(k.TABLE_NAME AS BINARY) = CAST(%s AS BINARY)
  AND k.CONSTRAINT_TYPE IN ('PRIMARY KEY', 'UNIQUE')
ORDER BY k.CONSTRAINT_TYPE, CAST(k.CONSTRAINT_NAME AS BINARY), s.SEQ_IN_INDEX"""

_MYSQL_INDEXES = """
SELECT INDEX_NAME, SEQ_IN_INDEX, CASE WHEN SUB_PART IS NULL THEN COLUMN_NAME END,
       NON_UNIQUE, COLLATION
FROM information_schema.STATISTICS
WHERE CAST(TABLE_SCHEMA AS BINARY) = CAST(DATABASE() AS BINARY)
  AND CAST(TABLE_NAME AS BINARY) = CAST(%s AS BINARY)
ORDER BY CAST(INDEX_NAME AS BINARY), SEQ_IN_INDEX"""

_ORACLE_KEYS = f"""
SELECT k.CONSTRAINT_NAME, c.POSITION, c.COLUMN_NAME, k.CONSTRAINT_TYPE,
       CASE WHEN NLSSORT(k.INDEX_OWNER, 'NLS_SORT=BINARY') = NLSSORT(USER, 'NLS_SORT=BINARY')
            THEN k.INDEX_NAME END AS INDEX_NAME
FROM SYS.USER_CONSTRAINTS k
LEFT JOIN SYS.USER_CONS_COLUMNS c
  ON NLSSORT(c.CONSTRAINT_NAME, 'NLS_SORT=BINARY') = NLSSORT(k.CONSTRAINT_NAME, 'NLS_SORT=BINARY')
 AND NLSSORT(c.TABLE_NAME, 'NLS_SORT=BINARY') = NLSSORT(k.TABLE_NAME, 'NLS_SORT=BINARY')
WHERE {_ORACLE_SCOPE}
  AND NLSSORT(k.TABLE_NAME, 'NLS_SORT=BINARY') = NLSSORT(:1, 'NLS_SORT=BINARY')
  AND k.CONSTRAINT_TYPE IN ('P', 'U')
ORDER BY k.CONSTRAINT_TYPE, NLSSORT(k.CONSTRAINT_NAME, 'NLS_SORT=BINARY'), c.POSITION"""

# USER_IND_COLUMNS omits both owner fields. Restrict both explicitly and keep a
# null member for unsupported index types instead of filtering parts in WHERE.
_ORACLE_INDEXES = f"""
SELECT i.INDEX_NAME, c.COLUMN_POSITION,
       CASE WHEN i.JOIN_INDEX = 'NO'
             AND i.INDEX_TYPE IN ('NORMAL', 'NORMAL/REV', 'BITMAP', 'IOT - TOP')
            THEN c.COLUMN_NAME END AS COLUMN_NAME,
       i.UNIQUENESS, c.DESCEND
FROM SYS.USER_INDEXES i
LEFT JOIN SYS.ALL_IND_COLUMNS c
  ON NLSSORT(c.INDEX_OWNER, 'NLS_SORT=BINARY') = NLSSORT(USER, 'NLS_SORT=BINARY')
 AND NLSSORT(c.TABLE_OWNER, 'NLS_SORT=BINARY') = NLSSORT(USER, 'NLS_SORT=BINARY')
 AND NLSSORT(c.INDEX_NAME, 'NLS_SORT=BINARY') = NLSSORT(i.INDEX_NAME, 'NLS_SORT=BINARY')
 AND NLSSORT(c.TABLE_NAME, 'NLS_SORT=BINARY') = NLSSORT(i.TABLE_NAME, 'NLS_SORT=BINARY')
WHERE {_ORACLE_SCOPE}
  AND NLSSORT(i.TABLE_OWNER, 'NLS_SORT=BINARY') = NLSSORT(USER, 'NLS_SORT=BINARY')
  AND NLSSORT(i.TABLE_NAME, 'NLS_SORT=BINARY') = NLSSORT(:1, 'NLS_SORT=BINARY')
ORDER BY NLSSORT(i.INDEX_NAME, 'NLS_SORT=BINARY'), c.COLUMN_POSITION"""

_INDEX_DIRECTIONS: dict[str, Literal["ASC", "DESC"]] = {
    "A": "ASC",
    "D": "DESC",
    "ASC": "ASC",
    "DESC": "DESC",
}


def _catalog_groups(
    cursor: Any, sql: str, result: DbIndexes, params: dict[str, str] | None
) -> Iterator[tuple[str, list[Any]]]:
    limit = (
        f"LIMIT {MAX_ROWS + 1}"
        if result.engine == "mysql"
        else f"FETCH FIRST {MAX_ROWS + 1} ROWS ONLY"
    )
    cursor.execute(f"{sql.strip()} {limit}", params or (result.table,))
    rows = cursor.fetchmany(MAX_ROWS + 1)
    overflow = rows[MAX_ROWS][0] if len(rows) > MAX_ROWS else None
    for name, group in groupby(rows, key=itemgetter(0)):
        parts = list(group)
        if name == overflow or any(
            row[1] != position or not row[2] for position, row in enumerate(parts, start=1)
        ):
            result.truncated = True
            continue
        yield name, parts


def inspect_indexes(source: DbSourceInput, network: DbNetwork, table: str) -> DbIndexes:
    mysql = source.engine == "mysql"
    result = DbIndexes(engine=source.engine, table=table)
    with _cursor(source, network) as cursor:
        _require_table(cursor, source, table)
        params = None
        if source.oracle_scope is not None:
            prefix, params = ora.selected(source.oracle_scope)
            params["target"] = table
            keys, indexes = prefix + ora.KEYS, prefix + ora.INDEXES
        else:
            keys, indexes = (
                (_MYSQL_KEYS, _MYSQL_INDEXES) if mysql else (_ORACLE_KEYS, _ORACLE_INDEXES)
            )
        for name, parts in _catalog_groups(cursor, keys, result, params):
            key = DbKey(name=name, columns=[row[2] for row in parts], index_name=parts[0][4])
            if parts[0][3] in ("PRIMARY KEY", "P"):
                result.primary_key = key
            else:
                result.unique_keys.append(key)
        for name, parts in _catalog_groups(cursor, indexes, result, params):
            unique = {0: True, 1: False, "UNIQUE": True, "NONUNIQUE": False}.get(parts[0][3])
            columns = [
                DbIndexColumn(column=column, direction=_INDEX_DIRECTIONS.get(direction))
                for _, _, column, _, direction in parts
            ]
            result.indexes.append(DbIndex(name=name, unique=unique, columns=columns))
    return result


def inspect_relations(
    source: DbSourceInput, network: DbNetwork, table: str | None = None
) -> DbRelations:
    with _cursor(source, network) as cursor:
        params: dict[str, str] | tuple[str, str] | None = (
            (table, table) if table is not None else None
        )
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
        elif source.oracle_scope is not None:
            prefix, params = ora.selected(source.oracle_scope)
            sql = prefix + ora.RELATIONS
            if table is not None:
                params["target"] = table
                sql += f" AND (({ora.TARGET}) OR ({ora.same('r.full_name', ':target')}))"
            sql += (
                f" ORDER BY {ora.binary('t.full_name')}, {ora.binary('c.CONSTRAINT_NAME')},"
                " c.POSITION"
                f" FETCH FIRST {MAX_ROWS + 1} ROWS ONLY"
            )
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
        cursor.execute(sql, params)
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


def _read_grid(cursor: Any, cancel: QueryCancellation | None = None) -> DbGrid:
    if not cursor.description or len(cursor.description) > 256:
        raise InvalidRequestError("표시할 열을 1~256개로 지정하세요.")
    result = DbGrid(columns=[col[0] for col in cursor.description], rows=[])
    remaining = _MAX_CHARS
    for record in cursor:
        if cancel:
            cancel.check()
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


class _PlanUnavailable(Exception):
    """Fixed messages only. Never forward Oracle's diagnostic rows to the UI."""


def _read_plan(
    cursor: Any, source: DbSourceInput, sql: str, cancel: QueryCancellation | None
) -> DbGrid:
    if source.engine == "mysql":
        # Exhaust an unbuffered result before issuing EXPLAIN on the same connection.
        for _ in cursor:
            if cancel:
                cancel.check()
        if cancel:
            cancel.check()
        cursor.execute("EXPLAIN " + sql)
        plan = _read_grid(cursor, cancel)
    else:
        # The session is fresh. NULL selects its immediately preceding statement.
        # DISPLAY_CURSOR can return diagnostics as data when privileges are missing.
        if cancel:
            cancel.check()
        cursor.execute(
            "SELECT PLAN_TABLE_OUTPUT FROM TABLE("
            "SYS.DBMS_XPLAN.DISPLAY_CURSOR(NULL, NULL, 'BASIC +ROWS +COST'))"
        )
        plan = _read_grid(cursor, cancel)
        # Keep only the plan table. Oracle also returns SQL and diagnostics
        # as free text, and adaptive plans mark inactive steps with '-'.
        lines = [(row[0] or "").strip() for row in plan.rows]
        plan.rows = []
        output = iter(lines)
        for line in output:
            if re.fullmatch(r"\|\s*Id\s*\|\s*Operation\s*\|(?:.*\|)?", line, re.I):
                plan.columns = [name.strip() for name in line[1:-1].split("|")]
                break
        for line in output:
            if not plan.rows and re.fullmatch(r"-+", line):
                continue
            if not re.match(r"^\|[\s*\-+]*\d+\s*\|", line):
                break
            fields = line[1:-1].split("|")
            # Quoted object names may contain pipes. Count the trailing metrics from the right.
            if len(fields) > len(plan.columns) and "Name" in plan.columns:
                name = plan.columns.index("Name")
                end = name + 1 + len(fields) - len(plan.columns)
                fields[name:end] = ["|".join(fields[name:end])]
            if not line.endswith("|") or len(fields) != len(plan.columns):
                raise UnavailableError("계획 열을 확인할 수 없습니다.")
            plan.rows.append(
                [value.rstrip() if i == 1 else value.strip() for i, value in enumerate(fields)]
            )
        if not plan.rows:
            if any(
                re.search(r"no select privilege|insufficient privileges|ORA-01031", line, re.I)
                for line in lines
            ):
                raise _PlanUnavailable(
                    "Oracle 실행 계획 조회 권한이 부족합니다. DBMS_XPLAN 실행 권한과 "
                    "V$SESSION, V$SQL, V$SQL_PLAN, V$SQL_PLAN_STATISTICS_ALL 권한을 확인하세요."
                )
            if any(
                re.search(r"cannot fetch plan|could not be found|no longer in", line, re.I)
                for line in lines
            ):
                raise _PlanUnavailable(
                    "Oracle에서 직전 커서의 계획을 찾지 못했습니다. "
                    "커서가 공유 풀에서 제거되었을 수 있습니다."
                )
    if not plan.rows:
        raise UnavailableError("실행 계획을 확인할 수 없습니다.")
    return plan


def _oracle_columns(cursor: Any, names: list[str], scope: OracleScope) -> dict[str, set[str]]:
    if scope is not None:
        return ora.columns(cursor, scope, names)
    # Use current-user base tables, excluding synonyms, views and invisible columns.
    binds = ", ".join(f":{index + 1}" for index in range(len(names)))
    cursor.execute(
        f"SELECT t.TABLE_NAME, c.COLUMN_NAME{_ORACLE_COLUMN_SOURCE} "
        f"WHERE {_ORACLE_SCOPE} AND c.COLUMN_ID IS NOT NULL "
        f"AND t.TABLE_NAME IN ({binds})",
        names,
    )
    tables: dict[str, set[str]] = {}
    for table, column in cursor.fetchmany(64_000):
        tables.setdefault(table, set()).add(column)
    return tables


@contextmanager
def export_cursor(source: DbSourceInput, network: DbNetwork, sql: str) -> Iterator[Any]:
    if validate_sql(source.engine, sql, export=True, oracle_scope=source.oracle_scope) != sql:
        raise InvalidRequestError("내보내기 SQL을 다시 확인하세요.")
    with _cursor(source, network, export=True) as cursor:
        if source.engine == "oracle":
            check_oracle_references(
                sql,
                lambda names: _oracle_columns(cursor, names, source.oracle_scope),
                source.oracle_scope,
            )
            cursor.arraysize = 32
            cursor.execute(sql, fetch_decimals=True, fetch_lobs=True)
        else:
            cursor.execute(sql)
        yield cursor


def execute_query(
    source: DbSourceInput,
    network: DbNetwork,
    sql: str,
    *,
    include_plan: bool = False,
    cancel: QueryCancellation | None = None,
) -> DbResult:
    if validate_sql(source.engine, sql, oracle_scope=source.oracle_scope) != sql:
        raise InvalidRequestError("검증된 SQL 초안을 다시 확인하세요.")
    if cancel:
        cancel.check()
    with _cursor(source, network, cancel=cancel) as cursor:
        if source.engine == "oracle":
            check_oracle_references(
                sql,
                lambda names: _oracle_columns(cursor, names, source.oracle_scope),
                source.oracle_scope,
            )
        if cancel:
            cancel.check()
        cursor.execute(sql)
        grid = _read_grid(cursor, cancel)
        if cancel:
            cancel.check()
        result = DbResult(columns=grid.columns, rows=grid.rows, truncated=grid.truncated)
        if include_plan:
            try:
                result.plan = _read_plan(cursor, source, sql, cancel)
            except _PlanUnavailable as error:
                result.plan_error = str(error)
            except Exception:
                result.plan_error = (
                    "Oracle 실행 계획을 읽지 못했습니다. 직전 커서가 남아 있는지, "
                    "DBMS_XPLAN과 V$SQL_PLAN 등 성능 뷰에 접근할 수 있는지 확인하세요."
                    if source.engine == "oracle"
                    else "MySQL EXPLAIN 실패. 권한과 서버 지원 여부를 확인하세요."
                )
                if source.engine == "mysql":
                    raise _DiscardAfterExplain from None
    if cancel:
        cancel.check()
    return result
