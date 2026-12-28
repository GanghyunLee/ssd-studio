"""Excel automation confined to the lifetime of one STA worker."""

import math
from collections import Counter
from collections.abc import Callable, Iterable
from contextlib import suppress
from dataclasses import dataclass
from functools import wraps
from threading import Event
from typing import Any
from uuid import uuid4

from ssd_studio.services.excel_columns import MAX_COLUMN, MAX_FILTER_COLUMNS, column_letter

_XL_SHEET_VISIBLE = -1
_BLOCK_CELLS = 100_000


class _ExcelError(RuntimeError):
    pass


@dataclass(frozen=True)
class ExcelLayout:
    top: int
    left: int
    bottom: int
    header_row: int
    headers: tuple[str, ...]
    selection: str | None = None


@dataclass(frozen=True)
class ExcelGrid:
    layout: ExcelLayout
    rows: Iterable[list[object]]
    read_columns: Callable[[list[int], bool], Iterable[list[object]]] | None = None


def _matrix(value: Any) -> list[list[object]]:
    # Excel returns a scalar for exactly one cell, otherwise a 2-D SAFEARRAY.
    return [list(row) for row in value] if isinstance(value, tuple) else [[value]]


def _labels(row: list[object]) -> tuple[str, ...]:
    return tuple("" if cell is None else str(cell).strip() for cell in row)


def _layout(
    used: Any,
    header_row: int | None,
    *,
    selected: bool = False,
    read_data: bool = False,
    restricted: bool = False,
    cancelled: Event | None = None,
) -> ExcelGrid:
    top, left = int(used.Row), int(used.Column)
    height, width = int(used.Rows.Count), int(used.Columns.Count)
    bottom = top + height - 1
    if used.Areas.Count != 1 or left < 1 or not 1 <= width <= MAX_COLUMN - left + 1:
        raise _ExcelError("시트의 사용 범위를 확인하세요. 원본 열 주소는 A~XFD입니다.")
    if header_row is not None and header_row != 0 and not top <= header_row <= bottom:
        raise _ExcelError("헤더 행 번호가 사용 범위를 벗어났습니다.")
    small = height * width <= _BLOCK_CELLS and width <= 1_000
    values = _matrix(used.Value2) if read_data and small and not restricted else None
    if values is not None and (len(values) != height or any(len(r) != width for r in values)):
        raise _ExcelError("사용 범위의 셀을 모두 읽을 수 없습니다.")

    def row_at(index: int) -> list[object]:
        if values is not None:
            return values[index]
        row = _matrix(used.Rows.Item(index + 1).Value2)[0]
        if len(row) != width:
            raise _ExcelError("헤더 행을 읽을 수 없습니다.")
        return row

    if header_row == 0:
        labels = ("",) * width
    elif header_row is None:
        index, labels = _detect_header(used, row_at, min(height, 32))
        header_row = top + index
    else:
        labels = _labels(row_at(header_row - top))
    if any(len(label) > 255 for label in labels):
        raise _ExcelError("열 이름은 255자 이하여야 합니다.")
    address = None
    if selected:
        address = f"{column_letter(left)}{top}:{column_letter(left + width - 1)}{bottom}"
    layout = ExcelLayout(top, left, bottom, header_row, labels, address)
    start = header_row - top + 1 if header_row else 0
    if read_data and values is None:
        return ExcelGrid(
            layout,
            _read_blocks(used, start, height, width, cancelled),
            lambda indices, skip_empty: _read_columns(
                used, start, height, width, indices, skip_empty, cancelled
            ),
        )
    return ExcelGrid(layout, values[start:] if values else [])


def _detect_header(
    used: Any, row_at: Callable[[int], list[object]], limit: int
) -> tuple[int, tuple[str, ...]]:
    # Never skip an ordinary one-cell header in favour of a wider data row.
    # A merged title or blank separator is needed before advancing past text.
    candidate: tuple[int, tuple[str, ...], int] | None = None
    for index in range(limit):
        row = row_at(index)
        labels = _labels(row)
        filled = [i for i, label in enumerate(labels) if label]
        if not filled:
            continue
        if candidate:
            first, names, column = candidate
            merged = used.Cells.Item(first + 1, column + 1).MergeCells is True
            if not merged and filled == [column]:
                return first, names
            if (not merged and first + 1 == index) or len(filled) < 2:
                break
        if any(not isinstance(row[i], str) for i in filled):
            break
        if len(filled) >= 2 or len(row) == 1:
            return index, labels
        candidate = index, labels, filled[0]
    raise _ExcelError(
        "헤더를 자동으로 확인할 수 없습니다. 실제 헤더 행 번호(header_row)를 지정하거나 "
        "헤더가 없으면 0을 지정하세요."
    )


def _source_range(ws: Any, selection: str | None) -> Any:
    return ws.Range(selection) if selection is not None else ws.UsedRange


def _verified_range(ws: Any, expected: ExcelLayout) -> Any:
    used = _source_range(ws, expected.selection)
    if (
        _layout(used, expected.header_row, selected=expected.selection is not None).layout
        != expected
    ):
        raise _ExcelError("사용 범위 또는 헤더가 변경됐습니다. 다시 요청하세요.")
    return used


def _check_writable(ws: Any) -> None:
    book = ws.Parent
    if book.ReadOnly is not False:
        raise _ExcelError("읽기 전용 통합 문서는 변경할 수 없습니다.")
    try:
        auto = book.AutoSaveOn
    except AttributeError:
        # Dynamic Dispatch may mask other failures as AttributeError. Only
        # DISP_E_UNKNOWNNAME establishes that an older Excel lacks this member.
        try:
            book._oleobj_.GetIDsOfNames(0, "AutoSaveOn")
        except Exception as exc:
            if getattr(exc, "hresult", None) == -2147352570:
                return
        raise _ExcelError("Excel 자동 저장 상태를 확인할 수 없습니다.") from None
    if auto is not False:
        raise _ExcelError("자동 저장이 꺼진 통합 문서에서만 변경할 수 있습니다.")


@dataclass(frozen=True)
class _FilterState:
    address: str | None
    headers: object
    criteria: tuple[tuple[int, str, int, str | None], ...]


@dataclass(frozen=True)
class _FilterChange:
    before: _FilterState
    after: _FilterState


@dataclass(frozen=True)
class _ChartChange:
    identity: object
    fingerprint: tuple[object, ...]


def _criterion(value: object) -> str:
    if not isinstance(value, str) or not 0 < len(value) <= 255:
        raise _ExcelError("이 필터 조건은 안전하게 복원할 수 없습니다.")
    return value


def _filter_state(ws: Any, *, expected_address: str | None = None) -> _FilterState:
    if ws.ListObjects.Count:
        raise _ExcelError("Excel 표가 있는 시트는 필터 변경을 지원하지 않습니다.")
    arrows, active = ws.AutoFilterMode, ws.FilterMode
    if not isinstance(arrows, bool) or not isinstance(active, bool):
        raise _ExcelError("기존 필터 상태를 확인할 수 없습니다.")
    if not arrows:
        if active:
            raise _ExcelError("고급 필터는 변경할 수 없습니다.")
        return _FilterState(None, None, ())
    auto = ws.AutoFilter
    area = auto.Range
    address = area.Address
    if expected_address is not None and address != expected_address:
        raise _ExcelError("기존 필터 범위가 작업 대상과 다릅니다.")
    count = auto.Filters.Count
    if count != area.Columns.Count or not 1 <= count <= MAX_FILTER_COLUMNS or area.Areas.Count != 1:
        raise _ExcelError("기존 필터 범위를 안전하게 복원할 수 없습니다.")
    criteria = []
    for field in range(1, count + 1):
        item = auto.Filters.Item(field)
        if item.On is False:
            continue
        op = item.Operator
        if item.On is not True or op not in (0, 1, 2):  # simple, xlAnd, xlOr
            raise _ExcelError("기본 비교 조건이 아닌 필터는 변경할 수 없습니다.")
        first = _criterion(item.Criteria1)
        second = _criterion(item.Criteria2) if op else None
        criteria.append((field, first, op, second))
    if bool(criteria) != active:
        raise _ExcelError("기존 필터 상태를 확인할 수 없습니다.")
    return _FilterState(address, area.Rows.Item(1).Value2, tuple(criteria))


def _filter_area(ws: Any, target: _FilterState) -> Any:
    area = None
    if target.address is not None:
        area = ws.Range(target.address)
        if area.Rows.Item(1).Value2 != target.headers:
            raise _ExcelError("필터 범위의 열이 변경됐습니다.")
    return area


def _set_filter(ws: Any, target: _FilterState, area: Any) -> None:
    _check_writable(ws)
    if ws.AutoFilterMode:
        ws.AutoFilterMode = False
    if area is not None:
        if not target.criteria:
            area.AutoFilter()
        for field, first, op, second in target.criteria:
            if op:
                area.AutoFilter(field, first, op, second)
            else:
                area.AutoFilter(field, first)


def _replace_filter(ws: Any, old: _FilterState, target: _FilterState) -> _FilterChange:
    area = _filter_area(ws, target)
    try:
        _set_filter(ws, target, area)
        after = _filter_state(ws, expected_address=target.address or old.address)
        if after != target:
            raise _ExcelError("Excel이 필터를 다르게 적용했습니다.")
        return _FilterChange(old, after)
    except Exception:
        try:
            # Partial writes may leave a filter Excel cannot describe.
            current = None
            with suppress(Exception):
                current = _filter_state(ws, expected_address=old.address or target.address)
            if current != old:
                _set_filter(ws, old, _filter_area(ws, old))
                if _filter_state(ws, expected_address=old.address or target.address) != old:
                    raise _ExcelError()
        except Exception:
            raise _ExcelError("필터 복구를 확인하지 못했습니다. Excel에서 확인하세요.") from None
    raise _ExcelError("필터를 변경하지 못했습니다. 이전 조건을 유지했습니다.")


def _fingerprint(shape: Any) -> tuple[object, ...]:
    chart = shape.Chart
    series = chart.SeriesCollection()
    if series.Count != 1:
        raise _ExcelError("차트 계열이 변경됐습니다.")
    return (
        shape.Name,
        shape.Left,
        shape.Top,
        shape.Width,
        shape.Height,
        chart.ChartType,
        chart.ChartStyle,
        chart.HasTitle,
        chart.ChartTitle.Text if chart.HasTitle else None,
        chart.HasLegend,
        series.Item(1).Formula,
    )


def _guard[**P, T](method: Callable[P, T]) -> Callable[P, T]:
    @wraps(method)
    def guarded(*args: P.args, **kwargs: P.kwargs) -> T:
        try:
            return method(*args, **kwargs)
        except _ExcelError:
            raise
        except Exception:
            # COM errors may contain workbook paths, formulas or cell contents.
            pass
        raise _ExcelError("Excel에 연결할 수 없거나 작업을 완료하지 못했습니다.")

    return guarded


@_guard
def _read_block(used: Any, start: int, end: int, width: int, first: int = 0) -> list[list[object]]:
    # Both endpoints are relative to the source range, which may start below A1.
    block = used.Worksheet.Range(
        used.Cells.Item(start + 1, first + 1), used.Cells.Item(end, first + width)
    )
    rows = _matrix(block.Value2)
    if len(rows) != end - start or any(len(row) != width for row in rows):
        raise _ExcelError("사용 범위의 셀을 모두 읽을 수 없습니다.")
    return rows


def _read_blocks(
    used: Any, start: int, height: int, width: int, cancelled: Event | None
) -> Iterable[list[object]]:
    step = _BLOCK_CELLS // width
    for index in range(start, height, step):
        if cancelled and cancelled.is_set():
            raise _ExcelError("Excel 조회를 취소했습니다.")
        yield from _read_block(used, index, min(index + step, height), width)


def _read_columns(
    used: Any,
    start: int,
    height: int,
    width: int,
    indices: list[int],
    skip_empty: bool = False,
    cancelled: Event | None = None,
) -> Iterable[list[object]]:
    """Join disjoint ranges by row before deciding whether a record is empty."""
    spans: list[tuple[int, int]] = []
    for i in indices:
        if spans and spans[-1][1] == i:
            spans[-1] = (spans[-1][0], i + 1)
        else:
            spans.append((i, i + 1))
    step = _BLOCK_CELLS // len(indices)
    check_start = 0
    check: list[list[object]] = []
    for index in range(start, height, step):
        end = min(index + step, height)
        rows: list[list[object]] = []
        for first, stop in spans:
            if cancelled and cancelled.is_set():
                raise _ExcelError("Excel 조회를 취소했습니다.")
            part = _read_block(used, index, end, stop - first, first)
            if not rows:
                rows = part
                continue
            for row, cells in zip(rows, part, strict=True):
                row.extend(cells)
        for n, row in enumerate(rows, index):
            if all(cell is None for cell in row):
                if skip_empty:
                    continue
                # Only a blank projection needs the other columns to decide row membership.
                if n >= check_start + len(check):
                    if cancelled and cancelled.is_set():
                        raise _ExcelError("Excel 조회를 취소했습니다.")
                    check_start = n
                    check = _read_block(used, n, min(n + _BLOCK_CELLS // width, height), width)
                if all(cell is None for cell in check[n - check_start]):
                    continue
            yield row


class _Windows:
    def __init__(self) -> None:
        import pythoncom  # pyright: ignore[reportMissingImports]
        import win32gui  # pyright: ignore[reportMissingImports]
        from win32com.client import Dispatch  # pyright: ignore[reportMissingImports]

        self.gui = win32gui
        self.com = pythoncom
        self.dispatch = Dispatch
        self.com.CoInitializeEx(self.com.COINIT_APARTMENTTHREADED)

    def close(self) -> None:
        self.com.CoUninitialize()

    def identity(self, obj: Any) -> Any:
        return obj._oleobj_.QueryInterface(self.com.IID_IUnknown)

    def applications(self) -> Iterable[Any]:
        # Each Excel instance can expose multiple SDI frames. Request the native
        # object model of its EXCEL7 child without launching or activating Excel.
        import ctypes

        frames: list[int] = []
        self.gui.EnumWindows(lambda hwnd, out: out.append(hwnd), frames)
        for frame in frames:
            with suppress(Exception):  # windows can disappear during enumeration
                if self.gui.GetClassName(frame) != "XLMAIN":
                    continue
                children: list[int] = []
                self.gui.EnumChildWindows(frame, lambda hwnd, out: out.append(hwnd), children)
                for hwnd in children:
                    if self.gui.GetClassName(hwnd) != "EXCEL7":
                        continue
                    result = ctypes.c_size_t()
                    # WM_GETOBJECT, OBJID_NATIVEOM, SMTO_ABORTIFHUNG
                    if (
                        ctypes.windll.user32.SendMessageTimeoutW(
                            ctypes.c_void_p(hwnd),
                            0x003D,
                            ctypes.c_size_t(0),
                            ctypes.c_ssize_t(-16),
                            2,
                            1000,
                            ctypes.byref(result),
                        )
                        and result.value
                    ):
                        native = self.com.ObjectFromLresult(result.value, self.com.IID_IDispatch, 0)
                        yield self.dispatch(native).Application
                        break


class ExcelCom:
    @_guard
    def __init__(self) -> None:
        self._books: dict[str, Any] = {}
        self._catalog: dict[str, dict[str, object]] = {}
        self._windows = _Windows()

    def _visible_books(self) -> Iterable[tuple[Any, Any]]:
        seen: list[Any] = []
        for app in self._windows.applications():
            identity = self._windows.identity(app)
            if identity in seen:
                continue
            seen.append(identity)
            for book in app.Workbooks:
                for window in book.Windows:
                    if window.Visible:
                        yield book, window
                        break

    @_guard
    def books(self) -> list[dict[str, str]]:
        current: dict[str, Any] = {}
        entries: list[dict[str, str]] = []
        visible = [(book.Name, book, win) for book, win in self._visible_books()]
        counts = Counter(name.casefold() for name, _, _ in visible)
        for name, book, win in visible:
            key = self._windows.identity(book)
            token = next((k for k, v in self._books.items() if v == key), None)
            token = token or uuid4().hex
            current[token] = key
            if counts[name.casefold()] > 1:
                name = f"{name} (창 {win.Hwnd})"
            entries.append({"id": token, "name": name})
        self._catalog = {k: v for k, v in self._catalog.items() if k in current}
        self._books = current
        return entries

    def _book(self, book_id: str) -> Any:
        key = self._books.get(book_id)
        if key is not None:
            for book, _ in self._visible_books():
                if self._windows.identity(book) == key:
                    return book
            self._catalog.pop(book_id, None)
            del self._books[book_id]
        raise _ExcelError("열린 통합 문서를 다시 선택하세요.")

    @_guard
    def sheets(self, book_id: str) -> list[str]:
        catalog = {ws.Name: self._windows.identity(ws) for ws in self._visible_sheets(book_id)}
        self._catalog[book_id] = catalog
        return list(catalog)

    def _visible_sheets(self, book_id: str) -> Iterable[Any]:
        for ws in self._book(book_id).Worksheets:
            # xlSheetVeryHidden is 2, so a truthiness check would expose it.
            if ws.Visible == _XL_SHEET_VISIBLE:
                yield ws

    def _sheet(self, book_id: str, sheet: str) -> Any:
        return self._lookup(self._book(book_id).Worksheets, book_id, sheet)

    def _lookup(self, sheets: Any, book_id: str, sheet: str) -> Any:
        # Index by name on Excel. Always check exact spelling and visibility.
        candidates = (sheets.Item(sheet),) if hasattr(sheets, "Item") else sheets
        for ws in candidates:
            if ws.Name != sheet or ws.Visible != _XL_SHEET_VISIBLE:
                continue
            previous = self._catalog.get(book_id, {}).get(sheet)
            if previous is not None and previous != self._windows.identity(ws):
                raise _ExcelError("시트가 교체됐습니다. 문서 목록을 새로 고치세요.")
            return ws
        raise _ExcelError("시트를 찾을 수 없습니다.")

    @_guard
    def sheet_identities(self, book_id: str, names: list[str], cancelled: Event) -> list[object]:
        sheets = self._book(book_id).Worksheets
        identities: list[object] = []
        for name in names:
            if cancelled.is_set():
                raise _ExcelError("Excel 조회를 취소했습니다.")
            identities.append(self._windows.identity(self._lookup(sheets, book_id, name)))
        return identities

    @_guard
    def sheet_identity(self, book_id: str, sheet: str) -> object:
        return self._windows.identity(self._sheet(book_id, sheet))

    def _target(self, book_id: str, sheet: str, expected_sheet: object) -> Any:
        ws = self._sheet(book_id, sheet)
        if self._windows.identity(ws) != expected_sheet:
            raise _ExcelError("시트가 변경됐습니다. 다시 요청하세요.")
        return ws

    @_guard
    def selection(self, book_id: str, header_index: int) -> tuple[str, object, ExcelLayout]:
        book = self._book(book_id)
        windows = [window for window in book.Windows if window.Visible]
        if len(windows) > 1:
            active = book.Application.ActiveWindow
            windows = [w for w in windows if active is not None and w.Hwnd == active.Hwnd]
        if len(windows) != 1:
            raise _ExcelError("Excel에서 사용할 통합 문서 창을 활성화하세요.")
        # RangeSelection can silently return a previous selection when a shape is selected.
        try:
            area = windows[0].Selection
            count = area.Areas.Count
            ws = area.Worksheet
        except Exception:
            raise _ExcelError("Excel에서 워크시트의 셀 범위를 선택하세요.") from None
        if count != 1:
            raise _ExcelError("Excel에서 연속된 셀 범위 하나만 선택하세요.")
        sheet = ws.Name
        identity = self._windows.identity(ws)
        self._target(book_id, sheet, identity)
        if not 0 <= header_index <= area.Rows.Count:
            raise _ExcelError("헤더 행이 선택 범위를 벗어났습니다. 범위 안의 순서를 입력하세요.")
        row = area.Row + header_index - 1 if header_index else 0
        return sheet, identity, _layout(area, row, selected=True).layout

    @_guard
    def headers(
        self,
        book_id: str,
        sheet: str,
        *,
        header_row: int | None = None,
        selection: str | None = None,
        header_index: int | None = None,
    ) -> ExcelLayout:
        used = _source_range(self._sheet(book_id, sheet), selection)
        if header_index is not None:
            if header_row is not None or not 0 <= header_index <= used.Rows.Count:
                raise _ExcelError("헤더 행이 범위를 벗어났습니다.")
            header_row = used.Row + header_index - 1 if header_index else 0
        return _layout(used, header_row, selected=selection is not None).layout

    @_guard
    def read(
        self,
        book_id: str,
        sheet: str,
        *,
        header_row: int | None = None,
        selection: str | None = None,
        restricted: bool = False,
        cancelled: Event | None = None,
    ) -> ExcelGrid:
        used = _source_range(self._sheet(book_id, sheet), selection)
        return _layout(
            used,
            header_row,
            selected=selection is not None,
            read_data=True,
            restricted=restricted,
            cancelled=cancelled,
        )

    @_guard
    def filter(
        self,
        book_id: str,
        sheet: str,
        criteria: dict[int, str],
        *,
        expected_sheet: object,
        expected_layout: ExcelLayout,
    ) -> object:
        ws = self._target(book_id, sheet, expected_sheet)
        _check_writable(ws)
        if not expected_layout.header_row:
            raise _ExcelError("헤더가 없는 범위에는 필터를 적용할 수 없습니다.")
        width = len(expected_layout.headers)
        if width > MAX_FILTER_COLUMNS:
            raise _ExcelError(f"Excel 필터 변경은 최대 {MAX_FILTER_COLUMNS}열까지 지원합니다.")
        if any(not 1 <= field <= width for field in criteria):
            raise _ExcelError("필터 열이 범위를 벗어났습니다.")
        used = _verified_range(ws, expected_layout)
        if expected_layout.header_row != expected_layout.top:
            used = ws.Range(
                ws.Cells.Item(expected_layout.header_row, expected_layout.left),
                ws.Cells.Item(expected_layout.bottom, expected_layout.left + width - 1),
            )
        if expected_layout.selection and expected_layout.header_row == expected_layout.bottom:
            raise _ExcelError("필터를 적용하려면 헤더 아래 데이터 행을 선택하세요.")
        before = _filter_state(
            ws, expected_address=used.Address if expected_layout.selection else None
        )
        if criteria:
            target = _FilterState(
                used.Address,
                used.Rows.Item(1).Value2,
                tuple(
                    (field, _criterion(value), 0, None) for field, value in sorted(criteria.items())
                ),
            )
        else:
            target = _FilterState(before.address, before.headers, ())
        if before == target:
            raise _ExcelError("변경할 필터가 없습니다.")
        return _replace_filter(ws, before, target)

    @_guard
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
    ) -> object:
        types = {"bar": 51, "line": 4}  # xlColumnClustered, xlLine
        if (
            kind not in types
            or not labels
            or len(labels) != len(values)
            or not all(math.isfinite(v) for v in values)
        ):
            raise _ExcelError("차트 데이터를 확인하세요.")
        ws = self._target(book_id, sheet, expected_sheet)
        used = _verified_range(ws, expected_layout)
        _check_writable(ws)
        try:
            shape = ws.ChartObjects().Add(used.Left + used.Width + 12, used.Top, 480, 300)
        except Exception:
            raise _ExcelError("차트 생성 여부를 Excel에서 확인하세요.") from None
        try:
            chart = shape.Chart
            chart.ChartType = types[kind]
            series = chart.SeriesCollection()
            for index in range(series.Count, 0, -1):
                series.Item(index).Delete()
            item = series.NewSeries()
            # Literal SAFEARRAYs only. Never construct a formula or write cells.
            item.Values = tuple(values)
            item.XValues = tuple(labels)
            chart.HasLegend = False
            return _ChartChange(self._windows.identity(chart), _fingerprint(shape))
        except Exception:
            try:
                _check_writable(ws)
                shape.Delete()
            except Exception:
                raise _ExcelError(
                    "차트 생성 중 오류가 발생했습니다. Excel에서 확인하세요."
                ) from None
        raise _ExcelError("Excel 차트를 만들지 못해 추가한 차트를 제거했습니다.")

    @_guard
    def undo(self, book_id: str, sheet: str, change: object, *, expected_sheet: object) -> None:
        ws = self._target(book_id, sheet, expected_sheet)
        _check_writable(ws)
        if isinstance(change, _FilterChange):
            if _filter_state(ws, expected_address=change.after.address) != change.after:
                raise _ExcelError("필터가 변경돼 되돌릴 수 없습니다.")
            _replace_filter(ws, change.after, change.before)
            return
        if isinstance(change, _ChartChange):
            for shape in ws.ChartObjects():
                if self._windows.identity(shape.Chart) == change.identity:
                    if _fingerprint(shape) != change.fingerprint:
                        raise _ExcelError("차트가 변경돼 되돌릴 수 없습니다.")
                    _check_writable(ws)
                    try:
                        shape.Delete()
                    except Exception:
                        raise _ExcelError("차트 삭제 여부를 Excel에서 확인하세요.") from None
                    return
        raise _ExcelError("되돌릴 대상을 찾을 수 없습니다.")

    @_guard
    def close(self) -> None:
        self._catalog.clear()
        self._books.clear()
        self._windows.close()
