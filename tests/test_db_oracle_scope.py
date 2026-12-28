"""Scoped Oracle catalog and approved-query isolation without a live server."""

import re
import sqlite3
from contextlib import closing
from unittest.mock import patch

import pytest
from pydantic import ValidationError

from ssd_studio.errors import InvalidRequestError
from ssd_studio.services import db_driver as driver
from ssd_studio.services.db_models import DbSourceInput, OracleSelection
from ssd_studio.services.db_sql import check_oracle_references

from .test_db_driver import network, source

SCOPE = (
    OracleSelection(owner="SALES", tables=("ORDERS",)),
    OracleSelection(owner="LOG", tables=None),
)


class CatalogCursor(sqlite3.Cursor):
    """Run catalog joins against local fixtures, translating only the row limit."""

    def execute(self, sql, parameters=()):
        sql = re.sub(r" FETCH FIRST (\d+) ROWS ONLY$", r" LIMIT \1", sql)
        sql = sql.replace(
            " OFFSET :skip_rows ROWS FETCH NEXT 101 ROWS ONLY", " LIMIT 101 OFFSET :skip_rows"
        )
        return super().execute(sql, parameters)


def test_filters_before_limit_and_never_merges_owners() -> None:
    spec = source("oracle").model_copy(update={"oracle_scope": SCOPE})
    with closing(sqlite3.connect(":memory:")) as db, patch.object(driver, "_cursor") as mock:
        db.create_function("NLSSORT", 2, lambda value, _: value)
        db.executescript("""
        ATTACH DATABASE ':memory:' AS SYS;
        CREATE TABLE SYS.ALL_TABLES (OWNER, TABLE_NAME);
        INSERT INTO SYS.ALL_TABLES VALUES
          ('SALES','ORDERS'),('SALES','OTHER'),('LOG','ORDERS'),('LOG','X'),
          ('LOG','A.B'),('UNRELATED','ORDERS'),('sales','ORDERS');
        CREATE TABLE SYS.ALL_TAB_COLUMNS
          (OWNER,TABLE_NAME,COLUMN_NAME,DATA_TYPE,NULLABLE,COLUMN_ID);
        INSERT INTO SYS.ALL_TAB_COLUMNS VALUES
          ('SALES','ORDERS','ID','NUMBER','N',1),('LOG','ORDERS','KEY_ID','NUMBER','Y',1),
          ('SALES','OTHER','ID','NUMBER','N',1),('UNRELATED','ORDERS','SECRET','NUMBER','N',1);
        CREATE TABLE SYS.ALL_COL_COMMENTS (OWNER,TABLE_NAME,COLUMN_NAME,COMMENTS);
        INSERT INTO SYS.ALL_COL_COMMENTS VALUES
          ('SALES','ORDERS','ID','number'),('OTHER','ORDERS','ID','private');
        CREATE TABLE SYS.ALL_TAB_COMMENTS (OWNER,TABLE_NAME,TABLE_TYPE,COMMENTS);
        INSERT INTO SYS.ALL_TAB_COMMENTS VALUES
          ('SALES','ORDERS','TABLE','orders'),('OTHER','ORDERS','TABLE','private');
        CREATE TABLE SYS.ALL_CONSTRAINTS
          (OWNER,TABLE_NAME,CONSTRAINT_NAME,CONSTRAINT_TYPE,R_OWNER,R_CONSTRAINT_NAME,
           INDEX_OWNER,INDEX_NAME);
        INSERT INTO SYS.ALL_CONSTRAINTS VALUES
          ('SALES','ORDERS','FK','R','LOG','PK',NULL,NULL),
          ('SALES','ORDERS','FK2','R','UNRELATED','PK',NULL,NULL),
          ('LOG','ORDERS','PK','P',NULL,NULL,'LOG','IDX');
        CREATE TABLE SYS.ALL_CONS_COLUMNS (OWNER,TABLE_NAME,CONSTRAINT_NAME,COLUMN_NAME,POSITION);
        INSERT INTO SYS.ALL_CONS_COLUMNS VALUES
          ('SALES','ORDERS','FK','ID',1),('SALES','ORDERS','FK2','ID',1),
          ('LOG','ORDERS','PK','KEY_ID',1),('UNRELATED','ORDERS','PK','SECRET',1);
        CREATE TABLE SYS.ALL_INDEXES
          (OWNER,TABLE_OWNER,TABLE_NAME,INDEX_NAME,INDEX_TYPE,JOIN_INDEX,UNIQUENESS);
        INSERT INTO SYS.ALL_INDEXES VALUES ('LOG','LOG','ORDERS','IDX','NORMAL','NO','UNIQUE');
        CREATE TABLE SYS.ALL_IND_COLUMNS
          (INDEX_OWNER,TABLE_OWNER,TABLE_NAME,INDEX_NAME,COLUMN_NAME,COLUMN_POSITION,DESCEND);
        INSERT INTO SYS.ALL_IND_COLUMNS VALUES ('LOG','LOG','ORDERS','IDX','KEY_ID',1,'ASC');
        """)
        cursor = db.cursor(CatalogCursor)
        mock.return_value.__enter__.return_value = cursor
        net = network()
        assert driver.inspect_schema(spec, net).tables == ["LOG.ORDERS", "LOG.X", "SALES.ORDERS"]
        assert driver.inspect_schema(spec, net, search="sales").tables == ["SALES.ORDERS"]
        details = driver.inspect_schema(spec, net, "SALES.ORDERS")
        assert details.table_comment == "orders" and len(details.columns) == 1
        assert details.columns[0].comment == "number"
        assert not driver.inspect_schema(spec, net, "SALES.OTHER").columns
        assert [c.table for c in driver.inspect_columns(spec, net, "ID").columns] == [
            "LOG.ORDERS",
            "SALES.ORDERS",
        ]
        assert driver.preview_sql(spec, net, "SALES.ORDERS") == (
            'SELECT * FROM "SALES"."ORDERS" FETCH FIRST 50 ROWS ONLY'
        )
        with pytest.raises(InvalidRequestError):
            driver.preview_sql(spec, net, "SALES.OTHER")
        relations = driver.inspect_relations(spec, net, "LOG.ORDERS").relations
        assert len(relations) == 1 and relations[0].table == "SALES.ORDERS"
        indexes = driver.inspect_indexes(spec, net, "LOG.ORDERS")
        assert indexes.primary_key and indexes.primary_key.columns == ["KEY_ID"]
        assert indexes.indexes[0].columns[0].column == "KEY_ID"
        assert driver._oracle_columns(cursor, ["SALES.ORDERS", "LOG.ORDERS"], SCOPE) == {
            "SALES.ORDERS": {"ID"},
            "LOG.ORDERS": {"KEY_ID"},
        }
        empty = spec.model_copy(update={"oracle_scope": ()})
        assert not driver.inspect_schema(empty, net).tables


@pytest.mark.parametrize("export", [False, True])
def test_multi_owner_approval_and_reference_checks(export: bool) -> None:
    stmt = (
        "WITH x AS (SELECT id FROM sales.orders) "
        'SELECT x.id FROM x JOIN "LOG"."ORDERS" y ON x.id=y.key_id'
    )
    checked = driver.validate_sql("oracle", stmt, oracle_scope=SCOPE, export=export)
    tables = {"SALES.ORDERS": {"ID"}, "LOG.ORDERS": {"KEY_ID"}}
    check_oracle_references(checked, lambda names: {n: tables[n] for n in names}, SCOPE)
    with pytest.raises(InvalidRequestError):
        check_oracle_references(checked, lambda _: {"SALES.ORDERS": {"ID"}}, SCOPE)
    for sql in (
        "SELECT * FROM orders",
        "SELECT * FROM sales.other",
        'SELECT * FROM "sales".orders',
        "SELECT * FROM sales.orders a JOIN private.orders b ON a.id=b.id",
        "SELECT * FROM log.orders WHERE id IN (SELECT id FROM sales.other)",
        "WITH x AS (SELECT * FROM private.orders) SELECT * FROM x",
        "SELECT * FROM remote.sales.orders",
        "SELECT * FROM sales.orders@remote",
    ):
        with pytest.raises(InvalidRequestError):
            driver.validate_sql("oracle", sql, oracle_scope=SCOPE, export=export)
    with pytest.raises(InvalidRequestError):
        driver.validate_sql("oracle", "SELECT * FROM sales.orders", oracle_scope=())
    with pytest.raises(InvalidRequestError):
        driver.validate_sql("oracle", "SELECT * FROM sales.orders")


def test_scope_is_oracle_only_and_owner_names_are_unambiguous() -> None:
    for engine, scope in [
        ("mysql", SCOPE),
        ("oracle", SCOPE * 2),
        ("oracle", [{"owner": "A.B", "tables": None}]),
        ("oracle", [{"owner": "SALES", "tables": ["A.B"]}]),
    ]:
        with pytest.raises(ValidationError):
            DbSourceInput.model_validate(
                source().model_dump() | {"engine": engine, "oracle_scope": scope}
            )


def test_ranked_column_names_across_large_selected_catalog() -> None:
    spec = source("oracle").model_copy(update={"oracle_scope": SCOPE})
    with closing(sqlite3.connect(":memory:")) as db, patch.object(driver, "_cursor") as mock:
        db.create_function("NLSSORT", 2, lambda value, _: value)
        db.executescript("""
        ATTACH DATABASE ':memory:' AS SYS;
        CREATE TABLE SYS.ALL_TABLES (OWNER, TABLE_NAME);
        CREATE TABLE SYS.ALL_TAB_COLUMNS (OWNER, TABLE_NAME, COLUMN_NAME, COLUMN_ID);
        """)
        rows = [("LOG", f"A{i:04}", "SNAPSHOT") for i in range(2000)] + [
            ("LOG", "ZZ", "DEVICE_SN"),
            ("LOG", "ZZ", "SERIAL_NO"),
            ("SALES", "ORDERS", "SN"),
            ("SALES", "OTHER", "SN"),
            ("OTHER", "ZZ", "SN"),
        ]
        db.executemany("INSERT INTO SYS.ALL_TABLES VALUES (?,?)", sorted({r[:2] for r in rows}))
        db.executemany(
            "INSERT INTO SYS.ALL_TAB_COLUMNS VALUES (?,?,?,?)",
            [(*r, i + 1) for i, r in enumerate(rows)],
        )
        mock.return_value.__enter__.return_value = db.cursor(CatalogCursor)
        terms = ["sN", "serial", "sn"]
        first = driver.inspect_column_names(spec, network(), terms, 0)
        assert len(first) == 101
        assert first[:4] == [
            ("SALES.ORDERS", "SN"),
            ("LOG.ZZ", "DEVICE_SN"),
            ("LOG.ZZ", "SERIAL_NO"),
            ("LOG.A0000", "SNAPSHOT"),
        ]
        assert driver.inspect_column_names(spec, network(), terms, 100)[0] == first[-1]
        for phrase in ["serial no", "Serial-No", "SerialNo"]:
            assert driver.inspect_column_names(spec, network(), [phrase], 0) == [
                ("LOG.ZZ", "SERIAL_NO")
            ]
        assert not driver.inspect_column_names(spec, network(), ["%_"], 0)
        assert not driver.inspect_column_names(
            spec.model_copy(update={"oracle_scope": ()}), network(), terms, 0
        )


@pytest.mark.parametrize("engine", ["mysql", "oracle"])
def test_name_query_binds_input_and_excludes_descriptions(engine) -> None:
    with patch.object(driver, "_cursor") as mock:
        cursor = mock.return_value.__enter__.return_value
        driver.inspect_column_names(source(engine), network(), ["x'_%", "serial"], 20)
        sql, params = cursor.execute.call_args.args
        assert "x'_%" not in sql and "COMMENT" not in sql and "DATA_TYPE" not in sql
        assert params == {"term0": "x'_%", "term1": "serial", "skip_rows": 20}
        assert ("DATABASE()" if engine == "mysql" else "SYS.USER_TABLES") in sql
        cursor.fetchmany.assert_called_once_with(101)
