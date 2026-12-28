"""Compile a single exact, scoped catalog entry to an editable SELECT template."""

import json
import re
from datetime import date
from decimal import Decimal, DecimalException
from typing import Annotated, Any, Self

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from ssd_studio.errors import InvalidRequestError
from ssd_studio.services.data_plan import (
    Aggregate,
    Limit,
    Name,
    Operand,
    Operator,
    Order,
    column_error,
    validate_operand,
    validate_query,
)
from ssd_studio.services.db_models import DbColumn, DbParameter, DbSchema


def _json_float(token: str) -> float:
    value = float(token)
    if Decimal(token) != Decimal(str(value)):
        raise ValueError("Precision loss")
    return value


class DbJsonInput(BaseModel):
    @classmethod
    def model_validate_json(cls, json_data: str | bytes | bytearray, **kwargs: Any) -> Self:
        # Pydantic's JSON decoder rounds before field validators run, even for Decimal.
        try:
            parsed = json.loads(json_data, parse_float=_json_float)
        except (DecimalException, ValueError, RecursionError) as exc:
            message = "Check JSON syntax and numeric precision (max 15 significant digits)"
            raise ValidationError.from_exception_data(
                cls.__name__,
                [
                    {
                        "type": "value_error",
                        "loc": (),
                        "input": None,
                        "ctx": {"error": ValueError(message)},
                    }
                ],
            ) from exc
        return cls.model_validate(parsed, **kwargs)


class DbCondition(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)

    column: Name
    op: Operator
    value: Operand

    @model_validator(mode="after")
    def validate_value(self) -> Self:
        validate_operand(self.op, self.value, dates=True)
        if self.value == "":
            raise ValueError("Use nonempty text")
        if self.op == "contains" and re.search("[%_]", str(self.value)):
            raise ValueError("contains cannot include LIKE wildcards % or _")
        return self


class DbQueryFields(DbJsonInput):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)

    columns: list[Name] = Field(default_factory=list, min_length=1, max_length=64)
    conditions: list[DbCondition] = Field(default_factory=list, min_length=1, max_length=12)
    any_of: list[Annotated[list[DbCondition], Field(min_length=1, max_length=12)]] = Field(
        default_factory=list, min_length=1, max_length=12
    )
    aggregate: Aggregate | None = None
    measure: Name | None = None
    group_by: Name | None = None
    order_by: Name | None = None
    order: Order | None = None
    limit: Limit | None = None

    @model_validator(mode="after")
    def validate_plan(self) -> Self:
        validate_query(
            columns=self.columns,
            conditions=self.conditions,
            any_of=self.any_of,
            aggregate=self.aggregate,
            measure=self.measure,
            group_by=self.group_by,
            order_by=self.order_by,
            order=self.order,
            limit=self.limit,
        )
        return self


class DbQuery(DbQueryFields):
    model_config = ConfigDict(frozen=True)
    table: str = Field(min_length=1, max_length=257, pattern=r"\S")


_AGGREGATES = {"count": "COUNT", "sum": "SUM", "avg": "AVG", "min": "MIN", "max": "MAX"}
_OPERATORS = {
    "eq": "=",
    "ne": "<>",
    "gt": ">",
    "gte": ">=",
    "lt": "<",
    "lte": "<=",
    "contains": "LIKE",
}
_NUMERIC = {
    "TINYINT",
    "SMALLINT",
    "MEDIUMINT",
    "INT",
    "INTEGER",
    "BIGINT",
    "DECIMAL",
    "NUMERIC",
    "FLOAT",
    "DOUBLE",
    "REAL",
    "NUMBER",
    "BINARY_FLOAT",
    "BINARY_DOUBLE",
}
_TEXT = {
    "CHAR",
    "NCHAR",
    "VARCHAR",
    "VARCHAR2",
    "NVARCHAR2",
    "TINYTEXT",
    "TEXT",
    "MEDIUMTEXT",
    "LONGTEXT",
    "ENUM",
    "SET",
}
_DATE = re.compile(r"DATE|DATETIME|TIMESTAMP(?:\([0-9]\))?(?: WITH (?:LOCAL )?TIME ZONE)?")


def _parameter(column: DbColumn, condition: DbCondition) -> DbParameter:
    kind, value = column.type.upper(), condition.value
    if kind in _NUMERIC and isinstance(value, (int, float)):
        decimal = Decimal(str(value))
        # JSON integers remain exact. A large fractional input can already have
        # rounded to an integer-valued float by the time the provider hands it on.
        if isinstance(value, float) and (
            decimal.adjusted() >= 15
            or (not value.is_integer() and len(decimal.as_tuple().digits) > 15)
        ):
            raise InvalidRequestError(
                "고정밀 소수는 SQL 편집기의 숫자 파라미터로 입력하세요.",
                code="invalid_operand",
            )
        number = format(decimal, "f")
        if len(number) <= 64:
            return DbParameter(type="number", value=number)
    if kind in _TEXT and isinstance(value, str) and condition.op in ("eq", "ne", "contains"):
        return DbParameter(type="text", value=f"%{value}%" if condition.op == "contains" else value)
    if _DATE.fullmatch(kind) and condition.op != "contains" and isinstance(value, str):
        try:
            if date.fromisoformat(value).isoformat() == value:
                return DbParameter(type="date", value=value)
        except ValueError:
            pass
    raise InvalidRequestError(
        "열 형식에 맞는 숫자, 문자열(eq/ne/contains), 날짜(YYYY-MM-DD)를 사용하세요.",
        code="invalid_operand",
    )


def query_template(
    plan: DbQuery, schema: DbSchema, *, qualified: bool
) -> tuple[str, dict[str, DbParameter]]:
    """schema must be the result of the exact table lookup, never a name search."""
    mysql = schema.engine == "mysql"
    parts = plan.table.split(".")
    if not schema.columns or len(parts) != (2 if qualified and not mysql else 1):
        raise InvalidRequestError(
            "조회 범위의 정확한 테이블 이름을 확인하세요.", code="unknown_table"
        )

    def quote(name: str) -> str:
        if not re.fullmatch(r"[\w$ ]+", name) or not name.strip():
            raise InvalidRequestError("지원하지 않는 식별자입니다.", code="invalid_identifier")
        return f"`{name}`" if mysql else f'"{name}"'

    table = ".".join(map(quote, parts))
    names = [c.name for c in schema.columns]

    def field(name: str) -> DbColumn:
        if names.count(name) != 1:
            raise column_error(name, names)
        return schema.columns[names.index(name)]

    def ref(name: str) -> str:
        return quote(field(name).name)

    parameters: dict[str, DbParameter] = {}

    def predicate(condition: DbCondition) -> str:
        column = field(condition.column)
        key = f"p{len(parameters) + 1}"
        parameters[key] = _parameter(column, condition)
        return f"{quote(column.name)} {_OPERATORS[condition.op]} :{key}"

    group = ref(plan.group_by) if plan.group_by else None
    sort = ref(plan.order_by) if plan.order_by else None
    if plan.aggregate:
        if plan.measure and field(plan.measure).type.upper() not in _NUMERIC:
            raise InvalidRequestError("집계에는 숫자 열을 지정하세요.", code="invalid_measure")
        operand = ref(plan.measure) if plan.measure else "*"
        aggregate = f"{_AGGREGATES[plan.aggregate]}({operand})"
        projection = f"{group}, {aggregate}" if group else aggregate
        if plan.order and not sort:
            sort = aggregate
    else:
        projection = ", ".join(map(ref, plan.columns)) or "*"
    sql = f"SELECT {projection} FROM {table}"
    clauses = list(map(predicate, plan.conditions))
    if plan.any_of:
        alternatives = [" AND ".join(map(predicate, group_)) for group_ in plan.any_of]
        clauses.append("(" + " OR ".join(alternatives) + ")")
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    if group:
        sql += f" GROUP BY {group}"
    if sort:
        sql += f" ORDER BY {sort} " + ("DESC" if plan.order == "desc" else "ASC")
    if plan.limit is not None:
        sql += f" LIMIT {plan.limit}" if mysql else f" FETCH FIRST {plan.limit} ROWS ONLY"
    return sql, parameters
