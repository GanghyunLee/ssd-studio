"""Validate Excel plans and compute results from rows without accessing a workbook."""

from __future__ import annotations

import heapq
import math
import operator
from collections import Counter
from collections.abc import Iterable
from threading import Event
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ssd_studio.errors import InvalidRequestError, UnavailableError
from ssd_studio.services.data_plan import (
    Aggregate,
    Limit,
    Name,
    Operand,
    Operator,
    Order,
    Terms,
    validate_operand,
    validate_query,
)
from ssd_studio.services.excel_columns import (
    MAX_RESULT_COLUMNS,
    Address,
    Column,
    ColumnAddress,
    ColumnRef,
    ProjectionRange,
    project_indices,
    resolve,
)
from ssd_studio.services.excel_rows import Cell

type Chart = Literal["bar", "line"]
type HeaderRow = Annotated[int, Field(strict=True, ge=0, le=1_048_576)]
MAX_SORT_CELLS = 2_000_000
MAX_SORT_TEXT = 16_000_000


_COMPARE = {
    "eq": operator.eq,
    "ne": operator.ne,
    "gt": operator.gt,
    "gte": operator.ge,
    "lt": operator.lt,
    "lte": operator.le,
}


class Condition(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    column: Name | None = None
    address: Address | None = None
    op: Operator
    value: Operand

    @model_validator(mode="after")
    def validate_operand(self) -> Self:
        if (self.column is None) == (self.address is None):
            raise ValueError("Specify exactly one column name or address")
        validate_operand(self.op, self.value)
        return self

    @property
    def ref(self) -> ColumnRef:
        if self.address is not None:
            return ColumnAddress(address=self.address)
        assert self.column is not None
        return self.column

    def matches(self, value: Cell) -> bool:
        if self.value == "":
            return (value in (None, "")) == (self.op == "eq")
        if isinstance(self.value, str):
            text = value.casefold() if isinstance(value, str) else ""
            needle = self.value.casefold()
            if self.op == "contains":
                return needle in text
            return (text == needle) == (self.op == "eq")
        if not isinstance(value, (float, int)) or isinstance(value, bool):
            return self.op == "ne"
        return _COMPARE[self.op](value, self.value)

    def criterion(self) -> str:
        value = str(self.value).replace("~", "~~").replace("*", "~*").replace("?", "~?")
        if self.op == "contains":
            return f"=*{value}*"
        return {"eq": "=", "ne": "<>", "gt": ">", "gte": ">=", "lt": "<", "lte": "<="}[
            self.op
        ] + value


class ExcelPlan(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    action: Literal["sheets", "columns", "query", "filter", "clear_filter", "chart"]
    sheet: Name | None = None
    sheets: list[Name] | None = Field(default=None, min_length=2)
    target_sheet: Name | None = None
    offset: int = Field(default=0, ge=0)
    terms: Terms | None = None
    header_row: HeaderRow | None = None
    range: ProjectionRange | None = None
    columns: list[ColumnRef] = Field(default_factory=list, min_length=1, max_length=64)
    conditions: list[Condition] = Field(default_factory=list, max_length=12)
    any_of: list[Annotated[list[Condition], Field(min_length=1, max_length=12)]] = Field(
        default_factory=list, max_length=12
    )
    document_title: Name | None = None
    group_by: ColumnRef | None = None
    measure: ColumnRef | None = None
    aggregate: Aggregate | None = None
    order_by: ColumnRef | None = None
    order: Order | None = None
    limit: Limit | None = None
    chart: Chart | None = None
    insert_chart: bool = False
    show_metadata: bool = False

    @model_validator(mode="after")
    def validate_plan(self) -> Self:
        if self.model_fields_set & {"terms", "offset"} and self.action not in ("sheets", "columns"):
            raise ValueError("Use terms and offset only with sheets or columns")
        if self.model_fields_set & {"order_by", "order", "limit"} and self.action not in (
            "query",
            "chart",
        ):
            raise ValueError("Sorting and limits require query or chart")
        if self.target_sheet and self.action != "chart":
            raise ValueError("Only a chart can have an insertion target")
        if self.sheets:
            if self.insert_chart and not self.target_sheet:
                raise ValueError("Specify one source worksheet for insertion")
            if self.target_sheet and self.target_sheet not in self.sheets:
                raise ValueError("Choose a target among the source worksheets")
            if (
                self.action not in ("columns", "query", "chart")
                or self.sheet
                or self.header_row is not None
            ):
                raise ValueError("Use sheets alone for combined columns, query or chart")
            if len(set(self.sheets)) != len(self.sheets):
                raise ValueError("Duplicate sheet")
            refs = [*self.columns, self.group_by, self.measure, self.order_by]
            if (
                self.range
                or any(isinstance(ref, ColumnAddress) for ref in refs)
                or any(c.address for group in [self.conditions, *self.any_of] for c in group)
            ):
                raise ValueError("Use common exact column names across worksheets")
            if self.chart and (not self.aggregate or self.group_by):
                raise ValueError("Compare one aggregate per sheet")
        elif self.requests_change and self.sheet is None:
            raise ValueError("Specify the worksheet for a change")
        elif self.action == "sheets" and self.sheet is not None:
            raise ValueError("Omit sheet when listing sheets")
        if self.action == "sheets" and self.header_row is not None:
            raise ValueError("Listing sheets does not use a header row")
        if self.header_row == 0 and self.action in ("filter", "clear_filter"):
            raise ValueError("Excel filters require a header row")
        if (self.action == "chart") != (self.chart is not None):
            raise ValueError("Only chart requests require chart type")
        if self.insert_chart and self.action != "chart":
            raise ValueError("insert_chart requires a chart")
        if self.show_metadata and self.action not in ("sheets", "columns"):
            raise ValueError("show_metadata requires sheets or columns")
        if self.document_title is not None and (
            self.action != "query" or not self.document_title.strip()
        ):
            raise ValueError("Supply a nonempty document title only for query")
        if self.range and self.action not in {"query", "chart", "columns"}:
            raise ValueError("Unexpected range")
        if self.action not in {"query", "chart"} and (
            self.columns or self.group_by or self.measure or self.aggregate or self.any_of
        ):
            raise ValueError("Projection and aggregation require query or chart")
        validate_query(
            columns=self.columns,
            conditions=self.conditions,
            any_of=self.any_of,
            group_by=self.group_by,
            aggregate=self.aggregate,
            measure=self.measure,
            order_by=self.order_by,
            order=self.order,
            limit=self.limit,
        )
        if self.action in {"sheets", "columns", "clear_filter"} and self.conditions:
            raise ValueError("Unexpected conditions")
        if self.action == "filter":
            targets = {(c.column, c.address) for c in self.conditions}
            if not targets or len(targets) != len(self.conditions):
                raise ValueError("Filter requires one condition per filtered column")
            if any(len(c.criterion()) > 255 for c in self.conditions):
                raise ValueError("Excel filter criterion too long")
        if self.aggregate:
            if self.range:
                raise ValueError("Omit range for aggregation")
            if self.chart and not self.group_by and not self.sheets:
                raise ValueError("Group chart values by a category")
        elif self.chart and not self.range and len(self.columns) != 2:
            raise ValueError("For raw charts supply columns [category, numeric value]")
        return self

    @property
    def requests_change(self) -> bool:
        return self.action in ("filter", "clear_filter") or self.insert_chart


def describe_conditions(plan: ExcelPlan) -> str:
    operators = {
        "eq": "=",
        "ne": "≠",
        "gt": ">",
        "gte": "≥",
        "lt": "<",
        "lte": "≤",
        "contains": "포함",
    }

    def describe(condition: Condition) -> str:
        label = f"{condition.address}열" if condition.address else f"[{condition.column}]"
        value = f"“{condition.value}”" if isinstance(condition.value, str) else condition.value
        return f"{label} {operators[condition.op]} {value}"

    clauses = [describe(c) for c in plan.conditions]
    if plan.any_of:
        groups = [" 그리고 ".join(map(describe, group)) for group in plan.any_of]
        clauses.append("(" + " 또는 ".join(groups) + ")")
    parts = [" 그리고 ".join(clauses)] if clauses else []
    if plan.order_by or plan.order:
        key = plan.order_by
        field = f"{key.address}열" if isinstance(key, ColumnAddress) else key or "집계값"
        direction = "내림차순" if plan.order == "desc" else "오름차순"
        parts.append(f"{field} {direction}")
    if plan.limit:
        parts.append(f"최대 {plan.limit}행")
    return " · ".join(parts)


def filtered_rows(
    plan: ExcelPlan,
    fields: list[Column],
    sources: Iterable[list[Cell]],
) -> tuple[list[tuple[int, Condition]], Iterable[list[Cell]]]:
    checks = [(resolve(fields, c.ref), c) for c in plan.conditions]
    alternatives = [[(resolve(fields, c.ref), c) for c in group] for group in plan.any_of]
    if plan.action == "filter" and len({i for i, _ in checks}) != len(checks):
        raise InvalidRequestError("필터는 같은 열에 하나의 조건만 지정할 수 있습니다.")
    operands = [
        (i, isinstance(c.value, str))
        for group in [checks, *alternatives]
        for i, c in group
        if c.value != ""
    ]

    def data() -> Iterable[list[Cell]]:
        for row in sources:
            # Check every branch before short circuiting. A numeric-looking string stays text.
            for index, text in operands:
                cell = row[index]
                if cell not in (None, "") and (
                    isinstance(cell, bool) or isinstance(cell, str) != text
                ):
                    raise InvalidRequestError(
                        "조건과 열의 값 형식이 다릅니다. 숫자와 문자를 구분하세요.",
                        code="type_mismatch",
                    )
            if all(c.matches(row[i]) for i, c in checks) and (
                not alternatives
                or any(all(c.matches(row[i]) for i, c in group) for group in alternatives)
            ):
                yield row

    return checks, data()


def number(value: Cell) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise InvalidRequestError("값 열에 숫자가 아닌 셀이 있습니다.")
    return float(value)


def check_output_width(width: int) -> None:
    if width > MAX_RESULT_COLUMNS:
        raise InvalidRequestError(
            f"결과 표는 최대 {MAX_RESULT_COLUMNS}열입니다. 필요한 열을 지정하거나 집계하세요."
        )


def _aggregate_rows(
    data: Iterable[list[Cell]], aggregate: Aggregate, category: int | None, measure: int | None
) -> list[list[Cell]]:
    # Excel distinguishes boolean True from numeric 1, unlike Python dict keys.
    if aggregate == "count":
        if category is None:
            return [[sum(1 for _ in data)]]
        counts = Counter((isinstance(row[category], bool), row[category]) for row in data)
        return [[key, count] for (_, key), count in counts.items()]

    assert measure is not None
    groups: dict[tuple[bool, Cell], list[float]] = {}
    if category is None:
        groups[False, None] = []
    for row in data:
        key = row[category] if category is not None else None
        values = groups.setdefault((isinstance(key, bool), key), [])
        if row[measure] not in (None, ""):
            values.append(number(row[measure]))
    rows: list[list[Cell]] = []
    for (_, key), values in groups.items():
        value: Cell = None
        if values:
            if aggregate == "min":
                value = min(values)
            elif aggregate == "max":
                value = max(values)
            else:
                value = number(sum(values))
                if aggregate == "avg":
                    value /= len(values)
        rows.append([key, value] if category is not None else [value])
    return rows


def project(
    plan: ExcelPlan, columns: list[Column], data: Iterable[list[Cell]]
) -> tuple[list[Column], Iterable[list[Cell]]]:
    if not plan.aggregate:
        indices = project_indices(columns, plan.range, plan.columns)
        check_output_width(len(indices))
        if plan.chart and len(indices) != 2:
            raise InvalidRequestError("차트에는 범주와 숫자 열 두 개를 선택하세요.")
        return [columns[i] for i in indices], ([row[i] for i in indices] for row in data)

    category = resolve(columns, plan.group_by) if plan.group_by else None
    measure = resolve(columns, plan.measure) if plan.measure else None
    rows = _aggregate_rows(data, plan.aggregate, category, measure)
    operand = plan.measure.address if isinstance(plan.measure, ColumnAddress) else plan.measure
    label = f"{plan.aggregate}({operand or '*'})"
    projected = [columns[category]] if category is not None else []
    if len(label) > 255 or (projected and projected[0].name == label):
        label = plan.aggregate
        if projected and projected[0].name == label:
            label += " 결과"
    projected.append(Column(label, None))
    return projected, rows


def ordered_rows(
    plan: ExcelPlan,
    columns: list[Column],
    rows: Iterable[list[Cell]],
    cancelled: Event,
) -> Iterable[list[Cell]]:
    if not (plan.order_by or plan.order or plan.limit):
        return rows

    def checked() -> Iterable[list[Cell]]:
        text = 0
        longest: list[int] = []
        for n, row in enumerate(rows, 1):
            if cancelled.is_set():
                raise UnavailableError("Excel 조회를 취소했습니다.")
            if plan.order_by or plan.order:
                size = sum(len(cell) for cell in row if isinstance(cell, str))
                # Bound any possible top N by the N longest rows seen so far.
                if plan.limit:
                    if len(longest) < plan.limit:
                        heapq.heappush(longest, size)
                    else:
                        size -= heapq.heappushpop(longest, size)
                text += size
                if text > MAX_SORT_TEXT or (not plan.limit and n * len(columns) > MAX_SORT_CELLS):
                    raise InvalidRequestError(
                        "정렬할 데이터가 너무 많습니다. 열이나 limit을 줄이세요."
                    )
            yield row

    if not plan.order_by and not plan.order:
        # Exhaust input even when only the first rows are requested. Later sheets still
        # need to pass their identity, schema and type checks.
        assert plan.limit
        return (row for i, row in enumerate(checked()) if i < plan.limit)
    index = resolve(columns, plan.order_by) if plan.order_by else len(columns) - 1
    descending = plan.order == "desc"
    kind: type | None = None

    def key(row: list[Cell]) -> tuple[bool, str | int | float]:
        nonlocal kind
        value = row[index]
        if value in (None, ""):
            return not descending, 0
        current = float if type(value) in (int, float) else type(value)
        if kind is not None and current != kind:
            raise InvalidRequestError("정렬할 열의 값 형식이 다릅니다.", code="type_mismatch")
        kind = current
        return descending, value

    if plan.limit:
        take = heapq.nlargest if descending else heapq.nsmallest
        return take(plan.limit, checked(), key=key)
    return sorted(checked(), key=key, reverse=descending)
