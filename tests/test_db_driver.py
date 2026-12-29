import asyncio
import socket
import ssl
from collections.abc import Iterator
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, call, patch

import oracledb
import pymysql
import pytest
from pydantic import SecretStr, ValidationError

from ssd_studio.errors import InvalidRequestError, UnavailableError
from ssd_studio.services import db_driver as driver
from ssd_studio.services.db_models import DbEngine, DbNetwork, DbSourceInput

ORACLE_SCOPE = (
    "NLSSORT(SYS_CONTEXT('USERENV', 'CURRENT_SCHEMA'), 'NLS_SORT=BINARY') "
    "= NLSSORT(USER, 'NLS_SORT=BINARY')"
)


def source(engine: DbEngine = "mysql", tls: bool = True) -> DbSourceInput:
    return DbSourceInput(
        name="Sample",
        engine=engine,
        username="readonly",
        password=SecretStr("password1"),
        host="db.example",
        port=3306 if engine == "mysql" else 1521,
        database="orders",
        tls=tls,
    )


def network(proxy: str | None = None) -> DbNetwork:
    return DbNetwork(proxy, ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT))


@pytest.mark.parametrize("engine", ["mysql", "oracle"])
@pytest.mark.parametrize(
    "sql",
    [
        "SELECT c.name, COUNT(*) AS n FROM customers c "
        "JOIN orders o ON c.id = o.customer_id WHERE o.amount > 100 AND c.name LIKE 'Kim%' "
        "GROUP BY c.name HAVING COUNT(*) > 1 ORDER BY n DESC",
        "WITH f AS (SELECT * FROM orders WHERE status IN ('A', 'B')) SELECT * FROM f",
        "SELECT * FROM orders WHERE created_at > DATE '2025-01-01';",
        "SELECT id FROM orders WHERE name = 'O''Brien'",
        "SELECT * FROM orders WHERE amount BETWEEN 1 AND 2 LIMIT 10000",
    ],
)
def test_select_dialect_and_limit(engine: DbEngine, sql: str) -> None:
    checked = driver.validate_sql(engine, sql)
    assert checked.endswith("LIMIT 1001" if engine == "mysql" else "FETCH FIRST 1001 ROWS ONLY")
    assert driver.validate_sql(engine, checked) == checked
    assert "1001" not in driver.validate_sql(engine, "SELECT * FROM orders LIMIT 3")


@pytest.mark.parametrize("engine", ["mysql", "oracle"])
@pytest.mark.parametrize(
    "sql",
    [
        "SELECT FROM t",
        "UPDATE t SET n = 1",
        "SELECT * FROM t; DELETE FROM t",
        "WITH x AS (DELETE FROM t RETURNING *) SELECT * FROM x",
        "SELECT * FROM a JOIN other.b ON a.id=b.id",
        "SELECT other.t.name FROM t",
        "SELECT * FROM t@link",
        "SELECT * FROM t FOR UPDATE",
        "SELECT * FROM t LOCK IN SHARE MODE",
        "SELECT * INTO OUTFILE 'out' FROM t",
        "SELECT * FROM t /*! INTO DUMPFILE 'out' */",
        "SELECT NEXTVAL FROM seq",
        "SELECT seq.nextval FROM dual",
        "SELECT @var := 1",
        "SELECT LOAD_FILE('hidden')",
        "SELECT * FROM t WHERE GET_LOCK('x', 5) = 1",
        "SELECT my_pkg.work() FROM dual",
        "SELECT * FROM (SELECT custom_fn() FROM t) q",
        "SELECT * FROM t WHERE id IN (SELECT id FROM other.t)",
        "SELECT * FROM x FETCH FIRST 10 PERCENT ROWS ONLY",
    ],
)
def test_invalid_sql_is_blocked_before_opening(engine: DbEngine, sql: str) -> None:
    with patch.object(driver, "_connect") as connect, pytest.raises(InvalidRequestError):
        driver.execute_query(source(engine), network(), sql)
    connect.assert_not_called()


@pytest.mark.parametrize(
    ("sql", "reason"),
    [
        ("-- private\nSELECT 1", "주석"),
        ("SELECT 1; SELECT 'private'", "세미콜론"),
        ("DELETE FROM private", "읽기 전용"),
        ("SELECT * FROM private FOR UPDATE", "잠금"),
        ("SELECT * FROM private.orders", "DB명"),
        ("SELECT private.orders.id FROM orders", "별칭"),
        ("SELECT 1 UNION SELECT 'private'", "UNION"),
        ("SELECT YEAR(private) FROM orders", "날짜 함수"),
        ("SELECT\n private('hidden') FROM orders", "2행"),
        ("SELECT * FROM orders WHERE private = (", "SQL 구문"),
    ],
)
def test_sql_validation_explains_rejection_without_echoing_input(sql: str, reason: str) -> None:
    for export in (True, False):
        with pytest.raises(InvalidRequestError, match=reason) as error:
            driver.validate_sql("mysql", sql, export=export)
        assert error.value.code == "db_sql_invalid"
        assert "private" not in str(error.value) and "hidden" not in str(error.value)


def test_source_input_redaction_and_host_validation() -> None:
    assert "password1" not in repr(source())
    assert "secret" not in repr(network("http://u:secret@proxy.example"))
    with pytest.raises(ValidationError):
        DbSourceInput.model_validate({**source().model_dump(), "host": "db\r\nheader: malicious"})


@pytest.mark.parametrize("engine", ["mysql", "oracle"])
def test_bounded_execution_and_read_only_transaction(engine: DbEngine) -> None:
    checked = driver.validate_sql(engine, "SELECT id, name FROM orders")
    with patch.object(driver, "_connect") as connect:
        connection = connect.return_value
        cursor = connection.cursor.return_value
        cursor.fetchmany.return_value = [("ORDERS", "ID"), ("ORDERS", "NAME")]
        cursor.description = [("id",), ("name",)]
        cursor.__iter__.return_value = [(1, None), (2, "A" * 6000)] + [(3, "name")] * 999
        result = driver.execute_query(source(engine), network(), checked)
    assert result.truncated and len(result.rows) == 1000
    assert result.rows[0] == ["1", None]
    assert result.rows[1] == ["2", "A" * 4096]
    read_only = "START TRANSACTION READ ONLY" if engine == "mysql" else "SET TRANSACTION READ ONLY"
    assert call(read_only) in cursor.execute.call_args_list[:-1]
    assert cursor.execute.call_args_list[-1] == call(checked)
    connection.rollback.assert_called_once()
    connection.close.assert_called_once()
    cursor.close.assert_called_once()


@pytest.mark.parametrize("engine", ["mysql", "oracle"])
def test_schema_uses_bound_name_and_errors_hide_driver_details(engine: DbEngine) -> None:
    table = "a' or '1'='1"
    with patch.object(driver, "_connect") as connect:
        conn = connect.return_value
        cursor = conn.cursor.return_value
        cursor.fetchmany.return_value = [("id", "NUMBER", None, None, None)]
        schema = driver.inspect_schema(source(engine), network(), table)
        assert schema.columns[0].name == "id"
        sql, params = cursor.execute.call_args.args
        assert table not in sql and params == (table,)
        cursor.execute.side_effect = RuntimeError("password1")
        with pytest.raises(UnavailableError) as error:
            driver.inspect_schema(source(engine), network(), table)
        assert "password1" not in str(error.value)
        assert conn.rollback.call_count == conn.close.call_count == 2


@pytest.mark.parametrize(("engine", "yes", "no"), [("mysql", "YES", "NO"), ("oracle", "Y", "N")])
def test_schema_reads_comments_nullability_and_exact_table_in_one_query(
    engine: DbEngine, yes: str, no: str
) -> None:
    table = "주문Orders"
    identifier_comment = "주문 식별자 %_ '\"\n다음 줄"
    with patch.object(driver, "_connect") as connect:
        cursor = connect.return_value.cursor.return_value
        cursor.fetchmany.return_value = [
            ("주문번호", "NUMBER", no, identifier_comment, "최근 주문"),
            ("날짜", "DATE", yes, "  \t", "최근 주문"),
            ("메모", "VARCHAR", "unexpected", "설" * 512, "최근 주문"),
            ("설명", "VARCHAR", None, None, "최근 주문"),
        ]
        schema = driver.inspect_schema(source(engine), network(), table)

    assert schema.table_comment == "최근 주문" and not schema.truncated
    assert [column.name for column in schema.columns] == ["주문번호", "날짜", "메모", "설명"]
    assert [column.nullable for column in schema.columns] == [False, True, None, None]
    assert [column.comment for column in schema.columns] == [
        identifier_comment,
        None,
        "설" * 512,
        None,
    ]
    reads = [c for c in cursor.execute.call_args_list if c.args[0].startswith("SELECT")]
    assert len(reads) == 1
    sql, params = reads[0].args
    assert params == (table,) and table not in sql
    if engine == "mysql":
        assert "c.COLUMN_COMMENT, t.TABLE_COMMENT" in sql
        assert "c.IS_NULLABLE" in sql and "information_schema.TABLES" in sql
        assert "CAST(t.TABLE_NAME AS BINARY) = CAST(c.TABLE_NAME AS BINARY)" in sql
        assert "CAST(c.TABLE_NAME AS BINARY) = CAST(%s AS BINARY)" in sql
        assert "ORDER BY c.ORDINAL_POSITION LIMIT 1001" in sql
    else:
        assert "c.NULLABLE" in sql
        assert "SYS.USER_TAB_COMMENTS" in sql and "SYS.USER_COL_COMMENTS" in sql
        assert "SYS.USER_TABLES" in sql and "SYS.USER_TAB_COLUMNS" in sql
        assert ORACLE_SCOPE in sql
        assert "NLSSORT(c.TABLE_NAME, 'NLS_SORT=BINARY') = NLSSORT(:1, 'NLS_SORT=BINARY')" in sql
        assert "ORDER BY c.COLUMN_ID FETCH FIRST 1001 ROWS ONLY" in sql
    cursor.fetchmany.assert_called_once_with(1001)


@pytest.mark.parametrize("engine", ["mysql", "oracle"])
def test_schema_does_not_mix_case_sensitive_table_names(engine: DbEngine) -> None:
    catalog = [
        ("Orders", ("existing", "NUMBER", None, None, " \t")),
        ("orders", ("other", "NUMBER", None, "다른 열", "다른 테이블")),
    ]
    with patch.object(driver, "_connect") as connect:
        cursor = connect.return_value.cursor.return_value
        exact_comparison = (
            "CAST(c.TABLE_NAME AS BINARY) = CAST(%s AS BINARY)"
            if engine == "mysql"
            else "NLSSORT(c.TABLE_NAME, 'NLS_SORT=BINARY') = NLSSORT(:1, 'NLS_SORT=BINARY')"
        )

        def fetch(count: int) -> list[tuple[str, str, None, str | None, str]]:
            sql, params = cursor.execute.call_args.args
            name = params[0]
            if exact_comparison in sql:
                return [row for table, row in catalog if table == name][:count]
            return [row for table, row in catalog if table.casefold() == name.casefold()][:count]

        cursor.fetchmany.side_effect = fetch
        schema = driver.inspect_schema(source(engine), network(), "Orders")
        assert [column.name for column in schema.columns] == ["existing"]
        assert schema.table_comment is None and not schema.truncated
        missing = driver.inspect_schema(source(engine), network(), "ORDERS")
        assert not missing.columns and missing.table_comment is None and not missing.truncated


@pytest.mark.parametrize("engine", ["mysql", "oracle"])
@pytest.mark.parametrize(
    ("table_comment", "column_comment"), [("테" * 513, "설"), ("테", "설" * 513)]
)
def test_schema_flags_each_shortened_comment(
    engine: DbEngine, table_comment: str, column_comment: str
) -> None:
    with patch.object(driver, "_connect") as connect:
        cursor = connect.return_value.cursor.return_value
        cursor.fetchmany.return_value = [("id", "NUMBER", None, column_comment, table_comment)]
        schema = driver.inspect_schema(source(engine), network(), "orders")
    assert schema.truncated
    assert schema.table_comment == ("테" * 511 + "…" if len(table_comment) > 512 else table_comment)
    assert schema.columns[0].comment == (
        "설" * 511 + "…" if len(column_comment) > 512 else column_comment
    )


@pytest.mark.parametrize("engine", ["mysql", "oracle"])
@pytest.mark.parametrize("detail", [True, False])
def test_catalog_retries_without_comments_on_driver_error(engine: DbEngine, detail: bool) -> None:
    error_type = pymysql.OperationalError if engine == "mysql" else oracledb.DatabaseError
    with patch.object(driver, "_connect") as connect:
        connection = connect.return_value
        cursor = connection.cursor.return_value
        rows = (
            [("ID", "NUMBER", "YES" if engine == "mysql" else "Y", None, None)]
            if detail
            else [("Orders", "ID", "NUMBER", None)]
        )
        cursor.fetchmany.side_effect = [error_type("private database error"), rows]
        if detail:
            schema = driver.inspect_schema(source(engine), network(), "Orders")
            assert schema.truncated and schema.table_comment is None
            assert schema.columns[0].name == "ID" and schema.columns[0].nullable is True
            assert schema.columns[0].comment is None
        else:
            matches = driver.inspect_columns(source(engine), network(), "ID")
            assert matches.truncated and matches.columns[0].table == "Orders"
            assert matches.columns[0].comment is None

    reads = [c for c in cursor.execute.call_args_list if c.args[0].startswith("SELECT")]
    assert len(reads) == 2 and reads[0].args[1] == reads[1].args[1]
    commentless = reads[1].args[0]
    assert "c.COLUMN_COMMENT" not in commentless and "information_schema.TABLES" not in commentless
    assert "SYS.USER_COL_COMMENTS" not in commentless and "SYS.USER_TAB_COMMENTS" not in commentless
    assert "ORDER BY" in commentless and "1001" in commentless
    connection.rollback.assert_called_once()
    connection.close.assert_called_once()


@pytest.mark.parametrize("engine", ["mysql", "oracle"])
def test_table_search_filters_before_limiting_and_binds_literal_text(engine: DbEngine) -> None:
    catalog = [f"item{i:04}" for i in range(1001)] + ["salesABC2026", "sales%_2026"]
    with patch.object(driver, "_connect") as connect:
        cursor = connect.return_value.cursor.return_value
        bind = "%s" if engine == "mysql" else ":1"
        limit = "LIMIT 1001" if engine == "mysql" else "FETCH FIRST 1001 ROWS ONLY"
        predicate = f"INSTR(LOWER(TABLE_NAME), LOWER({bind})) > 0"

        def fetch(count: int) -> list[tuple[str]]:
            sql, params = cursor.execute.call_args.args
            names = catalog
            if predicate in sql:
                names = [name for name in names if params[0].lower() in name.lower()]
            return [(name,) for name in names[:count]]

        cursor.fetchmany.side_effect = fetch
        for blank in (None, ""):
            default = driver.inspect_schema(source(engine), network(), search=blank)
            assert default.tables == catalog[:1000] and default.truncated
            assert "INSTR" not in cursor.execute.call_args.args[0]
            assert cursor.execute.call_args.args[0].startswith("SELECT TABLE_NAME FROM ")
            assert not default.columns and default.table_comment is None

        found = driver.inspect_schema(source(engine), network(), search="LeS%_")
        sql, params = cursor.execute.call_args.args
        assert params == ("LeS%_",) and params[0] not in sql
        assert sql.endswith(f"AND {predicate} ORDER BY TABLE_NAME {limit}")
        assert found.tables == ["sales%_2026"] and not found.truncated
        assert driver.inspect_schema(source(engine), network(), search="item").truncated
        missing = driver.inspect_schema(source(engine), network(), search="unknown")
        assert not missing.tables and not missing.truncated


@pytest.mark.parametrize("engine", ["mysql", "oracle"])
def test_column_search_filters_schema_before_limit_and_binds_literal_text(engine: DbEngine) -> None:
    catalog: list[tuple[str, str, str, str | None]] = [
        (f"Early{i:04}", f"ITEM{i:04}", "NUMBER", None) for i in range(1001)
    ]
    catalog.extend(
        [
            ("Later", "z열AB%_2026", "VARCHAR", "설" * 513),
            ("Later", "a열ab%_2027", "VARCHAR", " \t"),
            ("Later", "열ABXY2026", "VARCHAR", None),
        ]
    )
    with patch.object(driver, "_connect") as connect:
        cursor = connect.return_value.cursor.return_value

        def fetch(count: int) -> list[tuple[str, str, str, str | None]]:
            sql, params = cursor.execute.call_args.args
            assert sql.index("INSTR(") < sql.index("ORDER BY") < sql.index("1001")
            assert params[0] not in sql
            assert count == 1001
            return [record for record in catalog if params[0].lower() in record[1].lower()][:count]

        cursor.fetchmany.side_effect = fetch
        matches = driver.inspect_columns(source(engine), network(), "열Ab%_")
        assert matches.truncated
        assert [column.model_dump() for column in matches.columns] == [
            {
                "table": "Later",
                "column": "z열AB%_2026",
                "type": "VARCHAR",
                "comment": "설" * 511 + "…",
            },
            {"table": "Later", "column": "a열ab%_2027", "type": "VARCHAR", "comment": None},
        ]
        reads = [c for c in cursor.execute.call_args_list if c.args[0].startswith("SELECT")]
        assert len(reads) == 1
        sql, params = reads[0].args
        assert params == ("열Ab%_",) and " LIKE " not in sql
        if engine == "mysql":
            assert "CAST(c.TABLE_SCHEMA AS BINARY) = CAST(DATABASE() AS BINARY)" in sql
            assert "INSTR(CAST(LOWER(c.COLUMN_NAME) AS BINARY), CAST(LOWER(%s) AS BINARY))" in sql
            assert "ORDER BY c.TABLE_NAME" in sql and sql.endswith("c.ORDINAL_POSITION LIMIT 1001")
        else:
            assert "SYS.USER_TABLES" in sql and "SYS.USER_COL_COMMENTS" in sql
            assert ORACLE_SCOPE in sql
            assert "c.COLUMN_ID IS NOT NULL" in sql
            assert "INSTR(LOWER(c.COLUMN_NAME), LOWER(:1))" in sql
            assert sql.endswith(
                "ORDER BY c.TABLE_NAME, NLSSORT(c.TABLE_NAME, 'NLS_SORT=BINARY'), c.COLUMN_ID"
                " FETCH FIRST 1001 ROWS ONLY"
            )
        overflow = driver.inspect_columns(source(engine), network(), "item")
        assert len(overflow.columns) == 1000 and overflow.truncated
        assert overflow.columns[-1].column == "ITEM0999"
        missing = driver.inspect_columns(source(engine), network(), "not present")
        assert not missing.columns and not missing.truncated


@pytest.mark.parametrize(
    ("engine", "expected"),
    [
        ("mysql", "SELECT * FROM `Order Items` LIMIT 50"),
        ("oracle", 'SELECT * FROM "Order Items" FETCH FIRST 50 ROWS ONLY'),
    ],
)
def test_preview_only_reads_catalog_and_builds_valid_sql(engine: DbEngine, expected: str) -> None:
    with patch.object(driver, "_connect") as connect:
        connection = connect.return_value
        cursor = connection.cursor.return_value
        cursor.__iter__.return_value = [("ORDER ITEMS",), ("Order Items",)]
        preview = driver.preview_sql(source(engine), network(), "Order Items")
        assert preview == expected and driver.validate_sql(engine, preview) == expected
        reads = [c for c in cursor.execute.call_args_list if c.args[0].startswith("SELECT")]
        assert len(reads) == 1
        sql, params = reads[0].args
        assert "Order Items" not in sql and params == ("Order Items",)
        if engine == "mysql":
            assert "information_schema.TABLES" in sql
            assert "TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s" in sql
        else:
            assert "SYS.USER_TABLES" in sql and "TABLE_NAME = :1" in sql
            assert ORACLE_SCOPE in sql
        connection.rollback.assert_called_once()
        connection.close.assert_called_once()


@pytest.mark.parametrize("engine", ["mysql", "oracle"])
@pytest.mark.parametrize("rows", [[], [("ORDERS",)]])
def test_preview_requires_exact_match(engine: DbEngine, rows: list[tuple[str]]) -> None:
    with patch.object(driver, "_connect") as connect:
        cursor = connect.return_value.cursor.return_value
        cursor.__iter__.return_value = rows
        with pytest.raises(InvalidRequestError):
            driver.preview_sql(source(engine), network(), "orders")
        assert cursor.execute.call_args.args[1] == ("orders",)


@pytest.mark.parametrize(("engine", "quote"), [("mysql", "`"), ("oracle", '"')])
def test_preview_escapes_quotes_and_keeps_sql_restrictions(engine: DbEngine, quote: str) -> None:
    table = f"x{quote}y"
    with patch.object(driver, "_connect") as connect:
        cursor = connect.return_value.cursor.return_value
        cursor.__iter__.return_value = [(table,)]
        sql = driver.preview_sql(source(engine), network(), table)
        assert f"{quote}x{quote}{quote}y{quote}" in sql
        with pytest.raises(InvalidRequestError):
            driver.validate_sql(engine, sql)


def test_mysql_connect_via_http_proxy_preserves_coalesced_greeting() -> None:
    client, proxy = socket.socketpair()
    with client, proxy, patch.object(driver.socket, "create_connection", return_value=client):
        client.settimeout(2)
        proxy.settimeout(2)
        proxy.sendall(b"HTTP/1.1 200 Tunnel\r\nHeader: ok\r\n\r\ngreeting")
        settings = network("http://user:pass@proxy.example:8080")
        with patch.object(driver.pymysql, "connect") as connect:
            driver.test_connection(source(), settings)
            assert connect.call_args.kwargs["ssl"] is settings.ssl_context
            assert connect.call_args.kwargs["local_infile"] is False
            connect.return_value.connect.assert_called_once_with(sock=client)
        request = proxy.recv(512)
        assert request.startswith(b"CONNECT db.example:3306 HTTP/1.1\r\n")
        assert b"Proxy-Authorization: Basic" in request
        assert client.recv(8) == b"greeting"


def test_mysql_tls_is_required_before_authentication() -> None:
    settings = network()
    with patch.object(driver.pymysql.connections.Connection, "connect"):
        conn = driver._connect(source(), settings)
        assert conn.ctx is settings.ssl_context
        assert conn.ssl and conn._ssl_required


def test_oracle_thin_tcps_and_proxy() -> None:
    settings = network("http://proxy.example:8080")
    with patch.object(driver.oracledb, "connect") as connect:
        driver.inspect_schema(source("oracle"), settings)
        kwargs = connect.call_args.kwargs
        assert kwargs["ssl_context"] is settings.ssl_context and kwargs["ssl_server_dn_match"]
        assert kwargs["protocol"] == "tcps"
        assert kwargs["https_proxy"] == "proxy.example" and kwargs["https_proxy_port"] == 8080
        assert kwargs["service_name"] == "orders"
        assert connect.return_value.call_timeout > 0


@pytest.mark.parametrize("sid", [True, False])
def test_oracle_test_and_queries_use_same_target(sid: bool) -> None:
    spec = source("oracle", False).model_copy(update={"oracle_sid": sid, "port": 1621})
    settings = network()
    with (
        patch.object(oracledb, "connect_async") as probe,
        patch.object(oracledb, "connect") as connect,
    ):
        conn = probe.return_value.__aenter__.return_value = MagicMock(spec=oracledb.AsyncConnection)
        cursor = conn.cursor.return_value.__enter__.return_value
        cursor.execute = AsyncMock()
        cursor.fetchone = AsyncMock(return_value=(1,))
        conn.rollback = AsyncMock()
        driver.test_connection(spec, settings)
        driver._connect(spec, settings)
        params = dict(probe.call_args.kwargs)
        assert callable(params["round_trip_callback"])
        params["round_trip_callback"] = None
        assert params == connect.call_args.kwargs
        descriptor = oracledb.ConnectParams(**probe.call_args.kwargs).get_connect_string()
        assert descriptor and "(PROTOCOL=tcp)" in descriptor and "(PORT=1621)" in descriptor
        assert ("(SID=orders)" if sid else "(SERVICE_NAME=orders)") in descriptor
        assert cursor.execute.await_args_list == [
            call("SET TRANSACTION READ ONLY"),
            call("SELECT 1 FROM SYS.DUAL"),
        ]
        conn.rollback.assert_awaited_once()
        probe.return_value.__aexit__.assert_awaited_once()


def test_oracle_test_redacts_tls_failure_and_reports_route() -> None:
    with patch.object(oracledb, "connect_async") as probe:
        failure = oracledb.OperationalError("password1")
        failure.__cause__ = ssl.SSLCertVerificationError("private host")
        probe.return_value.__aenter__.side_effect = failure
        with pytest.raises(UnavailableError, match="인증서 검증") as error:
            driver.test_connection(source("oracle"), network("http://proxy.example"))
        assert "TCPS" in error.value.message and "HTTP 프록시" in error.value.message
        assert "password1" not in error.value.message and "private" not in error.value.message


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        ("DPY-6003", "리스너"),
        ("DPY-3010", "서버 버전"),
        ("DPY-3015", "암호 검증"),
        ("ORA-01017", "인증에 실패"),
        ("ORA-28000", "ORA-28000"),
        ("ORA-01017 private", "연결 테스트에 실패"),
    ],
)
def test_oracle_test_only_shows_safe_nested_codes(code: str, expected: str) -> None:
    failure = oracledb.OperationalError(SimpleNamespace(full_code="DPY-6005"))
    failure.__cause__ = oracledb.DatabaseError(SimpleNamespace(full_code=code, message="private"))
    with patch.object(oracledb, "connect_async") as probe:
        probe.return_value.__aenter__.side_effect = failure
        with pytest.raises(UnavailableError) as error:
            driver.test_connection(source("oracle"), network())
        message = error.value.message
        assert expected in message and "private" not in message
        if "private" not in code:
            assert code in message and "DPY-6005" not in message


def test_oracle_test_reports_socket_refusal_without_details() -> None:
    failure = oracledb.OperationalError(SimpleNamespace(full_code="DPY-6005"))
    failure.__cause__ = ConnectionRefusedError("private")
    with patch.object(oracledb, "connect_async") as probe:
        probe.return_value.__aenter__.side_effect = failure
        with pytest.raises(UnavailableError, match="연결이 거부") as error:
            driver.test_connection(source("oracle", False), network())
        assert "직접 연결" in error.value.message and "private" not in error.value.message


@pytest.mark.parametrize(("tls", "stage"), [(True, "연결 준비"), (False, "Oracle 응답 대기")])
async def test_oracle_test_closes_silent_handshake(
    monkeypatch: pytest.MonkeyPatch, tls: bool, stage: str
) -> None:
    closed = asyncio.Event()

    async def accept(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            await reader.read()
            closed.set()
        finally:
            writer.close()

    monkeypatch.setattr(driver, "_ORACLE_TEST_TIMEOUT", 1)
    async with await asyncio.start_server(accept, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        spec = source("oracle", tls).model_copy(update={"host": "127.0.0.1", "port": port})
        async with asyncio.timeout(5):
            with pytest.raises(UnavailableError, match="직접 연결") as error:
                await asyncio.to_thread(driver.test_connection, spec, network())
            assert error.value.code == "db_test_timeout"
            assert stage in error.value.message
            await closed.wait()


@pytest.mark.parametrize(
    ("config", "proxy"),
    [
        (source(), "https://proxy.example"),
        (source("oracle", False), "http://proxy.example"),
        (source("oracle"), "http://user:pass@proxy.example"),
    ],
)
def test_unsupported_proxy_never_falls_back_to_direct(config: DbSourceInput, proxy: str) -> None:
    connect = MagicMock()
    with (
        patch.object(driver.pymysql, "connect", connect),
        patch.object(driver.oracledb, "connect", connect),
        patch.object(driver.oracledb, "connect_async", connect),
        pytest.raises(InvalidRequestError),
    ):
        driver.test_connection(config, network(proxy))
    connect.assert_not_called()


def test_real_oracle_parameters_accept_direct_and_proxied_thin_connections() -> None:
    for proxy in (None, "http://proxy.example:8080"):
        with patch.object(driver.oracledb, "connect") as connect:
            driver._connect(source("oracle"), network(proxy))
        params = driver.oracledb.ConnectParams(**connect.call_args.kwargs)
        descriptor = params.get_connect_string()
        assert descriptor and "(PROTOCOL=tcps)" in descriptor
        assert ("HTTPS_PROXY=" in descriptor) == bool(proxy)


@pytest.mark.parametrize("engine", ["mysql", "oracle"])
def test_relations_restrict_references_to_same_schema(engine: DbEngine) -> None:
    with patch.object(driver, "_connect") as connect:
        cursor = connect.return_value.cursor.return_value
        cursor.fetchmany.return_value = [("orders", "customer_id", "customers", "id", "fk")] * 1001
        result = driver.inspect_relations(source(engine), network())
        sql = cursor.execute.call_args.args[0]
        if engine == "mysql":
            assert (
                "TABLE_SCHEMA = DATABASE()" in sql and "REFERENCED_TABLE_SCHEMA = DATABASE()" in sql
            )
        else:
            assert "f.R_OWNER = USER" in sql and "p.POSITION = c.POSITION" in sql
        assert result.truncated and len(result.relations) == 1000
        assert result.relations[0].model_dump() == {
            "table": "orders",
            "column": "customer_id",
            "referenced_table": "customers",
            "referenced_column": "id",
        }


@pytest.mark.parametrize("engine", ["mysql", "oracle"])
def test_relations_bind_both_directions_before_order_and_limit(engine: DbEngine) -> None:
    table = "order_'items"
    with patch.object(driver, "_connect") as connect:
        cursor = connect.return_value.cursor.return_value
        cursor.fetchmany.return_value = []
        result = driver.inspect_relations(source(engine), network(), table)
        assert result.relations == [] and not result.truncated
        sql, params = cursor.execute.call_args.args
        assert params == (table, table) and table not in sql
        if engine == "mysql":
            assert "TABLE_SCHEMA = DATABASE() AND REFERENCED_TABLE_SCHEMA = DATABASE()" in sql
            assert sql.endswith(
                "AND (TABLE_NAME = %s OR REFERENCED_TABLE_NAME = %s) "
                "ORDER BY TABLE_NAME, CONSTRAINT_NAME, ORDINAL_POSITION LIMIT 1001"
            )
        else:
            assert "f.R_OWNER = USER" in sql and "p.POSITION = c.POSITION" in sql
            assert sql.endswith(
                "AND (c.TABLE_NAME = :1 OR p.TABLE_NAME = :2) "
                "ORDER BY c.TABLE_NAME, c.CONSTRAINT_NAME, c.POSITION FETCH FIRST 1001 ROWS ONLY"
            )
        cursor.fetchmany.assert_called_once_with(1001)


@pytest.mark.parametrize("engine", ["mysql", "oracle"])
@pytest.mark.parametrize("leading", [998, 999, 1000])
def test_filtered_relations_only_drop_an_unfinished_key(engine: DbEngine, leading: int) -> None:
    rows = [("items", f"ref{i}", "orders", "id", f"fk{i:04}") for i in range(leading)]
    rows.extend(
        [
            ("items", "store", "orders", "store_id", "fk_order"),
            ("items", "number", "orders", "id", "fk_order"),
        ]
    )
    with patch.object(driver, "_connect") as connect:
        cursor = connect.return_value.cursor.return_value
        cursor.fetchmany.return_value = rows[:1001]
        result = driver.inspect_relations(source(engine), network(), "items")
        assert result.truncated == (leading > 998)
        assert len(result.relations) == (999 if leading == 999 else 1000)
        columns = [r.column for r in result.relations if r.constraint_name == "fk_order"]
        assert columns == (["store", "number"] if leading == 998 else [])


@pytest.mark.parametrize("engine", ["mysql", "oracle"])
def test_plan_uses_just_approved_query_on_same_connection(engine: DbEngine) -> None:
    sql = driver.validate_sql(engine, "SELECT id FROM orders")
    with patch.object(driver, "_connect") as connect:
        cursor = connect.return_value.cursor.return_value
        cursor.description = [("id",)]
        cursor.fetchmany.return_value = [("ORDERS", "ID")]
        main_rows = iter([(12,)])
        plan_rows = (
            iter([("SCAN",)])
            if engine == "mysql"
            else iter(
                [
                    ("| 0 | private SQL |",),
                    ("  | Id | Operation | Name | Rows |",),
                    ("------------------------",),
                    ("  |  0 | SELECT STATEMENT | | 2 |",),
                    ("|- *1 |   TABLE ACCESS FULL | A|B | 2 |",),
                    ("------------------------",),
                    ("| 2 | private diagnostics |",),
                ]
            )
        )
        cursor.__iter__.side_effect = lambda: (
            main_rows if cursor.execute.call_args == call(sql) else plan_rows
        )
        result = driver.execute_query(source(engine), network(), sql, include_plan=True)
        connect.assert_called_once()
        assert cursor.execute.call_args_list[-2] == call(sql)
        plan_sql = cursor.execute.call_args.args[0]
        assert result.rows == [["12"]] and result.plan and not result.plan_error
        if engine == "mysql":
            assert plan_sql == "EXPLAIN " + sql and result.plan.rows == [["SCAN"]]
        else:
            assert "SYS.DBMS_XPLAN.DISPLAY_CURSOR(NULL, NULL," in plan_sql
            assert result.plan.columns == ["Id", "Operation", "Name", "Rows"]
            assert result.plan.rows == [
                ["0", " SELECT STATEMENT", "", "2"],
                ["- *1", "   TABLE ACCESS FULL", "A|B", "2"],
            ]


@pytest.mark.parametrize("failure", ["drain", "execute", "fetch", "error_packet"])
def test_mysql_lost_connection_during_explain_keeps_completed_rows(failure: str) -> None:
    sql = driver.validate_sql("mysql", "SELECT id FROM orders")
    with patch.object(driver, "_connect") as connect:
        connection = connect.return_value
        connection.open = True
        connection.rollback.side_effect = RuntimeError("lost connection")
        cursor = connection.cursor.return_value
        cursor.description = [("id",)]
        cursor._result.unbuffered_active = True

        def disconnect() -> None:
            connection.open = failure == "error_packet"
            raise RuntimeError("lost connection")

        def close() -> None:
            if cursor._result.unbuffered_active:
                raise RuntimeError("cannot drain a disconnected cursor")

        def rows() -> Iterator[tuple[int]]:
            if cursor.__iter__.call_count == 1:
                yield (12,)
            elif failure == "drain" or cursor.__iter__.call_count == 3:
                disconnect()

        def run(statement: str) -> None:
            if failure in ("execute", "error_packet") and statement.startswith("EXPLAIN "):
                disconnect()

        cursor.close.side_effect = close
        cursor.__iter__.side_effect = rows
        cursor.execute.side_effect = run
        result = driver.execute_query(source("mysql"), network(), sql, include_plan=True)
        assert result.rows == [["12"]] and result.plan is None and result.plan_error
        cursor.close.assert_called_once()
        connection.rollback.assert_not_called()
        connection.close.assert_called_once()


@pytest.mark.parametrize("diagnostics_as_data", [True, False])
def test_oracle_plan_denied_preserves_results_and_redacts_diagnostics(
    diagnostics_as_data: bool,
) -> None:
    sql = driver.validate_sql("oracle", "SELECT id FROM orders")
    with patch.object(driver, "_connect") as connect:
        cursor = connect.return_value.cursor.return_value
        cursor.description = [("id",)]
        cursor.fetchmany.return_value = [("ORDERS", "ID")]
        cursor.__iter__.side_effect = [iter([(12,)]), iter([("| 1 | ORA-xxxxx password1 |",)])]
        if not diagnostics_as_data:
            cursor.execute.side_effect = [None, None, None, Exception("ORA-xxxxx password1")]
        result = driver.execute_query(source("oracle"), network(), sql, include_plan=True)
        assert result.rows == [["12"]] and result.plan is None and result.plan_error
        assert "password1" not in result.model_dump_json()
        connect.return_value.rollback.assert_called_once()


_ORACLE_COLUMNS = [
    ("ORDERS", "ID"),
    ("ORDERS", "CUSTOMER_ID"),
    ("ORDERS", "AMOUNT"),
    ("CUSTOMERS", "ID"),
    ("CUSTOMERS", "NAME"),
    ("Customers", "Display Name"),
]


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT c.name, SUM(o.amount) AS total FROM orders o JOIN customers c "
        "ON c.id = o.customer_id WHERE o.amount > 10 GROUP BY c.name "
        "HAVING COUNT(*) > 1 ORDER BY total DESC",
        "SELECT * FROM orders WHERE customer_id IN (SELECT id FROM customers)",
        "WITH f AS (SELECT o.* FROM orders o) SELECT f.amount FROM f",
        'SELECT c."Display Name" FROM "Customers" c',
        "SELECT orders.id FROM orders",
        "SELECT * FROM orders JOIN customers USING (id)",
        "SELECT a.identifier FROM (SELECT c.id AS identifier FROM customers c) a",
    ],
)
def test_oracle_resolves_each_scope_before_execution(sql: str) -> None:
    checked = driver.validate_sql("oracle", sql)
    with patch.object(driver, "_connect") as connect:
        cursor = connect.return_value.cursor.return_value
        cursor.description = [("id",)]
        cursor.fetchmany.return_value = _ORACLE_COLUMNS
        driver.execute_query(source("oracle"), network(), checked)
        calls = cursor.execute.call_args_list
        assert calls[0] == call("SET TRANSACTION READ ONLY")
        assert calls[-1] == call(checked)
        statement, names = calls[-2].args
        assert "SYS.USER_TABLES" in statement and "SYS.USER_TAB_COLUMNS" in statement
        assert ":1" in statement and set(names) <= {table for table, _ in _ORACLE_COLUMNS}
        assert ORACLE_SCOPE in statement
        assert "NLSSORT(c.TABLE_NAME, 'NLS_SORT=BINARY') = NLSSORT(t.TABLE_NAME," in statement


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT no_arg FROM orders",
        "SELECT pkg.no_arg FROM orders",
        "SELECT * FROM orders WHERE no_arg = 1",
        "SELECT * FROM orders HAVING no_arg > 0",
        "SELECT id AS no_arg FROM orders WHERE no_arg = 1",
        "SELECT id AS no_arg FROM orders ORDER BY no_arg + 1",
        "SELECT id FROM orders ORDER BY no_arg",
        "SELECT c.amount FROM orders o JOIN customers c ON o.customer_id = c.id",
        "SELECT * FROM orders o JOIN customers c ON c.id = no_arg",
        "SELECT * FROM orders JOIN customers USING (amount)",
        "SELECT * FROM orders a JOIN orders b ON c.name = 'x' JOIN customers c ON c.id = a.id",
        "SELECT * FROM unverified_synonym",
        "SELECT * FROM orders WHERE customer_id IN (SELECT amount FROM customers)",
        "WITH f AS (SELECT id FROM orders) SELECT amount FROM f",
        "SELECT x.no_arg FROM (SELECT id FROM orders) x",
        'SELECT "id" FROM orders',
        "SELECT no_arg",
    ],
)
def test_oracle_never_submits_unresolved_names(sql: str) -> None:
    checked = driver.validate_sql("oracle", sql)
    with patch.object(driver, "_connect") as connect:
        cursor = connect.return_value.cursor.return_value
        cursor.fetchmany.return_value = _ORACLE_COLUMNS
        with pytest.raises(InvalidRequestError):
            driver.execute_query(source("oracle"), network(), checked)
        assert call(checked) not in cursor.execute.call_args_list
        connect.return_value.rollback.assert_called_once()


def test_oracle_reference_error_suggests_supported_row_limit() -> None:
    checked = driver.validate_sql("oracle", "SELECT * FROM orders WHERE ROWNUM <= 10")
    with pytest.raises(InvalidRequestError, match="FETCH FIRST"):
        driver.check_oracle_references(checked, lambda _: {"ORDERS": {"ID"}})


def test_oracle_dual_is_only_for_constants() -> None:
    checked = driver.validate_sql("oracle", "SELECT 42 AS answer FROM dual")
    assert "FROM SYS.DUAL" in checked
    with patch.object(driver, "_connect") as connect:
        cursor = connect.return_value.cursor.return_value
        cursor.description = [("answer",)]
        driver.execute_query(source("oracle"), network(), checked)
        assert cursor.execute.call_args_list == [call("SET TRANSACTION READ ONLY"), call(checked)]
    for sql in ("SELECT no_arg FROM dual", "SELECT * FROM SYS.DUAL"):
        with pytest.raises(InvalidRequestError):
            driver.validate_sql("oracle", sql)


@pytest.mark.parametrize(
    ("message", "hint"),
    [
        ("User has no SELECT privilege on V$SESSION", "권한이 부족"),
        ("cannot fetch plan for SQL_ID", "직전 커서의 계획을 찾지"),
    ],
)
def test_oracle_plan_diagnostics_are_classified_without_echo(message: str, hint: str) -> None:
    sql = driver.validate_sql("oracle", "SELECT id FROM orders")
    with patch.object(driver, "_connect") as connect:
        cursor = connect.return_value.cursor.return_value
        cursor.description = [("id",)]
        cursor.fetchmany.return_value = [("ORDERS", "ID")]
        cursor.__iter__.side_effect = [iter([(12,)]), iter([(message + " secret",)])]
        result = driver.execute_query(source("oracle"), network(), sql, include_plan=True)
        assert result.rows == [["12"]] and result.plan is None
        assert hint in (result.plan_error or "")
        assert "secret" not in result.model_dump_json()
