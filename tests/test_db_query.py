"""Exercise structured plans through the real draft validator with synthetic catalogs."""

import sqlite3
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock, patch

import pytest
from pydantic import ValidationError

from ssd_studio.errors import ConflictError, InvalidRequestError, NotFoundError
from ssd_studio.services import db_driver
from ssd_studio.services.data_plan import ColumnError
from ssd_studio.services.db import DbService
from ssd_studio.services.db_models import (
    DbColumn,
    DbEngine,
    DbResult,
    DbSchema,
    OracleSelection,
)
from ssd_studio.services.db_query import DbQuery, query_template
from ssd_studio.services.db_sql import check_oracle_references, validate_sql
from ssd_studio.services.state import StateStore

from .test_db_driver import source


def schema(engine: DbEngine) -> DbSchema:
    return DbSchema(
        engine=engine,
        columns=[
            DbColumn(name="Model", type="VARCHAR2" if engine == "oracle" else "varchar"),
            DbColumn(name="Result", type="CHAR"),
            DbColumn(name="Sales", type="NUMBER" if engine == "oracle" else "decimal"),
            DbColumn(name="Created", type="TIMESTAMP(6)" if engine == "oracle" else "datetime"),
            DbColumn(name="FirmwareVersion", type="VARCHAR"),
            DbColumn(name="Firmware_ID", type="INT"),
        ],
    )


@pytest.mark.parametrize("engine", ["mysql", "oracle"])
async def test_query_is_editable_one_use_draft_requiring_approval(
    tmp_path: Path, engine: DbEngine
) -> None:
    network = Mock()
    db = DbService(network, StateStore(tmp_path / "studio.json"))
    spec = source(engine)
    table = "ORDERS"
    if engine == "oracle":
        table = "MFG.ORDERS"
        scope = (OracleSelection(owner="MFG", tables=("ORDERS",)),)
        spec = spec.model_copy(update={"oracle_scope": scope})
    value = "O'Brien' OR '1'='1"
    plan = DbQuery.model_validate(
        {
            "table": table,
            "aggregate": "count",
            "group_by": "Model",
            "order": "desc",
            "limit": 10,
            "conditions": [{"column": "Result", "op": "eq", "value": value}],
        }
    )
    with (
        patch.object(db, "_source", return_value=spec),
        patch.object(db_driver, "inspect_schema", return_value=schema(engine)) as inspect,
        patch.object(db_driver, "execute_query", return_value=DbResult(columns=[], rows=[])) as run,
    ):
        draft = await db.query("pinned", plan, export_format="csv")
        inspect.assert_called_once_with(spec, network.return_value, table=table, search=None)
        assert db.get_draft(draft.id) == draft and draft.export_format == "csv"
        assert draft.input_sql and value not in draft.input_sql and ":p1" in draft.input_sql
        assert draft.parameters and draft.parameters["p1"].value == value
        assert "'O''Brien'' OR ''1''=''1'" in draft.sql
        if engine == "oracle":
            assert 'FROM "MFG"."ORDERS"' in draft.sql
            assert draft.sql.endswith(
                'GROUP BY "Model" ORDER BY COUNT(*) DESC FETCH FIRST 10 ROWS ONLY'
            )
            check_oracle_references(
                draft.sql, lambda _: {table: {"Model", "Result"}}, spec.oracle_scope
            )
        else:
            assert "FROM `ORDERS`" in draft.sql
            assert draft.sql.endswith("GROUP BY `Model` ORDER BY COUNT(*) DESC LIMIT 10")
        export = await db.draft("pinned", draft.input_sql, parameters=draft.parameters, export=True)
        assert export.sql == draft.sql and "parameters" not in export.model_dump()
        with pytest.raises(InvalidRequestError):
            await db.execute("pinned", draft.id, confirmed=False)
        with pytest.raises(ConflictError):
            await db.execute("other", draft.id, confirmed=True)
        run.assert_not_called()
        await db.execute("pinned", draft.id, confirmed=True)
        assert run.call_args.kwargs["sql"] == draft.sql
        with pytest.raises(NotFoundError):
            await db.execute("pinned", draft.id, confirmed=True)
        run.assert_called_once()


@pytest.mark.parametrize("engine", ["mysql", "oracle"])
def test_numeric_json_rejects_unsafe_floats_but_preserves_integers(engine: DbEngine) -> None:
    def compile_number(literal: str) -> str:
        plan = DbQuery.model_validate_json(
            '{"table":"T","conditions":[{"column":"Sales","op":"eq","value":' + literal + "}]}"
        )
        sql, params = query_template(plan, schema(engine), qualified=False)
        return validate_sql(engine, sql, parameters=params)

    for lossy in ("123456789123456789.1", "1.0000000000000001", "0.099999999999999999", "1e-500"):
        with pytest.raises(ValidationError, match="precision"):
            compile_number(lossy)
    for invalid in ("1.123456789123456", "1e15"):
        with pytest.raises(InvalidRequestError) as error:
            compile_number(invalid)
        assert error.value.code == "invalid_operand"
    for valid in ("123456789123456789", "0.123456789123456"):
        assert valid in compile_number(valid)
    assert "100000000000000" in compile_number("1e14")
    assert "123456789012345" in compile_number("123456789012345e0")


@pytest.mark.parametrize("engine", ["mysql", "oracle"])
def test_projection_dates_and_numeric_conditions(engine: DbEngine) -> None:
    plan = DbQuery.model_validate(
        {
            "table": "Order Items",
            "columns": ["Model", "Sales"],
            "order_by": "Created",
            "conditions": [
                {"column": "Model", "op": "contains", "value": "A"},
                {"column": "Created", "op": "gte", "value": "2024-02-29"},
                {"column": "Sales", "op": "lt", "value": -0.000001},
            ],
        }
    )
    sql, params = query_template(plan, schema(engine), qualified=False)
    assert [p.type for p in params.values()] == ["text", "date", "number"]
    assert [p.value for p in params.values()] == ["%A%", "2024-02-29", "-0.000001"]
    checked = validate_sql(engine, sql, parameters=params)
    assert "LIKE '%A%'" in checked and "< -0.000001" in checked
    assert "2024-02-29" in checked and "1001" in checked and "1001" not in sql
    assert validate_sql(engine, checked) == checked


@pytest.mark.parametrize(
    ("aggregate", "expected"), [("sum", 30), ("avg", 15), ("min", 10), ("max", 20)]
)
def test_aggregate_with_and_of_or_groups(aggregate: str, expected: int) -> None:
    plan = DbQuery.model_validate(
        {
            "table": "ORDERS",
            "group_by": "Model",
            "aggregate": aggregate,
            "measure": "Sales",
            "order_by": "Model",
            "limit": 1,
            "conditions": [{"column": "Result", "op": "eq", "value": "FAIL"}],
            "any_of": [
                [
                    {"column": "Sales", "op": "gt", "value": 15},
                    {"column": "Sales", "op": "lte", "value": 20},
                ],
                [{"column": "Sales", "op": "eq", "value": 10}],
            ],
        }
    )
    sql, params = query_template(plan, schema("mysql"), qualified=False)
    checked = validate_sql("mysql", sql, parameters=params)
    with closing(sqlite3.connect(":memory:")) as connection:
        connection.executescript("""
            CREATE TABLE ORDERS (Model,Result,Sales);
            INSERT INTO ORDERS VALUES ('A','PASS',10),('B','FAIL',20),('A','FAIL',20),
              ('A','FAIL',10),('A','FAIL',30);
        """)
        assert connection.execute(checked).fetchall() == [("A", expected)]


@pytest.mark.parametrize(
    "fields",
    [
        {"columns": []},
        {"columns": ["Model", "Model"]},
        {"limit": True},
        {"limit": 1001},
        {"order": "desc"},
        {"group_by": "Model"},
        {"measure": "Sales", "aggregate": "count"},
        {"aggregate": "sum"},
        {"aggregate": "count", "columns": ["Sales"]},
        {"aggregate": "count", "group_by": "Model", "order_by": "Sales"},
        {"any_of": [[]]},
        {"conditions": [{"column": "Model", "op": "like", "value": "X"}]},
        {"conditions": [{"column": "Model", "op": "contains", "value": "%_"}]},
        {"conditions": [{"column": "Sales", "op": "eq", "value": True}]},
        {"conditions": [{"column": "Sales", "op": "eq", "value": float("nan")}]},
        {
            "conditions": [{"column": "Result", "op": "eq", "value": "X"}] * 12,
            "any_of": [[{"column": "Result", "op": "ne", "value": "Y"}]],
        },
    ],
)
def test_invalid_plans_are_rejected(fields: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        DbQuery.model_validate({"table": "ORDERS", **fields})


@pytest.mark.parametrize(
    "fields",
    [
        {"table": 'T" JOIN OTHER ON 1=1'},
        {"table": "a.b"},
        {"columns": ["Sales, Secret"]},
        {"columns": ["Model", "*"]},
        {"order_by": "Missing"},
        {"aggregate": "sum", "measure": "Model"},
        {"aggregate": "count", "group_by": "Unknown"},
        {"conditions": [{"column": "Sales", "op": "eq", "value": "42"}]},
        {"conditions": [{"column": "Model", "op": "lt", "value": "2024-01-01"}]},
        {"conditions": [{"column": "Created", "op": "eq", "value": "2025-02-29"}]},
        {"conditions": [{"column": "Created", "op": "gte", "value": "20260101"}]},
        {"conditions": [{"column": "Created", "op": "eq", "value": 2026}]},
        {"any_of": [[{"column": "Unselected", "op": "eq", "value": "X"}]]},
    ],
)
def test_invalid_names_types_and_unselected_columns(fields: dict[str, object]) -> None:
    plan = DbQuery.model_validate({"table": "ORDERS", **fields})
    with pytest.raises(InvalidRequestError):
        query_template(plan, schema("mysql"), qualified=False)


async def test_rejects_out_of_scope_unknown_and_malformed_metadata(tmp_path: Path) -> None:
    db = DbService(Mock(), StateStore(tmp_path / "studio.json"))
    catalog = schema("oracle")
    spec = source("oracle").model_copy(
        update={"oracle_scope": (OracleSelection(owner="A", tables=("ORDERS",)),)}
    )
    with (
        patch.object(db, "_source", return_value=spec),
        patch.object(db_driver, "inspect_schema", return_value=catalog) as inspect,
        patch.object(db_driver, "execute_query") as run,
    ):
        # Out-of-scope requests must not access metadata or receive candidates.
        with pytest.raises(InvalidRequestError):
            await db.query("id", DbQuery(table="A.OTHER", columns=["firmware"]))
        inspect.assert_not_called()
        with pytest.raises(ColumnError) as unknown:
            await db.query("id", DbQuery(table="A.ORDERS", columns=["firmware"]))
        assert unknown.value.candidates == ["Firmware_ID", "FirmwareVersion"]
        catalog.columns.append(DbColumn(name='a"b', type="VARCHAR2"))
        with pytest.raises(InvalidRequestError):
            await db.query("id", DbQuery(table="A.ORDERS", columns=['a"b']))
        inspect.return_value = DbSchema(engine="oracle")
        with pytest.raises(InvalidRequestError) as empty:
            await db.query("id", DbQuery(table="A.ORDERS", aggregate="count"))
        assert empty.value.code == "unknown_table"
        run.assert_not_called()
