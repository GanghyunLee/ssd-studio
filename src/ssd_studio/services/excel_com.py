"""Excel automation confined to the lifetime of one STA worker."""

import math
from collections import Counter
from collections.abc import Callable, Iterable
from contextlib import suppress
from dataclasses import dataclass
from functools import wraps
from typing import Any
from uuid import uuid4

_XL_SHEET_VISIBLE = -1


class _ExcelError(RuntimeError):
    pass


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


def _filter_state(ws: Any) -> _FilterState:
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
    count = auto.Filters.Count
    if count != area.Columns.Count or not 1 <= count <= 256 or area.Areas.Count != 1:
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
    return _FilterState(area.Address, area.Rows.Item(1).Value2, tuple(criteria))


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
        after = _filter_state(ws)
        if after != target:
            raise _ExcelError("Excel이 필터를 다르게 적용했습니다.")
        return _FilterChange(old, after)
    except Exception:
        try:
            # Partial writes may leave a filter Excel cannot describe.
            current = None
            with suppress(Exception):
                current = _filter_state(ws)
            if current != old:
                _set_filter(ws, old, _filter_area(ws, old))
                if _filter_state(ws) != old:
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
        self._books = current
        return entries

    def _book(self, book_id: str) -> Any:
        key = self._books.get(book_id)
        if key is not None:
            for book, _ in self._visible_books():
                if self._windows.identity(book) == key:
                    return book
            del self._books[book_id]
        raise _ExcelError("열린 통합 문서를 다시 선택하세요.")

    @_guard
    def sheets(self, book_id: str) -> list[str]:
        return [ws.Name for ws in self._visible_sheets(book_id)]

    def _visible_sheets(self, book_id: str) -> Iterable[Any]:
        for ws in self._book(book_id).Worksheets:
            # xlSheetVeryHidden is 2, so a truthiness check would expose it.
            if ws.Visible == _XL_SHEET_VISIBLE:
                yield ws

    def _sheet(self, book_id: str, sheet: str) -> Any:
        for ws in self._visible_sheets(book_id):
            if ws.Name == sheet:
                return ws
        raise _ExcelError("시트를 찾을 수 없습니다.")

    @_guard
    def sheet_identity(self, book_id: str, sheet: str) -> object:
        return self._windows.identity(self._sheet(book_id, sheet))

    def _target(self, book_id: str, sheet: str, expected_sheet: object) -> Any:
        ws = self._sheet(book_id, sheet)
        if self._windows.identity(ws) != expected_sheet:
            raise _ExcelError("시트가 변경됐습니다. 다시 요청하세요.")
        return ws

    @_guard
    def headers(self, book_id: str, sheet: str) -> list[object]:
        first = self._sheet(book_id, sheet).UsedRange.Rows.Item(1)
        data = first.Value2
        return list(data[0]) if isinstance(data, tuple) else [data]

    @_guard
    def read(self, book_id: str, sheet: str) -> list[list[object]]:
        used = self._sheet(book_id, sheet).UsedRange
        if used.Rows.Count * used.Columns.Count > 100_000:
            raise _ExcelError("조회 범위는 헤더 포함 10만 셀 이하여야 합니다.")
        data = used.Value2
        return [list(row) for row in data] if isinstance(data, tuple) else [[data]]

    @_guard
    def filter(
        self, book_id: str, sheet: str, criteria: dict[int, str], *, expected_sheet: object
    ) -> object:
        ws = self._target(book_id, sheet, expected_sheet)
        _check_writable(ws)
        used = ws.UsedRange
        width = used.Columns.Count
        if width > 256 or any(not 1 <= field <= width for field in criteria):
            raise _ExcelError("필터 열이 범위를 벗어났습니다.")
        before = _filter_state(ws)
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
        used = ws.UsedRange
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
            if _filter_state(ws) != change.after:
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
        self._books.clear()
        self._windows.close()
