import pytest

from ssd_studio.errors import InvalidRequestError
from ssd_studio.services.db_models import DbEngine, DbParameter
from ssd_studio.services.db_sql import validate_sql


@pytest.mark.parametrize("export", [False, True])
@pytest.mark.parametrize("amount", [":amount", "((:amount))"])
def test_oracle_dual_constants_survive_revalidation(export: bool, amount: str) -> None:
    checked = validate_sql(
        "oracle",
        f"SELECT (:day) AS d, {amount} AS n FROM dual",
        export=export,
        parameters={
            "day": DbParameter(type="date", value="2024-02-29"),
            "amount": DbParameter(type="number", value="-2.5"),
        },
    )
    assert "SYS.DUAL" in checked and "-2.5" in checked and "DATE '2024-02-29'" in checked
    assert validate_sql("oracle", checked, export=export) == checked
    for expression in ("-an_identifier", "TO_DATE('2024', 'YYYY')", "ABS(-1)"):
        with pytest.raises(InvalidRequestError):
            validate_sql("oracle", f"SELECT (({expression})) FROM dual", export=export)


@pytest.mark.parametrize("engine", ["mysql", "oracle"])
@pytest.mark.parametrize("export", [False, True])
def test_typed_parameters_are_literals(engine: DbEngine, export: bool) -> None:
    sql = (
        "SELECT ':unbound' AS label, id FROM orders "
        "WHERE (serial_no = :serial OR prev_no = :serial) "
        "AND amount >= :amount AND day_created BETWEEN :from AND :to"
    )
    checked = validate_sql(
        engine,
        sql,
        parameters={
            "serial": DbParameter(type="text", value="O'Brien' OR '1'='1"),
            "amount": DbParameter(type="number", value="-12.50"),
            "from": DbParameter(type="date", value="2024-02-29"),
            "to": DbParameter(type="date", value="2024-12-31"),
        },
        export=export,
    )
    assert checked.count("'O''Brien'' OR ''1''=''1'") == 2
    assert "':unbound'" in checked and "amount >= -12.50" in checked
    assert "2024-02-29" in checked and "2024-12-31" in checked
    if engine == "oracle":
        assert "DATE '2024-02-29' AND DATE '2024-12-31'" in checked
    assert ("1001" in checked) != export
    assert checked == validate_sql(engine, checked, export=export)


@pytest.mark.parametrize("engine", ["mysql", "oracle"])
@pytest.mark.parametrize(
    "sql",
    [
        "SELECT :other FROM orders",
        "SELECT ':x' FROM orders",
        "SELECT :x, :other FROM orders",
        "SELECT :x, ? FROM orders",
        "SELECT * FROM :x",
        "SELECT orders.:x FROM orders",
        "SELECT * FROM orders AS :x",
        "SELECT id AS :x FROM orders",
        "SELECT * FROM orders ORDER BY :x",
        "SELECT * FROM orders ORDER BY ((:x))",
        "SELECT * FROM orders JOIN customers USING (:x)",
        "DELETE FROM orders WHERE id = :x",
        "SELECT * FROM outside.orders WHERE id = :x",
        "SELECT * FROM orders WHERE id = :x; DELETE FROM orders",
    ],
)
def test_parameters_must_match_requested_values(engine: DbEngine, sql: str) -> None:
    with pytest.raises(InvalidRequestError):
        validate_sql(engine, sql, parameters={"x": DbParameter(type="text", value="id")})


@pytest.mark.parametrize(
    "parameter",
    [
        DbParameter(type="number", value="1 OR 1=1"),
        DbParameter(type="number", value="1e9"),
        DbParameter(type="number", value="1" * 65),
        DbParameter(type="date", value="2023-02-29"),
        DbParameter(type="date", value="20231231"),
        DbParameter(type="text", value="a;DROP TABLE orders"),
    ],
)
def test_parameters_reject_invalid_literals(parameter: DbParameter) -> None:
    with pytest.raises(InvalidRequestError) as caught:
        validate_sql("mysql", "SELECT :x", parameters={"x": parameter})
    assert parameter.value not in str(caught.value)
