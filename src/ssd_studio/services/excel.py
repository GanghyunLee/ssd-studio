"""Excel 계획 검증, 조회와 명시적 문서 변경. COM과 결과 캐시는 한 STA에서만 쓴다."""

from __future__ import annotations

import asyncio
import math
import os
from collections import OrderedDict
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from itertools import islice
from threading import Event
from typing import Annotated, Literal, Protocol, Self
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ssd_studio.errors import (
    ConflictError,
    InvalidRequestError,
    NotFoundError,
    StudioError,
    UnavailableError,
)
from ssd_studio.services.excel_columns import (
    MAX_COLUMN,
    MAX_FILTER_COLUMNS,
    MAX_RESULT_COLUMNS,
    Address,
    Column,
    ColumnAddress,
    ColumnRef,
    ProjectionRange,
    column_letter,
    column_number,
    project_indices,
    resolve,
)
from ssd_studio.services.excel_com import ExcelCom, ExcelGrid, ExcelLayout
from ssd_studio.services.excel_rows import MAX_ROWS, MAX_TEXT, Cell, TableRows

type Name = Annotated[str, Field(min_length=1, max_length=255)]
type Chart = Literal["bar", "line"]
type HeaderRow = Annotated[int, Field(strict=True, ge=0, le=1_048_576)]
MAX_POINTS = 100
MAX_RESULTS = 16
MAX_CHANGES = 16


class ExcelPort(Protocol):
    def books(self) -> list[dict[str, str]]: ...
    def sheets(self, book_id: str) -> list[str]: ...
    def sheet_identity(self, book_id: str, sheet: str) -> object: ...
    def selection(self, book_id: str, header_index: int) -> tuple[str, object, ExcelLayout]: ...
    def headers(
        self,
        book_id: str,
        sheet: str,
        *,
        header_row: int | None = None,
        selection: str | None = None,
    ) -> ExcelLayout: ...
    def read(
        self,
        book_id: str,
        sheet: str,
        *,
        header_row: int | None = None,
        selection: str | None = None,
        cancelled: Event | None = None,
    ) -> ExcelGrid: ...
    def filter(
        self,
        book_id: str,
        sheet: str,
        criteria: dict[int, str],
        *,
        expected_sheet: object,
        expected_layout: ExcelLayout,
    ) -> object: ...
    def insert(
        self,
        book_id: str,
        sheet: str,
        kind: str,
        labels: list[str],
        values: list[float],
        *,
        expected_sheet: object,
        expected_layout: ExcelLayout,
    ) -> object: ...
    def undo(self, book_id: str, sheet: str, change: object, *, expected_sheet: object) -> None: ...
    def close(self) -> None: ...


class Condition(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    column: Name | None = None
    address: Address | None = None
    op: Literal["eq", "ne", "gt", "gte", "lt", "lte", "contains"]
    value: Annotated[str, Field(max_length=240)] | float | int

    @model_validator(mode="after")
    def validate_operand(self) -> Self:
        if (self.column is None) == (self.address is None):
            raise ValueError("Specify exactly one column name or address")
        if self.op == "contains" and (not isinstance(self.value, str) or not self.value):
            raise ValueError("contains needs nonempty text")
        if self.op in {"gt", "gte", "lt", "lte"} and isinstance(self.value, str):
            raise ValueError("Ordering requires a number")
        return self

    @property
    def ref(self) -> ColumnRef:
        if self.address is not None:
            return ColumnAddress(address=self.address)
        assert self.column is not None
        return self.column

    def matches(self, value: Cell) -> bool:
        if isinstance(self.value, str):
            text = "" if value is None else str(value).casefold()
            needle = self.value.casefold()
            if self.op == "contains":
                return needle in text
            return (text == needle) == (self.op == "eq")
        if not isinstance(value, (float, int)) or isinstance(value, bool):
            return self.op == "ne"
        return {
            "eq": value == self.value,
            "ne": value != self.value,
            "gt": value > self.value,
            "gte": value >= self.value,
            "lt": value < self.value,
            "lte": value <= self.value,
        }[self.op]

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
    header_row: HeaderRow | None = None
    range: ProjectionRange | None = None
    columns: list[ColumnRef] = Field(default_factory=list, max_length=64)
    conditions: list[Condition] = Field(default_factory=list, max_length=12)
    any_of: list[Annotated[list[Condition], Field(min_length=1, max_length=12)]] = Field(
        default_factory=list, max_length=12
    )
    document_title: Name | None = None
    group_by: ColumnRef | None = None
    measure: ColumnRef | None = None
    aggregate: Literal["count", "sum", "avg", "min", "max"] | None = None
    chart: Chart | None = None
    insert_chart: bool = False
    show_metadata: bool = False

    @model_validator(mode="after")
    def validate_plan(self) -> Self:
        if (self.action == "sheets") != (self.sheet is None):
            raise ValueError("Specify a sheet except when listing sheets")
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
        if len(self.conditions) + sum(map(len, self.any_of)) > 12:
            raise ValueError("Supply at most 12 conditions in total")
        if self.action in {"sheets", "columns", "clear_filter"} and self.conditions:
            raise ValueError("Unexpected conditions")
        if self.action == "filter":
            targets = {(c.column, c.address) for c in self.conditions}
            if not targets or len(targets) != len(self.conditions):
                raise ValueError("Filter requires one condition per filtered column")
            if any(len(c.criterion()) > 255 for c in self.conditions):
                raise ValueError("Excel filter criterion too long")
        if self.aggregate:
            if self.range or self.columns or (self.aggregate != "count") != bool(self.measure):
                raise ValueError("Omit columns. Supply measure except for row count")
            if self.chart and not self.group_by:
                raise ValueError("Group chart values by a category")
        elif (
            self.group_by
            or self.measure
            or (self.chart and not self.range and len(self.columns) != 2)
        ):
            raise ValueError("For raw charts supply columns [category, numeric value]")
        if len(set(self.columns)) != len(self.columns):
            raise ValueError("Duplicate projection")
        return self

    @property
    def requests_change(self) -> bool:
        return self.action in ("filter", "clear_filter") or self.insert_chart


@dataclass(frozen=True)
class ExcelRun:
    session_id: str
    run_id: str


class ExcelResult(BaseModel):
    id: str = Field(default_factory=lambda: uuid4().hex)
    book_id: str
    sheet: str | None
    columns: list[str]
    column_addresses: list[str | None] = Field(default_factory=list)
    header_row: int | None = None
    selection: str | None = None
    rows: list[list[Cell]]
    total: int
    offset: int = 0
    page_size: int | None = None
    can_reference: bool = False
    chart: Chart | None = None
    filter_action: Literal["filter", "clear_filter"] | None = None
    filter_description: str = ""
    document_title: str | None = None
    query_description: str = ""


class UndoInfo(BaseModel):
    model_config = ConfigDict(frozen=True)
    undo_id: str = Field(default_factory=lambda: uuid4().hex)
    book_id: str
    sheet: str
    action: Literal["filter", "clear_filter", "chart"]
    result_id: str


@dataclass(eq=False)
class _Change:
    info: UndoInfo
    sheet_identity: object
    change: object


@dataclass
class _Preview:
    result: ExcelResult
    layout: ExcelLayout | None
    criteria: dict[int, str] | None = None
    sheet_identity: object | None = None
    consumed: bool = False
    auto_run: ExcelRun | None = None
    is_sheet_header: bool = False
    table: TableRows | None = None

    def page(self, offset: int, limit: int | None) -> ExcelResult:
        result = self.result.model_copy(deep=True)
        if result.page_size is not None:
            count = min(limit or result.page_size, result.page_size)
            result.offset = offset
            if self.table is not None and (offset or count > len(result.rows)):
                result.rows = list(self.table.read(offset, count))
            else:
                result.rows = result.rows[offset : offset + count]
        return result


def _cell(value: object) -> Cell:
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float) and math.isfinite(value):
        return value
    raise InvalidRequestError("지원하지 않는 셀 값이 있습니다.")


def _columns(layout: ExcelLayout) -> list[Column]:
    if layout.left < 1 or not 1 <= len(layout.headers) <= MAX_COLUMN - layout.left + 1:
        raise InvalidRequestError("원본 열 주소는 A~XFD여야 합니다.")
    if any(len(name) > 255 for name in layout.headers):
        raise InvalidRequestError("헤더 이름은 255자까지 지원합니다.")
    return [Column(name, column_letter(layout.left + i)) for i, name in enumerate(layout.headers)]


def _number(value: Cell) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise InvalidRequestError("값 열에 숫자가 아닌 셀이 있습니다.")
    return float(value)


def _check_output_width(width: int) -> None:
    if width > MAX_RESULT_COLUMNS:
        raise InvalidRequestError(
            f"결과 표는 최대 {MAX_RESULT_COLUMNS}열입니다. 필요한 열을 지정하거나 집계하세요."
        )


def _project(
    plan: ExcelPlan, columns: list[Column], data: Iterable[list[Cell]]
) -> tuple[list[Column], Iterable[list[Cell]]]:
    if not plan.aggregate:
        indices = project_indices(columns, plan.range, plan.columns)
        _check_output_width(len(indices))
        if plan.chart and len(indices) != 2:
            raise InvalidRequestError("차트에는 범주와 숫자 열 두 개를 선택하세요.")
        return [columns[i] for i in indices], ([row[i] for i in indices] for row in data)

    category = resolve(columns, plan.group_by) if plan.group_by else None
    measure = resolve(columns, plan.measure) if plan.measure else None
    # Python treats boolean True and numeric 1 as the same key. Excel does not.
    groups: dict[tuple[bool, Cell], list[float]] = {}
    if category is None:
        groups[False, None] = []
    for row in data:
        key = row[category] if category is not None else None
        values = groups.setdefault((isinstance(key, bool), key), [])
        if measure is None:
            values.append(1)
        elif row[measure] is not None:
            values.append(_number(row[measure]))
    rows: list[list[Cell]] = []
    for (_, key), values in groups.items():
        value: Cell = None
        if plan.aggregate == "count":
            value = len(values)
        elif values:
            if plan.aggregate == "min":
                value = min(values)
            elif plan.aggregate == "max":
                value = max(values)
            else:
                value = _number(sum(values))
                if plan.aggregate == "avg":
                    value /= len(values)
        rows.append([key, value] if plan.group_by else [value])
    operand = plan.measure.address if isinstance(plan.measure, ColumnAddress) else plan.measure
    label = f"{plan.aggregate}({operand or '*'})"
    projected = [columns[category]] if category is not None else []
    if len(label) > 255 or (projected and projected[0].name == label):
        label = plan.aggregate
        if projected and projected[0].name == label:
            label += " 결과"
    projected.append(Column(label, None))
    return projected, rows


def _scope_indices(layout: ExcelLayout, addresses: list[str]) -> list[int]:
    if not 1 <= len(addresses) <= MAX_RESULT_COLUMNS:
        raise InvalidRequestError(f"조회할 열을 1~{MAX_RESULT_COLUMNS}개 선택하세요.")
    try:
        indices = sorted(column_number(address) - layout.left for address in addresses)
    except ValueError:
        raise InvalidRequestError("선택한 열 주소를 확인하세요.") from None
    if indices[0] < 0 or indices[-1] >= len(layout.headers) or len(set(indices)) != len(indices):
        raise InvalidRequestError("선택한 열이 원본 범위를 벗어나거나 중복됩니다.")
    return indices


def _sheet_rows(
    grid: ExcelGrid, plan: ExcelPlan, scope: list[int] | None, cancelled: Event
) -> tuple[list[Column], Iterable[list[Cell]]]:
    fields = _columns(grid.layout)
    width = len(fields)
    if plan.action in ("filter", "clear_filter") and width > MAX_FILTER_COLUMNS:
        raise InvalidRequestError(f"Excel 필터 변경은 최대 {MAX_FILTER_COLUMNS}열까지 지원합니다.")
    if scope is not None:
        scoped_rows = (
            grid.read_columns(scope, True)
            if grid.read_columns
            else ([row[i] for i in scope] for row in grid.rows)
        )
        return [fields[i] for i in scope], (
            [_cell(v) for v in row] for row in scoped_rows if any(v is not None for v in row)
        )
    named = [i for i, field in enumerate(fields) if field.name]
    if not plan.aggregate and not plan.columns and not plan.range and named:
        _check_output_width(named[-1] - named[0] + 1)
    if grid.read_columns and (plan.columns or plan.range or plan.aggregate):
        if plan.aggregate:
            needed = {resolve(fields, ref) for ref in (plan.group_by, plan.measure) if ref}
        else:
            needed = set(project_indices(fields, plan.range, plan.columns))
        for group in [plan.conditions, *plan.any_of]:
            needed.update(resolve(fields, c.ref) for c in group)
        indices = sorted(needed)
        # Only columns inside the known data boundaries survive blank-edge trimming for sure.
        if 0 < len(indices) < width and (
            grid.layout.selection or (named and named[0] <= indices[0] and indices[-1] <= named[-1])
        ):
            blank_matches = all(c.matches(None) for c in plan.conditions) and (
                not plan.any_of or any(all(c.matches(None) for c in group) for group in plan.any_of)
            )
            rows = grid.read_columns(indices, not blank_matches)
            return [fields[i] for i in indices], ([_cell(v) for v in row] for row in rows)

    def validated() -> Iterable[list[Cell]]:
        for source in grid.rows:
            if len(source) != width:
                raise InvalidRequestError("행의 열 수가 다릅니다.")
            row = [_cell(item) for item in source]
            if any(v is not None for v in row):
                yield row

    if grid.layout.selection or (fields[0].name and fields[-1].name):
        return fields, validated()

    # Blank edge headers may still have data in the last block. Scan once and
    # replay a compressed snapshot so a changing worksheet is never read twice.
    start, stop = (named[0], named[-1] + 1) if named else (width, 0)

    def measure_edges() -> Iterable[list[Cell]]:
        nonlocal start, stop
        for row in validated():
            for i in range(start):
                if row[i] not in (None, ""):
                    start = i
                    break
            for i in range(width - 1, stop - 1, -1):
                if row[i] not in (None, ""):
                    stop = i + 1
                    break
            yield row

    snapshot = TableRows(measure_edges(), width)
    if start >= stop:
        raise InvalidRequestError("데이터가 없습니다.")
    return fields[start:stop], (row[start:stop] for row in snapshot.read(cancelled=cancelled))


def _describe_conditions(plan: ExcelPlan) -> str:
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
    return " 그리고 ".join(clauses)


def _column_preview(
    book_id: str, sheet: str, layout: ExcelLayout, fields: list[Column]
) -> _Preview:
    return _Preview(
        ExcelResult(
            book_id=book_id,
            sheet=sheet,
            header_row=layout.header_row,
            selection=layout.selection,
            columns=["열 이름", "주소"],
            rows=[[field.name, field.address] for field in fields],
            total=len(fields),
        ),
        layout,
    )


def _preview(
    port: ExcelPort,
    book_id: str,
    plan: ExcelPlan,
    previous: _Preview | None,
    cancelled: Event,
    scope: list[int] | None,
    pinned: ExcelLayout | None,
) -> _Preview:
    sheet = plan.sheet
    selection = pinned.selection if pinned else None
    if sheet is None:
        sheets = [previous.result.sheet] if previous else port.sheets(book_id)
        return _Preview(
            ExcelResult(
                book_id=book_id,
                sheet=None,
                selection=previous.result.selection if previous else None,
                columns=["시트"],
                rows=[[name] for name in sheets[:MAX_ROWS]],
                total=len(sheets),
            ),
            None,
        )
    if previous:
        layout = previous.layout
        assert layout is not None
        fields = [
            Column(name, address)
            for name, address in zip(
                previous.result.columns, previous.result.column_addresses, strict=True
            )
        ]
        sources = (
            previous.table.read(cancelled=cancelled) if previous.table else previous.result.rows
        )
    elif plan.action == "columns":
        layout = port.headers(book_id, sheet, header_row=plan.header_row, selection=selection)
        fields = _columns(layout)
        sources = []
    else:
        grid = port.read(
            book_id, sheet, header_row=plan.header_row, selection=selection, cancelled=cancelled
        )
        layout = grid.layout
        if pinned and layout != pinned:
            raise ConflictError("선택한 헤더나 범위가 변경됐습니다. 헤더를 다시 확인하세요.")
        fields, sources = _sheet_rows(grid, plan, scope, cancelled)

    if plan.action == "columns":
        if pinned and layout != pinned:
            raise ConflictError("선택한 헤더나 범위가 변경됐습니다. 헤더를 다시 확인하세요.")
        if scope is not None:
            fields = [fields[i] for i in scope]
        if plan.range:
            fields = [fields[i] for i in project_indices(fields, plan.range, [])]
        return _column_preview(book_id, sheet, layout, fields)
    checks = [(resolve(fields, c.ref), c) for c in plan.conditions]
    alternatives = [[(resolve(fields, c.ref), c) for c in group] for group in plan.any_of]
    if plan.action == "filter" and len({i for i, _ in checks}) != len(checks):
        raise InvalidRequestError("필터는 같은 열에 하나의 조건만 지정할 수 있습니다.")
    data = (
        row
        for row in sources
        if all(c.matches(row[i]) for i, c in checks)
        and (
            not alternatives
            or any(all(c.matches(row[i]) for i, c in group) for group in alternatives)
        )
    )
    columns, projected = _project(plan, fields, data)
    table = None
    if plan.chart:
        visible = list(islice(projected, MAX_POINTS + 1))
        if not 1 <= len(visible) <= MAX_POINTS:
            raise InvalidRequestError(
                "차트에는 1~100개 항목이 필요합니다. 조건이나 집계를 조정하세요."
            )
        for row in visible:
            _number(row[1])
            if row[0] is None or not str(row[0]).strip():
                raise InvalidRequestError("차트 범주에 빈 셀이 있습니다.")
        if sum(len(v) for r in visible for v in r if isinstance(v, str)) > MAX_TEXT:
            raise InvalidRequestError("표시할 텍스트가 너무 많습니다. 열이나 조건을 좁혀 주세요.")
    else:
        table = TableRows(projected, len(columns))
        visible = list(table.read(limit=table.page_size, cancelled=cancelled))
    result = ExcelResult(
        book_id=book_id,
        sheet=sheet,
        columns=[field.name for field in columns],
        column_addresses=[field.address for field in columns],
        header_row=layout.header_row,
        selection=layout.selection,
        rows=visible,
        total=table.total if table else len(visible),
        page_size=table.page_size if table else None,
        chart=plan.chart,
        document_title=plan.document_title,
        query_description=_describe_conditions(plan),
        can_reference=True,
    )
    preview = _Preview(result, layout, table=table if result.total > len(visible) else None)
    if plan.action in ("filter", "clear_filter"):
        result.filter_action = plan.action
        criteria: dict[int, str] = {}
        descriptions = []
        for i, condition in checks:
            field = fields[i]
            assert field.address is not None
            criterion = condition.criterion()
            criteria[column_number(field.address) - layout.left + 1] = criterion
            descriptions.append(f"[{field.address}] {field.name} {criterion}")
        result.filter_description = " · ".join(descriptions) or "전체 필터 해제"
        preview.criteria = criteria
    return preview


class ExcelService:
    def __init__(self, factory: Callable[[], ExcelPort] = ExcelCom):
        self._automation = os.getenv("SSD_STUDIO_EXCEL_AUTOMATION", "1") == "1"
        self._export = os.getenv("SSD_STUDIO_EXCEL_EXPORT", "1") == "1"
        self._factory = factory
        self._worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="excel-sta")
        self._port: ExcelPort | None = None
        self._results: OrderedDict[str, _Preview] = OrderedDict()
        # Intermediate sheets/columns probes should not displace data tabs.
        self._metadata: OrderedDict[str, _Preview] = OrderedDict()
        self._changes: list[_Change] = []

    def check_policy(self) -> None:
        if not self._automation:
            raise UnavailableError(
                "서버 시작 설정에서 Excel 자동화가 차단되어 있습니다 (SSD_STUDIO_EXCEL_AUTOMATION)."
            )
        if not self._export:
            raise UnavailableError(
                "서버 시작 설정에서 Studio로 Excel 데이터를 가져오는 기능이 차단되어 있습니다 "
                "(SSD_STUDIO_EXCEL_EXPORT)."
            )

    async def _call[T](self, operation: Callable[[ExcelPort], T]) -> T:
        self.check_policy()

        def execute() -> T:
            try:
                if self._port is None:
                    self._port = self._factory()
                return operation(self._port)
            except StudioError as error:
                # Keep worker frames containing COM references on their owning STA.
                failure = error.with_traceback(None)
            except RuntimeError as error:
                failure = UnavailableError(str(error))
            raise failure

        return await asyncio.get_running_loop().run_in_executor(self._worker, execute)

    async def books(self) -> list[dict[str, str]]:
        return await self._call(lambda port: port.books())

    async def selection(self, book_id: str, header_index: int = 1) -> ExcelResult:
        def inspect(port: ExcelPort) -> ExcelResult:
            sheet, identity, layout = port.selection(book_id, header_index)
            if not layout.selection or port.sheet_identity(book_id, sheet) != identity:
                raise ConflictError("선택한 시트가 변경됐습니다. 범위를 다시 가져오세요.")
            preview = _column_preview(book_id, sheet, layout, _columns(layout))
            preview.is_sheet_header = True
            preview.sheet_identity = identity
            return self._cache(preview)

        return await self._call(inspect)

    async def plan(
        self,
        book_id: str,
        plan: ExcelPlan,
        *,
        source_id: str | None = None,
        header_id: str | None = None,
        column_scope: list[str] | None = None,
        run: ExcelRun | None = None,
    ) -> ExcelResult:
        cancelled = Event()

        def prepare(port: ExcelPort) -> ExcelResult:
            if run is not None:
                # A newer plan (even a metadata probe or a failed plan) supersedes
                # any pending automatic change in the same conversation.
                for cached in self._results.values():
                    if cached.auto_run and cached.auto_run.session_id == run.session_id:
                        cached.auto_run = None
            if header_id is not None and source_id is not None:
                raise InvalidRequestError("이전 표와 원본 헤더를 동시에 선택할 수 없습니다.")
            previous = self._get(source_id) if source_id is not None else None
            header = self._get(header_id) if header_id is not None else None
            scope = None
            if column_scope is not None and header is None:
                raise InvalidRequestError("열을 제한하려면 먼저 시트와 헤더를 선택하세요.")
            pin = plan.sheet
            effective = plan
            if header:
                pin = header.result.sheet
                if (
                    not header.is_sheet_header
                    or not pin
                    or not header.layout
                    or header.result.book_id != book_id
                ):
                    raise ConflictError("선택한 통합 문서의 원본 헤더를 다시 확인하세요.")
                if column_scope is not None:
                    scope = _scope_indices(header.layout, column_scope)
                if plan.sheet is not None and plan.sheet != pin:
                    raise InvalidRequestError("선택한 헤더의 시트만 지정할 수 있습니다.")
                row = header.layout.header_row
                if plan.header_row is not None and plan.header_row != row:
                    raise InvalidRequestError("선택한 헤더의 행 번호와 다릅니다.")
                if plan.action in ("filter", "clear_filter"):
                    if not row:
                        raise InvalidRequestError(
                            "헤더가 없는 표에는 Excel 필터를 적용할 수 없습니다."
                        )
                    if header.layout.selection and row == header.layout.bottom:
                        raise InvalidRequestError(
                            "필터를 적용하려면 헤더 아래 데이터 행을 선택하세요."
                        )
                if plan.sheet is not None:
                    effective = plan.model_copy(update={"header_row": row})
            if previous:
                if plan.header_row is not None:
                    raise InvalidRequestError("이전 표의 헤더 행을 변경할 수 없습니다.")
                if previous.result.book_id != book_id:
                    raise ConflictError("다른 통합 문서의 결과입니다.")
                if not previous.result.can_reference or plan.action in ("filter", "clear_filter"):
                    raise InvalidRequestError("이전 표에서는 조회와 차트만 지원합니다.")
                pin = previous.result.sheet
                if plan.sheet and plan.sheet != pin:
                    raise InvalidRequestError("참조 중인 표의 시트만 지정할 수 있습니다.")
            identity = port.sheet_identity(book_id, pin) if pin else None
            origin = previous or header
            if origin and identity != origin.sheet_identity:
                raise ConflictError("참조한 시트가 교체됐습니다.")
            if (
                header
                and header.layout
                and pin
                and plan.action != "columns"
                and port.headers(
                    book_id,
                    pin,
                    header_row=header.layout.header_row,
                    selection=header.layout.selection,
                )
                != header.layout
            ):
                raise ConflictError("선택한 헤더나 범위가 변경됐습니다. 헤더를 다시 확인하세요.")
            # For a sheet listing both kinds of source pin the list to one sheet.
            preview = _preview(
                port,
                book_id,
                effective,
                origin if not plan.sheet else previous,
                cancelled,
                scope,
                header.layout if header else None,
            )
            if cancelled.is_set():
                raise UnavailableError("Excel 조회를 취소했습니다.")
            preview.is_sheet_header = plan.action == "columns" and not previous
            if pin:
                if identity != port.sheet_identity(book_id, pin):
                    raise ConflictError("조회 도중 시트가 교체됐습니다. 다시 요청하세요.")
                preview.sheet_identity = identity
            if cancelled.is_set():
                raise UnavailableError("Excel 조회를 취소했습니다.")
            if plan.requests_change:
                preview.auto_run = run
            return self._cache(preview)

        try:
            return await self._call(prepare)
        except asyncio.CancelledError:
            cancelled.set()
            raise

    def _cache(self, preview: _Preview) -> ExcelResult:
        cache = self._results if preview.result.can_reference else self._metadata
        cache[preview.result.id] = preview
        if len(cache) > MAX_RESULTS:
            cache.popitem(last=False)
        return preview.result.model_copy(deep=True)

    def _get(self, result_id: str) -> _Preview:
        cache = self._metadata if result_id in self._metadata else self._results
        preview = cache.get(result_id)
        if preview is None:
            raise NotFoundError("결과가 만료됐습니다. 다시 요청하세요.")
        cache.move_to_end(result_id)
        return preview

    async def result(
        self, result_id: str, *, offset: int = 0, limit: int | None = None
    ) -> ExcelResult:
        return await self._call(lambda _: self._get(result_id).page(offset, limit))

    async def apply(self, book_id: str, result_id: str, *, insert: bool) -> UndoInfo:
        return await self._apply(book_id, result_id, insert=insert, run=None)

    async def auto_apply(self, book_id: str, result_id: str, run: ExcelRun) -> UndoInfo:
        return await self._apply(book_id, result_id, insert=None, run=run)

    async def _apply(
        self, book_id: str, result_id: str, *, insert: bool | None, run: ExcelRun | None
    ) -> UndoInfo:
        def commit(port: ExcelPort) -> UndoInfo:
            preview = self._get(result_id)
            result = preview.result
            sheet = result.sheet
            if not sheet or result.book_id != book_id:
                raise ConflictError("선택한 통합 문서의 결과가 아닙니다.")
            if insert is None and (run is None or preview.auto_run != run):
                raise ConflictError("현재 실행의 자동 적용 대상이 아닙니다.")
            is_chart = result.chart is not None
            action = "chart" if is_chart else result.filter_action
            if action is None or (insert is not None and insert != is_chart):
                raise InvalidRequestError("요청한 작업을 지원하지 않는 결과입니다.")
            if preview.consumed:
                raise ConflictError("이미 실행을 요청한 결과입니다. Excel에서 확인하세요.")
            layout = preview.layout
            if (
                layout is None
                or port.headers(
                    book_id, sheet, header_row=layout.header_row, selection=layout.selection
                )
                != layout
            ):
                raise ConflictError("범위 또는 열이 변경됐습니다. 다시 요청하세요.")
            # COM 실패는 일부 변경이 이미 반영됐을 수도 있어 재전송하지 않는다.
            preview.consumed = True
            if result.chart:
                change = port.insert(
                    book_id,
                    sheet,
                    result.chart,
                    [str(r[0]) for r in result.rows],
                    [_number(r[1]) for r in result.rows],
                    expected_sheet=preview.sheet_identity,
                    expected_layout=layout,
                )
            elif preview.criteria is not None:
                change = port.filter(
                    book_id,
                    sheet,
                    preview.criteria,
                    expected_sheet=preview.sheet_identity,
                    expected_layout=layout,
                )
            else:
                raise InvalidRequestError("필터 조건이 없는 결과입니다.")
            info = UndoInfo(book_id=book_id, sheet=sheet, action=action, result_id=result_id)
            self._changes.append(_Change(info, preview.sheet_identity, change))
            if len(self._changes) > MAX_CHANGES:
                self._changes.pop(0)
            return info

        return await self._call(commit)

    def _latest_change(self, book_id: str) -> _Change | None:
        return next((c for c in reversed(self._changes) if c.info.book_id == book_id), None)

    async def latest_undo(self, book_id: str) -> UndoInfo | None:
        def latest(_: ExcelPort) -> UndoInfo | None:
            entry = self._latest_change(book_id)
            return entry.info if entry else None

        return await self._call(latest)

    async def undo(self, book_id: str, undo_id: str) -> UndoInfo | None:
        def restore(port: ExcelPort) -> UndoInfo | None:
            entry = self._latest_change(book_id)
            if entry is None or entry.info.undo_id != undo_id:
                raise ConflictError("이 통합 문서의 마지막 변경을 다시 확인하세요.")
            port.undo(book_id, entry.info.sheet, entry.change, expected_sheet=entry.sheet_identity)
            self._changes.remove(entry)
            previous = self._latest_change(book_id)
            return previous.info if previous else None

        return await self._call(restore)

    async def aclose(self) -> None:
        def release() -> None:
            self._results.clear()
            self._metadata.clear()
            self._changes.clear()
            if self._port is not None:
                self._port.close()
                self._port = None

        try:
            await asyncio.get_running_loop().run_in_executor(self._worker, release)
        finally:
            self._worker.shutdown(wait=False)
