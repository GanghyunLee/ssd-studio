"""Excel automation confined to the lifetime of one STA worker."""

import math
from collections import Counter
from collections.abc import Callable, Iterable
from contextlib import suppress
from functools import wraps
from typing import Any
from uuid import uuid4

_XL_SHEET_VISIBLE = -1


class _ExcelError(RuntimeError):
    pass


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
    ) -> None:
        ws = self._target(book_id, sheet, expected_sheet)
        used = ws.UsedRange
        width = used.Columns.Count
        if any(not 1 <= field <= width for field in criteria):
            raise _ExcelError("필터 열이 범위를 벗어났습니다.")
        if ws.FilterMode:
            ws.ShowAllData()
        if criteria and ws.AutoFilterMode:
            ws.AutoFilterMode = False
        for field, criterion in criteria.items():
            used.AutoFilter(field, criterion)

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
    ) -> None:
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
        shape = ws.ChartObjects().Add(used.Left + used.Width + 12, used.Top, 480, 300)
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
        except Exception:
            with suppress(Exception):
                shape.Delete()
            raise

    @_guard
    def close(self) -> None:
        self._books.clear()
        self._windows.close()
