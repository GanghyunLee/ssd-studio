"""Build Excel previews from verified sheets or a previous result on the STA."""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from itertools import islice
from threading import Event
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, Field

from ssd_studio.errors import (
    ConflictError,
    InvalidRequestError,
    UnavailableError,
)
from ssd_studio.services.data_plan import name_rank
from ssd_studio.services.excel_columns import (
    MAX_COLUMN,
    MAX_FILTER_COLUMNS,
    Column,
    ColumnRef,
    column_letter,
    column_number,
    project_indices,
    resolve,
)
from ssd_studio.services.excel_port import ExcelGrid, ExcelLayout, ExcelPort
from ssd_studio.services.excel_query import (
    Chart,
    ExcelPlan,
    check_output_width,
    describe_conditions,
    filtered_rows,
    number,
    ordered_rows,
    project,
)
from ssd_studio.services.excel_rows import MAX_TEXT, Cell, TableRows
from ssd_studio.services.excel_scope import Binding, Scope

MAX_POINTS = 100


@dataclass(frozen=True)
class ExcelRun:
    session_id: str
    run_id: str


class ExcelResult(BaseModel):
    id: str = Field(default_factory=lambda: uuid4().hex)
    book_id: str
    sheet: str | None
    source_sheets: list[str] | None = None
    restricted_columns: int | None = None
    target_sheet: str | None = None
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


@dataclass
class Preview:
    result: ExcelResult
    layout: ExcelLayout | None
    criteria: dict[int, str] | None = None
    sheet_identity: object | None = None
    consumed: bool = False
    auto_run: ExcelRun | None = None
    is_sheet_header: bool = False
    table: TableRows | None = None
    scope_id: str | None = None
    origins: Scope | None = None

    def page(self, offset: int = 0, limit: int | None = None) -> ExcelResult:
        result = self.result
        if result.page_size is None:
            return result.model_copy(deep=True)
        count = min(limit or result.page_size, result.page_size)
        if self.table is not None and (offset or count > len(result.rows)):
            rows = list(self.table.read(offset, count))
        else:
            # Cells are scalars. Only the row lists need copying.
            rows = [row.copy() for row in result.rows[offset : offset + count]]
        return result.model_copy(
            update={
                "offset": offset,
                "rows": rows,
                "columns": result.columns.copy(),
                "column_addresses": result.column_addresses.copy(),
                "source_sheets": result.source_sheets.copy()
                if result.source_sheets is not None
                else None,
            }
        )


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
        check_output_width(named[-1] - named[0] + 1)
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


def header_preview(book_id: str, sheet: str, layout: ExcelLayout, identity: object) -> Preview:
    preview = _column_preview(book_id, sheet, layout, _columns(layout))
    preview.is_sheet_header = True
    preview.sheet_identity = identity
    return preview


def _column_preview(
    book_id: str, sheet: str, layout: ExcelLayout | None, fields: list[Column]
) -> Preview:
    return Preview(
        ExcelResult(
            book_id=book_id,
            sheet=sheet,
            header_row=layout.header_row if layout else None,
            selection=layout.selection if layout else None,
            columns=["열 이름", "주소"],
            rows=[[field.name, field.address] for field in fields],
            total=len(fields),
        ),
        layout,
    )


def search_metadata(result: ExcelResult, terms: list[str] | None) -> None:
    if not terms:
        return
    # Only rank names after restriction to selected sheets, columns or a prior result.
    ranked = [
        (rank, row) for row in result.rows if (rank := name_rank(str(row[0]), terms)) is not None
    ]
    ranked.sort(key=lambda item: item[0])
    result.rows = [row for _, row in ranked]
    result.total = len(ranked)


def _read_sheet(
    port: ExcelPort,
    book_id: str,
    sheet: str,
    plan: ExcelPlan,
    cancelled: Event,
    scope: list[int] | None,
    pinned: ExcelLayout | None,
) -> tuple[ExcelLayout, list[Column], Iterable[list[Cell]]]:
    grid = port.read(
        book_id,
        sheet,
        header_row=plan.header_row,
        selection=pinned.selection if pinned else None,
        restricted=scope is not None,
        cancelled=cancelled,
    )
    if pinned and grid.layout != pinned:
        raise ConflictError("선택한 헤더나 범위가 변경됐습니다. 헤더를 다시 확인하세요.")
    fields, sources = _sheet_rows(grid, plan, scope, cancelled)
    return grid.layout, fields, sources


def sheet_preview(
    port: ExcelPort,
    book_id: str,
    plan: ExcelPlan,
    previous: Preview | None,
    cancelled: Event,
    scope: list[int] | None,
    pinned: ExcelLayout | None,
) -> Preview:
    sheet = plan.sheet
    selection = pinned.selection if pinned else None
    if sheet is None:
        sheets = [previous.result.sheet] if previous else port.sheets(book_id)
        return Preview(
            ExcelResult(
                book_id=book_id,
                sheet=None,
                selection=previous.result.selection if previous else None,
                columns=["시트"],
                rows=[[name] for name in sheets],
                total=len(sheets),
            ),
            None,
        )
    if previous:
        layout = previous.layout
        assert layout is not None or previous.origins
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
        layout, fields, sources = _read_sheet(port, book_id, sheet, plan, cancelled, scope, pinned)

    if plan.action == "columns":
        if pinned and layout != pinned:
            raise ConflictError("선택한 헤더나 범위가 변경됐습니다. 헤더를 다시 확인하세요.")
        if scope is not None:
            fields = [fields[i] for i in scope]
        if plan.range:
            fields = [fields[i] for i in project_indices(fields, plan.range, [])]
        return _column_preview(book_id, sheet, layout, fields)
    checks, data = filtered_rows(plan, fields, sources)
    columns, projected = project(plan, fields, data)
    preview = _finish(book_id, sheet, plan, columns, projected, layout, cancelled)
    result = preview.result
    if plan.action in ("filter", "clear_filter"):
        assert layout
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


def _finish(
    book_id: str,
    sheet: str,
    plan: ExcelPlan,
    columns: list[Column],
    projected: Iterable[list[Cell]],
    layout: ExcelLayout | None,
    cancelled: Event,
) -> Preview:
    projected = ordered_rows(plan, columns, projected, cancelled)
    table = None
    if plan.chart:
        visible = list(islice(projected, MAX_POINTS + 1))
        if not 1 <= len(visible) <= MAX_POINTS:
            raise InvalidRequestError(
                "차트에는 1~100개 항목이 필요합니다. 조건이나 집계를 조정하세요."
            )
        for row in visible:
            number(row[1])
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
        header_row=layout.header_row if layout else None,
        selection=layout.selection if layout else None,
        rows=visible,
        total=table.total if table else len(visible),
        page_size=table.page_size if table else None,
        chart=plan.chart,
        document_title=plan.document_title,
        query_description=describe_conditions(plan),
        can_reference=True,
    )
    return Preview(result, layout, table=table if result.total > len(visible) else None)


def _bound_preview(
    port: ExcelPort,
    binding: Binding,
    plan: ExcelPlan,
    cancelled: Event,
) -> Preview:
    layout = binding.layout
    if plan.header_row is not None and plan.header_row != layout.header_row:
        raise InvalidRequestError("적용된 헤더 행과 다릅니다.")
    if plan.action in ("filter", "clear_filter") and (
        not layout.header_row or (layout.selection and layout.header_row == layout.bottom)
    ):
        raise InvalidRequestError("Excel 필터에는 헤더와 데이터 행이 필요합니다.")
    binding.verify(port)
    effective = plan.model_copy(update={"header_row": layout.header_row})
    preview = sheet_preview(
        port, binding.book_id, effective, None, cancelled, binding.indices, layout
    )
    binding.verify(port)
    if binding.indices is not None:
        preview.result.restricted_columns = len(binding.indices)
    preview.sheet_identity = binding.identity
    return preview


def _bound_columns(binding: Binding) -> list[Column]:
    fields = _columns(binding.layout)
    return fields if binding.indices is None else [fields[i] for i in binding.indices]


def _combined_columns(
    plan: ExcelPlan, origins: Scope, refs: list[ColumnRef | None]
) -> list[Column]:
    # Check every referenced name against each restricted layout before reading data.
    schema: list[Column] | None = None
    for binding in origins.values():
        fields = _bound_columns(binding)
        for ref in refs:
            if ref is not None:
                resolve(fields, ref)
        if plan.aggregate:
            projected, _ = project(plan, fields, [])
        else:
            projected = [fields[i] for i in project_indices(fields, None, plan.columns)]
        names = [field.name for field in projected]
        if not all(names) or len(set(names)) != len(names):
            raise InvalidRequestError("빈 이름이나 중복 이름이 있습니다. 공통 열을 지정하세요.")
        if schema is None:
            schema = projected
        elif names != [field.name for field in schema]:
            raise InvalidRequestError("시트별 열 구성이 다릅니다. 공통 열 이름을 지정하세요.")
        else:
            schema = [
                Column(a.name, a.address if a.address == b.address else None)
                for a, b in zip(schema, projected, strict=True)
            ]
    assert schema
    check_output_width(len(schema) + 1)
    used_names = {field.name for field in schema}
    label = "원본 시트"
    suffix = 1
    while label in used_names:
        suffix += 1
        label = f"원본 시트 {suffix}"
    return [Column(label, None), *schema]


def _combine(
    port: ExcelPort,
    book_id: str,
    plan: ExcelPlan,
    origins: Scope,
    cancelled: Event,
) -> Preview:
    refs = [*plan.columns, plan.group_by, plan.measure]
    refs.extend(c.ref for group in [plan.conditions, *plan.any_of] for c in group)
    columns = _combined_columns(plan, origins, refs)

    # Validate by name before conditions can hide incompatible rows or an
    # aggregate can replace the original field with a numeric result.
    types: dict[str, type] = {}

    def check_type(name: str, value: Cell) -> None:
        if value in (None, ""):
            return
        kind = float if type(value) in (float, int) else type(value)
        if types.setdefault(name, kind) != kind:
            raise InvalidRequestError("같은 열의 값 형식이 다릅니다. 원본과 조건을 확인하세요.")

    for group in [plan.conditions, *plan.any_of]:
        for condition in group:
            assert condition.column is not None
            check_type(condition.column.strip(), condition.value)

    def checked_rows(fields: list[Column], sources: Iterable[list[Cell]]) -> Iterable[list[Cell]]:
        indices = {resolve(fields, ref) for ref in refs if ref is not None}
        if not plan.aggregate and not plan.columns:
            indices.update(range(len(fields)))
        checks = [(i, fields[i].name) for i in indices]
        for row in sources:
            for index, name in checks:
                check_type(name, row[index])
            yield row

    def rows() -> Iterable[list[Cell]]:
        for sheet, binding in origins.items():
            if cancelled.is_set():
                raise UnavailableError("Excel 조회를 취소했습니다.")
            binding.verify(port)
            single = plan.model_copy(
                update={
                    "sheet": sheet,
                    "sheets": None,
                    "action": "query",
                    "chart": None,
                    "header_row": binding.layout.header_row,
                    "insert_chart": False,
                    "target_sheet": None,
                }
            )
            _, fields, sources = _read_sheet(
                port, book_id, sheet, single, cancelled, binding.indices, binding.layout
            )
            _, filtered = filtered_rows(single, fields, checked_rows(fields, sources))
            projected, data = project(single, fields, filtered)
            if [field.name for field in projected] != [field.name for field in columns[1:]]:
                raise InvalidRequestError("시트별 열 구성이 다릅니다. 공통 열을 지정하세요.")
            for row in data:
                yield [sheet, *row]
            binding.verify(port)

    return _finish(book_id, "통합 결과", plan, columns, rows(), None, cancelled)


def _verify_sheets(port: ExcelPort, book_id: str, origins: Scope, cancelled: Event) -> None:
    actual = port.sheet_identities(book_id, list(origins), cancelled)
    if actual != [binding.identity for binding in origins.values()]:
        raise ConflictError("선택한 시트가 교체됐습니다. 다시 선택하세요.")


def _common_columns(port: ExcelPort, book_id: str, origins: Scope, cancelled: Event) -> Preview:
    common: dict[str, str | None] | None = None
    for binding in origins.values():
        if cancelled.is_set():
            raise UnavailableError("Excel 조회를 취소했습니다.")
        binding.verify(port, headers=True)
        fields = _bound_columns(binding)
        counts = Counter(field.name for field in fields)
        unique = {f.name: f.address for f in fields if f.name and counts[f.name] == 1}
        if common is None:
            common = unique
        else:
            common = {
                name: address if address == unique[name] else None
                for name, address in common.items()
                if name in unique
            }
    assert common is not None
    return _column_preview(
        book_id, "공통 열", None, [Column(name, address) for name, address in common.items()]
    )


def scoped_preview(
    port: ExcelPort,
    book_id: str,
    scope: Scope,
    plan: ExcelPlan,
    previous: Preview | None,
    cancelled: Event,
) -> Preview:
    if previous:
        if (
            not previous.origins
            or not previous.result.can_reference
            or previous.result.book_id != book_id
            or plan.sheets
            or plan.header_row is not None
            or plan.action in ("filter", "clear_filter")
            or (plan.sheet and plan.sheet != previous.result.sheet)
        ):
            raise InvalidRequestError("참조 중인 표의 시트와 열만 사용할 수 있습니다.")
        origins = previous.origins
        _verify_sheets(port, book_id, origins, cancelled)
        if plan.action != "sheets" and plan.sheet is None:
            plan = plan.model_copy(update={"sheet": previous.result.sheet})
        preview = sheet_preview(port, book_id, plan, previous, cancelled, None, None)
    elif plan.action == "sheets":
        names = list(scope)
        _verify_sheets(port, book_id, scope, cancelled)
        only = scope[names[0]] if len(names) == 1 else None
        return Preview(
            ExcelResult(
                book_id=book_id,
                sheet=None,
                selection=only.layout.selection if only else None,
                columns=["시트"],
                rows=[[s] for s in names],
                total=len(names),
            ),
            None,
        )
    else:
        if not plan.sheets and plan.sheet is None:
            if len(scope) != 1:
                raise InvalidRequestError(
                    "시트가 여러 개입니다. sheet 또는 sheets를 지정하세요.",
                    code="ambiguous_sheet",
                )
            plan = plan.model_copy(update={"sheet": next(iter(scope))})
        names = plan.sheets or [plan.sheet or ""]
        if any(name not in scope for name in names):
            raise InvalidRequestError("적용된 시트만 지정할 수 있습니다.")
        origins = {name: scope[name] for name in names}
        if plan.sheets and plan.action == "columns":
            preview = _common_columns(port, book_id, origins, cancelled)
        elif plan.sheets:
            preview = _combine(port, book_id, plan, origins, cancelled)
        else:
            preview = _bound_preview(port, origins[names[0]], plan, cancelled)
    preview.origins = origins
    if len(origins) > 1:
        preview.result.source_sheets = list(origins)
        preview.result.header_row = None
        preview.result.selection = None
        if plan.insert_chart and not plan.target_sheet:
            raise InvalidRequestError("차트를 삽입할 원본 시트 하나를 지정하세요.")
    if plan.target_sheet and plan.target_sheet not in origins:
        raise InvalidRequestError("차트 대상은 원본 시트 중 하나여야 합니다.")
    if plan.chart and plan.target_sheet:
        preview.result.target_sheet = plan.target_sheet
    return preview
