import asyncio
import ctypes
import sys
import threading
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, Mock, PropertyMock

import pytest

from ssd_studio.errors import ConflictError, InvalidRequestError, UnavailableError
from ssd_studio.services import excel_com
from ssd_studio.services.excel import Condition, ExcelPlan, ExcelService
from ssd_studio.services.excel_columns import MAX_COLUMN, column_letter, column_number
from ssd_studio.services.excel_com import ExcelGrid, ExcelLayout
from ssd_studio.services.excel_scope import SheetPick

LAYOUT = ExcelLayout(1, 1, 10, 1, ("Name", "Price"))


def test_native_window_discovery_and_sta(monkeypatch: pytest.MonkeyPatch) -> None:
    com, gui, client, dll = Mock(), Mock(), Mock(), Mock()
    for name, module in {
        "pythoncom": com,
        "win32gui": gui,
        "win32com": SimpleNamespace(client=client),
        "win32com.client": client,
    }.items():
        monkeypatch.setitem(sys.modules, name, module)
    monkeypatch.setattr(ctypes, "windll", dll, raising=False)
    gui.EnumWindows.side_effect = lambda fn, out: [fn(i, out) for i in (1, 2, 3)]
    gui.EnumChildWindows.side_effect = lambda h, fn, out: fn(h + 10, out)
    gui.GetClassName.side_effect = {
        1: "Other",
        2: "XLMAIN",
        3: "XLMAIN",
        12: "EXCEL7",
        13: "EXCEL7",
    }.__getitem__

    def respond(hwnd: Any, *args: Any) -> int:
        if hwnd.value == 12:  # first instance is unresponsive
            return 0
        args[-1]._obj.value = 42
        return 1

    dll.user32.SendMessageTimeoutW.side_effect = respond
    runtime = excel_com._Windows()
    com.CoInitializeEx.assert_called_once_with(com.COINIT_APARTMENTTHREADED)
    assert list(runtime.applications()) == [client.Dispatch.return_value.Application]
    com.ObjectFromLresult.assert_called_once_with(42, com.IID_IDispatch, 0)
    client.Dispatch.assert_called_once_with(com.ObjectFromLresult.return_value)
    runtime.close()
    com.CoUninitialize.assert_called_once_with()


@pytest.fixture
def windows(monkeypatch: pytest.MonkeyPatch) -> Mock:
    runtime = Mock()
    runtime.identity.side_effect = lambda obj: obj.key
    runtime.applications.return_value = []
    monkeypatch.setattr(excel_com, "_Windows", lambda: runtime)
    return runtime


def workbook(*sheets: object) -> SimpleNamespace:
    window = SimpleNamespace(Visible=True, Hwnd=101)
    return SimpleNamespace(key=object(), Name="Book1", Worksheets=sheets, Windows=[window])


def test_distinct_instances_and_closed_workbook(windows: Mock) -> None:
    a = SimpleNamespace(
        key=object(), Workbooks=[workbook(SimpleNamespace(Name="First", Visible=-1, key=object()))]
    )
    b = SimpleNamespace(
        key=object(), Workbooks=[workbook(SimpleNamespace(Name="Second", Visible=-1))]
    )
    b.Workbooks[0].Windows[0].Hwnd = 102
    hidden = workbook()
    hidden.Name = "PERSONAL.XLSB"
    hidden.Windows[0].Visible = False
    b.Workbooks.append(hidden)
    windows.applications.return_value = [a, b, a]
    client = excel_com.ExcelCom()
    first, second = client.books()
    assert first["name"] == "Book1 (창 101)"
    assert second["name"] == "Book1 (창 102)"
    assert first["id"] != second["id"]
    windows.applications.return_value = [b, a]
    # A different automation wrapper around the same IUnknown.
    a.Workbooks[0] = SimpleNamespace(**vars(a.Workbooks[0]))
    assert client.books() == [second, first]
    assert client.sheets(first["id"]) == ["First"]
    a.Workbooks[0] = workbook(SimpleNamespace(Name="First"))
    with pytest.raises(RuntimeError, match="다시 선택"):
        client.sheets(first["id"])
    assert first not in client.books()
    b.Workbooks[0].Windows[0].Visible = False
    with pytest.raises(RuntimeError, match="다시 선택"):
        client.sheets(second["id"])
    assert client.books()[0]["name"] == "Book1"
    client.close()
    windows.close.assert_called_once_with()


def setup_sheet(windows: Mock, ws: Mock) -> tuple[excel_com.ExcelCom, str]:
    ws.Name = "Data"
    ws.Visible = -1
    ws.key = object()
    ws.Parent = Mock(ReadOnly=False, AutoSaveOn=False)
    windows.applications.return_value = [SimpleNamespace(key=object(), Workbooks=[workbook(ws)])]
    client = excel_com.ExcelCom()
    return client, client.books()[0]["id"]


@pytest.mark.parametrize("visibility", [0, 2])
def test_hidden_sheets_cannot_be_read_or_modified(windows: Mock, visibility: int) -> None:
    ws = Mock()
    client, key = setup_sheet(windows, ws)
    original = client.sheet_identity(key, "Data")
    ws.Visible = visibility
    assert client.sheets(key) == []
    with pytest.raises(RuntimeError, match="시트를 찾을"):
        client.headers(key, "Data")
    with pytest.raises(RuntimeError, match="시트를 찾을"):
        client.filter(key, "Data", {}, expected_layout=LAYOUT, expected_sheet=original)
    ws.ShowAllData.assert_not_called()


def test_same_name_replacement_rejected_before_any_changes(windows: Mock) -> None:
    client, key = setup_sheet(windows, Mock())
    original = client.sheet_identity(key, "Data")
    replacement = Mock(Name="Data", Visible=-1, key=object())
    windows.applications.return_value[0].Workbooks[0].Worksheets = [replacement]
    with pytest.raises(RuntimeError, match="시트가 변경"):
        client.filter(key, "Data", {1: "=a"}, expected_layout=LAYOUT, expected_sheet=original)
    with pytest.raises(RuntimeError, match="시트가 변경"):
        client.insert(
            key, "Data", "bar", ["a"], [1], expected_layout=LAYOUT, expected_sheet=original
        )
    replacement.ShowAllData.assert_not_called()
    replacement.ChartObjects.assert_not_called()


def test_header_only_and_large_reads_in_blocks(windows: Mock) -> None:
    ws = Mock()
    client, key = setup_sheet(windows, ws)
    used = ws.UsedRange
    used.Row, used.Column, used.Areas.Count = 1, 1, 1
    used.Rows.Count = 50002
    used.Columns.Count = 2
    used.Rows.Item.return_value.Value2 = (("Year", "Price"),)
    del used.Value2
    assert client.headers(key, "Data") == ExcelLayout(1, 1, 50002, 1, ("Year", "Price"))
    used.Rows.Item.assert_called_once_with(1)
    used.Cells.Item.side_effect = lambda row, col: (row, col)
    used.Worksheet.Range.side_effect = [
        Mock(Value2=((2025, 1),) * 50000),
        Mock(Value2=((2026, 2),)),
    ]
    rows = list(client.read(key, "Data").rows)
    assert len(rows) == 50001 and rows[-1] == [2026, 2]
    assert [c.args for c in used.Worksheet.Range.call_args_list] == [
        ((2, 1), (50001, 2)),
        ((50002, 1), (50002, 2)),
    ]
    used.Worksheet.Range.side_effect = RuntimeError("confidential cell")
    with pytest.raises(RuntimeError, match="Excel에 연결") as error:
        list(client.read(key, "Data").rows)
    assert "confidential" not in str(error.value)
    used.Rows.Count = 50000
    used.Value2 = (("Year", "Price"),) + ((2025, 1),) * 49999
    assert len(list(client.read(key, "Data").rows)) == 49999
    used.Rows.Count = used.Columns.Count = 1
    used.Rows.Item.return_value.Value2 = used.Value2 = "Title"
    assert client.headers(key, "Data") == ExcelLayout(1, 1, 1, 1, ("Title",))
    assert client.read(key, "Data").rows == []


async def test_large_query_by_c_address_reads_only_c_and_pages_the_tail(
    windows: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SSD_STUDIO_EXCEL_AUTOMATION", "1")
    monkeypatch.setenv("SSD_STUDIO_EXCEL_EXPORT", "1")
    ws = Mock()
    client, key = setup_sheet(windows, ws)
    used = ws.UsedRange
    used.Row, used.Column, used.Areas.Count = 4, 2, 1
    used.Rows.Count, used.Columns.Count = 100_002, 1_000
    used.Rows.Item.return_value.Value2 = (tuple(f"Col{i}" for i in range(1_000)),)
    del used.Value2
    used.Cells.Item.side_effect = lambda row, col: (row, col)
    used.Worksheet.Range.side_effect = [
        Mock(Value2=((5,),) * 100_000),
        Mock(Value2=42),
    ]
    service = ExcelService(lambda: client)
    plan = ExcelPlan.model_validate(
        {"action": "query", "sheet": "Data", "columns": [{"address": "C"}]}
    )
    try:
        result = await service.plan(key, plan)
        assert result.total == 100_001 and result.columns == ["Col1"]
        assert result.column_addresses == ["C"] and len(result.rows) == 500
        assert (await service.result(result.id, offset=100_000)).rows == [[42]]
        assert [c.args for c in used.Worksheet.Range.call_args_list] == [
            ((2, 2), (100_001, 2)),
            ((100_002, 2), (100_002, 2)),
        ]
    finally:
        await service.aclose()


def test_partial_read_preserves_blank_cells_but_skips_blank_records() -> None:
    used = Mock()
    used.Worksheet.Range.side_effect = [
        Mock(Value2=((1,), (None,), (None,), (2,))),
        Mock(Value2=((None, None), ("record", None), ("last", 2))),
    ]
    assert list(excel_com._read_columns(used, 1, 5, 2, [1])) == [[1], [None], [2]]
    assert used.Worksheet.Range.call_count == 2


async def test_cancelled_read_stops_before_next_com_block(windows: Mock) -> None:
    ws = Mock()
    client, key = setup_sheet(windows, ws)
    used = ws.UsedRange
    used.Row, used.Column, used.Areas.Count = 1, 1, 1
    used.Rows.Count, used.Columns.Count = 100_002, 2
    used.Rows.Item.return_value.Value2 = (("A", "B"),)
    reading, release = threading.Event(), threading.Event()

    def first_block(*args: object) -> Mock:
        reading.set()
        release.wait(5)
        return Mock(Value2=((None,),) * 100_000)

    used.Worksheet.Range.side_effect = first_block
    service = ExcelService(lambda: client)
    try:
        plan = ExcelPlan(action="query", sheet="Data", range="A")
        task = asyncio.create_task(service.plan(key, plan))
        assert await asyncio.to_thread(reading.wait, 5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    finally:
        release.set()
        await service.aclose()
    used.Worksheet.Range.assert_called_once()


def _grid(*data: tuple[object, ...]) -> Mock:
    ws = Mock()
    used = ws.UsedRange
    used.Row, used.Column = 4, 3
    used.Areas.Count = 1
    used.Rows.Count, used.Columns.Count = len(data), len(data[0])
    used.Value2 = data
    used.Rows.Item.side_effect = lambda i: SimpleNamespace(Value2=(data[i - 1],))
    used.Cells.Item.return_value.MergeCells = False
    return ws


def _mock_selection_blocks(ws: Mock, area: Mock, address: str, allowed: set[int]) -> None:
    area.Cells.Item.side_effect = lambda row, col: (row, col)

    def block(first: str | tuple[int, int], last: tuple[int, int] | None = None) -> object:
        if isinstance(first, str):
            assert first == address and last is None
            return area
        assert last is not None
        assert set(range(first[1], last[1] + 1)) <= allowed
        return SimpleNamespace(
            Value2=tuple(row[first[1] - 1 : last[1]] for row in area.Value2[first[0] - 1 : last[0]])
        )

    ws.Range.side_effect = block


def test_column_letters_round_trip_across_entire_worksheet() -> None:
    assert [column_letter(i) for i in (1, 26, 27, 702, 703, MAX_COLUMN)] == [
        "A",
        "Z",
        "AA",
        "ZZ",
        "AAA",
        "XFD",
    ]
    for index in range(1, MAX_COLUMN + 1):
        assert column_number(column_letter(index)) == index


@pytest.mark.parametrize("index", [0, 1, 2])
async def test_selection_pins_only_the_rectangle_and_uses_relative_headers(
    windows: Mock, index: int
) -> None:
    ws = _grid(("Other", "Secret"), ("outside", 99))
    client, key = setup_sheet(windows, ws)
    window = windows.applications.return_value[0].Workbooks[0].Windows[0]
    data = (("Title", None, None), ("Name", "Value", None), ("X", 10, None))
    area = _grid(*data).UsedRange
    area.Worksheet = ws
    window.Selection = area
    _mock_selection_blocks(ws, area, "C4:E6", {2})
    service = ExcelService(lambda: client)
    try:
        header = await service.selection(key, index)
        assert header.selection == "C4:E6" and header.sheet == "Data"
        assert header.header_row == (3 + index if index else 0)
        assert header.rows == [
            [value or "", address]
            for address, value in zip("CDE", data[index - 1] if index else ("",) * 3, strict=True)
        ]
        if not index:
            area.Rows.Item.assert_not_called()
        else:
            area.Rows.Item.assert_called_once_with(index)
        window.Selection = ws.UsedRange
        area.Value2 = (*data[:2], ("Y", 20, None))
        sheets = await service.plan(key, ExcelPlan(action="sheets"), header_id=header.id)
        assert sheets.rows == [["Data"]] and sheets.selection == "C4:E6"
        query = ExcelPlan(action="query", sheet="Data")
        result = await service.plan(key, query, header_id=header.id)
        assert result.rows == [list(row) for row in area.Value2[index:]]
        assert result.column_addresses == ["C", "D", "E"]
        assert result.selection == "C4:E6"
        scoped = await service.plan(key, query, header_id=header.id, column_scope=["D"])
        assert scoped.rows == ([["Value"], [20]] if index < 2 else [[20]])
        with pytest.raises(InvalidRequestError):
            await service.plan(key, query, header_id=header.id, column_scope=["B"])
        ws.UsedRange.Rows.Item.assert_not_called()
        if index:
            area.Rows.Item.side_effect = lambda _: SimpleNamespace(Value2=(("Changed", "V", None),))
            with pytest.raises(ConflictError, match="변경"):
                await service.plan(key, query, header_id=header.id)
        else:
            with pytest.raises(InvalidRequestError, match="헤더가 없는"):
                await service.plan(
                    key, ExcelPlan(action="clear_filter", sheet="Data"), header_id=header.id
                )
    finally:
        await service.aclose()


async def test_selection_ending_at_header_rejects_filter_previews(windows: Mock) -> None:
    ws = _grid(("Title", None), ("Name", "Price"))
    client, key = setup_sheet(windows, ws)
    ws.UsedRange.Worksheet = ws
    windows.applications.return_value[0].Workbooks[0].Windows[0].Selection = ws.UsedRange
    service = ExcelService(lambda: client)
    try:
        header = await service.selection(key, 2)
        for plan in (
            ExcelPlan(action="clear_filter", sheet="Data"),
            ExcelPlan(
                action="filter", sheet="Data", conditions=[Condition(address="D", op="gt", value=0)]
            ),
        ):
            with pytest.raises(InvalidRequestError, match="헤더 아래"):
                await service.plan(key, plan, header_id=header.id)
        ws.Range.assert_not_called()
    finally:
        await service.aclose()


def test_selection_requires_one_visible_sheet_range_in_the_chosen_book(windows: Mock) -> None:
    ws = _grid(("A", "B"), ("x", 1))
    client, key = setup_sheet(windows, ws)
    book = windows.applications.return_value[0].Workbooks[0]
    window = book.Windows[0]
    window.Selection = object()
    with pytest.raises(RuntimeError, match="셀 범위"):
        client.selection(key, 1)
    area = ws.UsedRange
    window.Selection = area
    area.Worksheet = ws
    area.Areas.Count = 2
    with pytest.raises(RuntimeError, match="연속"):
        client.selection(key, 1)
    area.Areas.Count = 1
    with pytest.raises(RuntimeError, match="벗어"):
        client.selection(key, 3)
    ws.Visible = 2
    with pytest.raises(RuntimeError, match="시트를 찾을"):
        client.selection(key, 1)
    ws.Visible = -1
    area.Worksheet = SimpleNamespace(Name="Data", key=object())
    with pytest.raises(RuntimeError, match="시트가 변경"):
        client.selection(key, 1)
    area.Worksheet = ws
    book.Windows.append(SimpleNamespace(Visible=True, Hwnd=202, Selection=object()))
    book.Application = SimpleNamespace(ActiveWindow=SimpleNamespace(Hwnd=303))
    with pytest.raises(RuntimeError, match="활성화"):
        client.selection(key, 1)
    area.Rows.Item.assert_not_called()
    book.Application.ActiveWindow = window
    assert client.selection(key, 1) == (
        "Data",
        ws.key,
        ExcelLayout(4, 3, 5, 4, ("A", "B"), "C4:D5"),
    )


@pytest.mark.parametrize("with_padding", [True, False])
async def test_model_aa_in_a_to_z_with_empty_first_row_and_column(
    windows: Mock, monkeypatch: pytest.MonkeyPatch, with_padding: bool
) -> None:
    # UsedRange may include formatted blanks at A1 or start at the real B2.
    headers = ("ID", None, "Model", *[f"Field {i}" for i in range(5, 28)])
    data: list[tuple[object, ...]] = [
        headers,
        (101, None, "AA", *range(5, 28)),
        (102, None, "AAB", *range(5, 28)),
    ]
    if with_padding:
        data = [(None,) * 27, *((None, *row) for row in data)]
    ws = _grid(*data)
    ws.UsedRange.Row = ws.UsedRange.Column = 1 if with_padding else 2
    client, key = setup_sheet(windows, ws)
    monkeypatch.setenv("SSD_STUDIO_EXCEL_AUTOMATION", "1")
    monkeypatch.setenv("SSD_STUDIO_EXCEL_EXPORT", "1")
    service = ExcelService(lambda: client)
    try:
        result = await service.plan(
            key,
            ExcelPlan(
                action="query",
                sheet="Data",
                range="A:Z",
                conditions=[Condition(column="Model", op="eq", value="AA")],
            ),
        )
        assert result.header_row == 2
        assert result.column_addresses == [chr(i) for i in range(ord("B"), ord("Z") + 1)]
        assert result.rows == [[101, None, "AA", *range(5, 27)]]
        assert result.columns == ["ID", "", "Model", *[f"Field {i}" for i in range(5, 27)]]
        ws.UsedRange.AutoFilter.assert_not_called()
    finally:
        await service.aclose()


@pytest.mark.parametrize("merged", [True, False])
def test_auto_header_preserves_positions_and_skips_title(windows: Mock, merged: bool) -> None:
    empty = (None, "  ", None)
    title = ("Sales", None, None)
    source = [empty, title] if merged else [empty, title, empty]
    ws = _grid(*source, (" Name ", None, "Name"), ("West", 1, 2))
    ws.UsedRange.Cells.Item.return_value.MergeCells = merged
    client, key = setup_sheet(windows, ws)
    header = 4 + len(source)
    layout = ExcelLayout(4, 3, header + 1, header, ("Name", "", "Name"))
    assert client.headers(key, "Data") == layout
    assert ws.UsedRange.Rows.Item.call_count == len(source) + 1
    assert client.read(key, "Data") == ExcelGrid(layout, [["West", 1, 2]])


def test_ambiguous_singleton_and_explicit_absolute_header(windows: Mock) -> None:
    ws = _grid(("Title", None), ("private", "values"), ("A", 1))
    client, key = setup_sheet(windows, ws)
    for operation in (client.headers, client.read):
        with pytest.raises(RuntimeError, match="header_row") as exc:
            operation(key, "Data")
        assert "private" not in str(exc.value)
        with pytest.raises(RuntimeError, match="벗어났습니다"):
            operation(key, "Data", header_row=2)
    ws.UsedRange.Rows.Item.reset_mock()
    assert client.headers(key, "Data", header_row=5).headers == ("private", "values")
    ws.UsedRange.Rows.Item.assert_called_once_with(2)
    assert client.read(key, "Data", header_row=5).rows == [["A", 1]]


def test_single_used_column_after_empty_column(windows: Mock) -> None:
    ws = _grid((None, "Value"), (None, 5))
    client, key = setup_sheet(windows, ws)
    assert client.headers(key, "Data") == ExcelLayout(4, 3, 5, 4, ("", "Value"))


def test_headerless_never_discloses_or_discards_first_row(windows: Mock) -> None:
    ws = _grid(("private", 42), ("next", 1))
    client, key = setup_sheet(windows, ws)
    layout = ExcelLayout(4, 3, 5, 0, ("", ""))
    assert client.headers(key, "Data", header_row=0) == layout
    ws.UsedRange.Rows.Item.assert_not_called()
    assert client.read(key, "Data", header_row=0) == ExcelGrid(
        layout, [["private", 42], ["next", 1]]
    )
    with pytest.raises(RuntimeError, match="header_row"):
        client.headers(key, "Data")
    with pytest.raises(RuntimeError, match="헤더가 없는"):
        client.filter(key, "Data", {1: "=x"}, expected_sheet=ws.key, expected_layout=layout)
    ws.UsedRange.AutoFilter.assert_not_called()


def test_auto_scan_limit_and_width_checked_before_read(windows: Mock) -> None:
    ws = _grid(*([(None, None)] * 32), ("Name", "Price"))
    client, key = setup_sheet(windows, ws)
    with pytest.raises(RuntimeError, match="header_row"):
        client.headers(key, "Data")
    assert ws.UsedRange.Rows.Item.call_count == 32
    assert client.headers(key, "Data", header_row=36).header_row == 36
    ws.UsedRange.Columns.Count = MAX_COLUMN - 1  # Starts at C, so the last column exceeds XFD.
    del ws.UsedRange.Value2
    with pytest.raises(RuntimeError, match="XFD"):
        client.read(key, "Data")


async def test_sparse_query_to_xfd_reads_only_needed_spans(windows: Mock) -> None:
    ws = Mock()
    client, key = setup_sheet(windows, ws)
    used = ws.UsedRange
    used.Row, used.Column, used.Areas.Count = 1, 1, 1
    used.Rows.Count, used.Columns.Count = 4, MAX_COLUMN
    used.Rows.Item.return_value.Value2 = (tuple(f"Col{i}" for i in range(MAX_COLUMN)),)
    del used.Value2
    used.Cells.Item.side_effect = lambda row, col: (row, col)
    used.Worksheet.Range.side_effect = [
        Mock(Value2=((1, "east"), (None, None), (None, None))),
        Mock(Value2=((7,), (None,), (11,))),
        Mock(Value2=(("OK",), (None,), ("OK",))),
    ]
    service = ExcelService(lambda: client)
    try:
        result = await service.plan(
            key,
            ExcelPlan(
                action="query",
                sheet="Data",
                range="D,A:B",
                any_of=[[Condition(address="XFD", op="eq", value="OK")]],
            ),
        )
        assert result.column_addresses == ["D", "A", "B"]
        assert result.rows == [[7, 1, "east"], [11, None, None]]
        assert [c.args for c in used.Worksheet.Range.call_args_list] == [
            ((2, 1), (4, 2)),
            ((2, 4), (4, 4)),
            ((2, MAX_COLUMN), (4, MAX_COLUMN)),
        ]
    finally:
        await service.aclose()


def filter_sheet() -> Mock:
    ws = Mock(AutoFilterMode=False)
    ws.ListObjects.Count = 0
    ws.AutoFilter.Filters.Count = 2
    items: dict[int, Mock] = {}
    ws.AutoFilter.Filters.Item.side_effect = lambda n: items.get(n, Mock(On=False))
    type(ws).FilterMode = PropertyMock(side_effect=lambda: ws.AutoFilterMode and bool(items))

    def area(address: str) -> Mock:
        result = Mock(Address=address, Row=1, Column=1)
        result.Rows.Count = 10
        result.Columns.Count = 2
        result.Areas.Count = 1
        result.Rows.Item.return_value.Value2 = (("Name", "Price"),)

        def apply(field: int = 0, first: str = "", op: int = 0, second: str = "") -> None:
            if not ws.AutoFilterMode:
                items.clear()
            ws.AutoFilterMode = True
            ws.AutoFilter.Range = result
            if field:
                items[field] = Mock(On=True, Operator=op, Criteria1=first, Criteria2=second)
            if first == "=fail":
                raise RuntimeError("private exception")

        result.AutoFilter.side_effect = apply
        return result

    ws.UsedRange = area("$A$1:$B$10")
    ws.Range.side_effect = {
        ws.UsedRange.Address: ws.UsedRange,
        "$A$1:$B$5": area("$A$1:$B$5"),
    }.__getitem__
    return ws


def test_read_filter_and_undo_at_column_limit(windows: Mock) -> None:
    ws = filter_sheet()
    area = ws.UsedRange
    headers = tuple(f"Field {i}" for i in range(1000))
    area.Address = "$A$1:$ALL$2"
    area.Rows.Count = 2
    area.Columns.Count = ws.AutoFilter.Filters.Count = 1000
    area.Rows.Item.return_value.Value2 = (headers,)
    area.Value2 = (headers, tuple(range(1000)))
    ws.Range.side_effect = {area.Address: area}.__getitem__
    client, key = setup_sheet(windows, ws)
    layout = client.headers(key, "Data")
    assert layout.headers == headers
    assert client.read(key, "Data") == ExcelGrid(layout, [list(range(1000))])
    change = client.filter(key, "Data", {1000: ">0"}, expected_sheet=ws.key, expected_layout=layout)
    area.AutoFilter.assert_called_once_with(1000, ">0")
    client.undo(key, "Data", change, expected_sheet=ws.key)
    assert not ws.AutoFilterMode


async def test_selection_filter_and_followup_chart_keep_the_initial_coordinates(
    windows: Mock,
) -> None:
    ws = filter_sheet()
    filtered = ws.UsedRange
    filtered.Address = "$C$5:$D$6"
    selected = _grid(("Title", None), ("Name", "Price"), ("X", 12)).UsedRange
    selected.Worksheet = ws
    selected.Left, selected.Width, selected.Top = 40, 120, 10
    ws.Cells.Item.side_effect = lambda r, c: (r, c)
    ws.Range.side_effect = lambda *args: {
        ("C4:D6",): selected,
        ((5, 3), (6, 4)): filtered,
        (filtered.Address,): filtered,
    }[args]
    series = ws.ChartObjects.return_value.Add.return_value.Chart.SeriesCollection.return_value
    type(series).Count = PropertyMock(side_effect=[0, 1])
    client, key = setup_sheet(windows, ws)
    window = windows.applications.return_value[0].Workbooks[0].Windows[0]
    window.Selection = selected
    service = ExcelService(lambda: client)
    try:
        header = await service.selection(key, 2)
        window.Selection = object()
        plan = ExcelPlan(
            action="filter", sheet="Data", conditions=[Condition(address="D", op="gt", value=0)]
        )
        result = await service.plan(key, plan, header_id=header.id)
        await service.apply(key, result.id, insert=False)
        filtered.AutoFilter.assert_called_once_with(2, ">0")
        chart = await service.plan(
            key,
            ExcelPlan(action="chart", sheet="Data", chart="bar", columns=["Name", "Price"]),
            source_id=result.id,
        )
        assert chart.selection == "C4:D6"
        await service.apply(key, chart.id, insert=True)
        ws.ChartObjects.return_value.Add.assert_called_once_with(172, 10, 480, 300)
        assert series.NewSeries.return_value.Values == (12,)
    finally:
        await service.aclose()


def test_selection_filter_does_not_clear_a_different_range(windows: Mock) -> None:
    ws = filter_sheet()
    ws.UsedRange.AutoFilter(1, "=a")
    area = ws.Range("$A$1:$B$5")
    area.Column = 3
    area.Address = "$C$1:$D$5"
    area.Rows.Count = 5
    ws.Range.side_effect = {"C1:D5": area}.__getitem__
    client, key = setup_sheet(windows, ws)
    layout = client.headers(key, "Data", header_row=1, selection="C1:D5")
    for criteria in ({}, {1: "=b"}):
        with pytest.raises(RuntimeError, match="기존 필터"):
            client.filter(key, "Data", criteria, expected_sheet=ws.key, expected_layout=layout)
    assert ws.AutoFilterMode
    ws.UsedRange.Rows.Item.assert_not_called()
    ws.AutoFilter.Filters.Item.assert_not_called()
    area.AutoFilter.assert_not_called()


def test_filter_uses_actual_header_bounds_and_relative_field(windows: Mock) -> None:
    ws = filter_sheet()
    area = ws.UsedRange
    area.Address = "$C$5:$D$6"
    ws.UsedRange = _grid(("Title", None), ("Name", "Price"), ("X", 1)).UsedRange
    ws.Cells.Item.side_effect = lambda r, c: (r, c)
    ws.Range.side_effect = None
    ws.Range.return_value = area
    client, key = setup_sheet(windows, ws)
    layout = client.headers(key, "Data", header_row=5)
    change = client.filter(key, "Data", {2: ">0"}, expected_sheet=ws.key, expected_layout=layout)
    ws.Range.assert_any_call((5, 3), (6, 4))
    area.AutoFilter.assert_called_once_with(2, ">0")
    client.undo(key, "Data", change, expected_sheet=ws.key)
    assert not ws.AutoFilterMode


@pytest.mark.parametrize("change", ["left", "bottom", "labels"])
def test_writes_recheck_original_layout(windows: Mock, change: str) -> None:
    ws = filter_sheet()
    client, key = setup_sheet(windows, ws)
    if change == "left":
        ws.UsedRange.Column = 3
    elif change == "bottom":
        ws.UsedRange.Rows.Count = 9
    else:
        ws.UsedRange.Rows.Item.return_value.Value2 = (("Other", "Price"),)
    with pytest.raises(RuntimeError, match="변경"):
        client.filter(key, "Data", {2: ">0"}, expected_sheet=ws.key, expected_layout=LAYOUT)
    with pytest.raises(RuntimeError, match="변경"):
        client.insert(
            key, "Data", "line", ["a"], [1], expected_sheet=ws.key, expected_layout=LAYOUT
        )
    ws.UsedRange.AutoFilter.assert_not_called()
    ws.ChartObjects.assert_not_called()


def test_filter_checks_before_changes(windows: Mock) -> None:
    ws = filter_sheet()
    client, key = setup_sheet(windows, ws)
    with pytest.raises(RuntimeError):
        client.filter(
            key, "Data", {1: "=a", 3: ">3"}, expected_layout=LAYOUT, expected_sheet=ws.key
        )
    ws.UsedRange.AutoFilter.assert_not_called()
    first = client.filter(
        key, "Data", {1: "=a", 2: ">3"}, expected_layout=LAYOUT, expected_sheet=ws.key
    )
    assert ws.AutoFilter.Filters.Item(2).Criteria1 == ">3"
    second = client.filter(key, "Data", {}, expected_layout=LAYOUT, expected_sheet=ws.key)
    assert ws.AutoFilterMode and not ws.FilterMode
    client.undo(key, "Data", second, expected_sheet=ws.key)
    assert ws.AutoFilter.Filters.Item(1).Criteria1 == "=a"
    client.undo(key, "Data", first, expected_sheet=ws.key)
    assert not ws.AutoFilterMode
    assert not ws.Parent.mock_calls


def test_existing_filter_partial_rollback_and_user_edits(windows: Mock) -> None:
    ws = filter_sheet()
    original = ws.Range("$A$1:$B$5")
    original.AutoFilter(1, "=a")
    original.AutoFilter(2, ">2", 1, "<8")
    client, key = setup_sheet(windows, ws)
    with pytest.raises(RuntimeError, match="이전 조건"):
        client.filter(
            key, "Data", {1: "=b", 2: "=fail"}, expected_layout=LAYOUT, expected_sheet=ws.key
        )
    assert ws.AutoFilter.Range is original
    assert ws.AutoFilter.Filters.Item(2).Criteria2 == "<8"
    change = client.filter(key, "Data", {1: "=x"}, expected_layout=LAYOUT, expected_sheet=ws.key)
    ws.UsedRange.AutoFilter(1, "=manually changed")
    with pytest.raises(RuntimeError, match="필터가 변경"):
        client.undo(key, "Data", change, expected_sheet=ws.key)
    assert ws.AutoFilter.Filters.Item(1).Criteria1 == "=manually changed"
    ws.UsedRange.AutoFilter(1, "=x")
    client.undo(key, "Data", change, expected_sheet=ws.key)
    assert ws.AutoFilter.Range is original
    assert ws.AutoFilter.Filters.Item(1).Criteria1 == "=a"


def test_failed_filter_recovery_reports_uncertain_state(windows: Mock) -> None:
    ws = filter_sheet()
    original = ws.Range("$A$1:$B$5")
    original.AutoFilter(1, "=a")
    original.AutoFilter.side_effect = RuntimeError("private path")
    client, key = setup_sheet(windows, ws)
    with pytest.raises(RuntimeError, match="Excel에서 확인") as error:
        client.filter(key, "Data", {1: "=fail"}, expected_layout=LAYOUT, expected_sheet=ws.key)
    assert "private" not in str(error.value)


def test_refuse_filter_undo_when_original_range_headers_changed(windows: Mock) -> None:
    ws = filter_sheet()
    original = ws.Range("$A$1:$B$5")
    original.AutoFilter(1, "=a")
    client, key = setup_sheet(windows, ws)
    change = client.filter(key, "Data", {1: "=x"}, expected_layout=LAYOUT, expected_sheet=ws.key)
    original.Rows.Item.return_value.Value2 = (("Changed", "Header"),)
    with pytest.raises(RuntimeError, match="열이 변경"):
        client.undo(key, "Data", change, expected_sheet=ws.key)
    assert ws.AutoFilter.Filters.Item(1).Criteria1 == "=x"


def test_table_sheet_does_not_reset_any_existing_filter(windows: Mock) -> None:
    ws = filter_sheet()
    ws.UsedRange.AutoFilter(1, "=existing")
    ws.ListObjects.Count = 1
    client, key = setup_sheet(windows, ws)
    with pytest.raises(RuntimeError, match="Excel 표"):
        client.filter(key, "Data", {}, expected_layout=LAYOUT, expected_sheet=ws.key)
    assert ws.FilterMode and ws.AutoFilter.Filters.Item(1).Criteria1 == "=existing"


@pytest.mark.parametrize("op", [7, 8, 11])
def test_unsupported_filter_rejected_without_reset(windows: Mock, op: int) -> None:
    ws = filter_sheet()
    ws.UsedRange.AutoFilter(1, "=x", op)
    client, key = setup_sheet(windows, ws)
    with pytest.raises(RuntimeError, match="기본 비교"):
        client.filter(key, "Data", {}, expected_layout=LAYOUT, expected_sheet=ws.key)
    assert ws.AutoFilterMode and ws.AutoFilter.Filters.Item(1).Operator == op


@pytest.mark.parametrize(
    ("attribute", "value"), [("ReadOnly", True), ("AutoSaveOn", True), ("AutoSaveOn", None)]
)
def test_read_only_or_autosave_blocks_mutation_and_undo(
    windows: Mock, attribute: str, value: object
) -> None:
    ws = filter_sheet()
    client, key = setup_sheet(windows, ws)
    change = client.filter(key, "Data", {1: "=a"}, expected_layout=LAYOUT, expected_sheet=ws.key)
    setattr(ws.Parent, attribute, value)
    with pytest.raises(RuntimeError):
        client.undo(key, "Data", change, expected_sheet=ws.key)
    with pytest.raises(RuntimeError):
        client.filter(key, "Data", {}, expected_layout=LAYOUT, expected_sheet=ws.key)
    with pytest.raises(RuntimeError):
        client.insert(
            key, "Data", "line", ["a"], [1], expected_layout=LAYOUT, expected_sheet=ws.key
        )
    assert ws.FilterMode
    ws.ChartObjects.assert_not_called()


def test_only_genuinely_missing_autosave_property_allowed(windows: Mock) -> None:
    ws = filter_sheet()
    client, key = setup_sheet(windows, ws)
    del ws.Parent.AutoSaveOn
    with pytest.raises(RuntimeError, match="상태"):
        client.filter(key, "Data", {1: "=a"}, expected_layout=LAYOUT, expected_sheet=ws.key)
    assert not ws.AutoFilterMode

    class UnknownName(RuntimeError):
        hresult = -2147352570

    ws.Parent._oleobj_.GetIDsOfNames.side_effect = UnknownName()
    client.filter(key, "Data", {1: "=a"}, expected_layout=LAYOUT, expected_sheet=ws.key)
    assert ws.FilterMode


@pytest.mark.parametrize(("kind", "code"), [("bar", 51), ("line", 4)])
def test_insert_only_uses_literal_arrays(windows: Mock, kind: str, code: int) -> None:
    ws = Mock()
    ws.UsedRange = filter_sheet().UsedRange
    ws.UsedRange.Left, ws.UsedRange.Width, ws.UsedRange.Top = 0, 120, 10
    shape = ws.ChartObjects.return_value.Add.return_value
    series = shape.Chart.SeriesCollection.return_value
    series.Count = 1
    client, key = setup_sheet(windows, ws)
    client.insert(
        key, "Data", kind, ["=1+1", "+foo"], [1, 2], expected_layout=LAYOUT, expected_sheet=ws.key
    )
    item = series.NewSeries.return_value
    assert shape.Chart.ChartType == code
    assert item.XValues == ("=1+1", "+foo")
    assert item.Values == (1, 2)
    assert "Formula" not in vars(item)
    ws.Cells.assert_not_called()
    series.NewSeries.side_effect = Exception("sensitive path")
    with pytest.raises(RuntimeError, match="Excel") as exc:
        client.insert(key, "Data", kind, ["a"], [2], expected_layout=LAYOUT, expected_sheet=ws.key)
    assert "sensitive" not in str(exc.value)
    assert exc.value.__context__ is None
    shape.Delete.assert_called_once_with()


def test_undo_chart_only_matches_unmodified_original(windows: Mock) -> None:
    ws = MagicMock()
    ws.UsedRange = filter_sheet().UsedRange
    ws.UsedRange.Left, ws.UsedRange.Width, ws.UsedRange.Top = 0, 120, 10
    shape = ws.ChartObjects.return_value.Add.return_value
    shape.Chart.SeriesCollection.return_value.Count = 1
    shape.Chart.HasTitle = True
    shape.Chart.ChartTitle.Text = "Revenue"
    client, key = setup_sheet(windows, ws)
    change = client.insert(
        key, "Data", "line", ["a"], [1], expected_layout=LAYOUT, expected_sheet=ws.key
    )
    other = Mock(Name=shape.Name)
    ws.ChartObjects.return_value.__iter__.return_value = [other]
    with pytest.raises(RuntimeError, match="대상"):
        client.undo(key, "Data", change, expected_sheet=ws.key)
    ws.ChartObjects.return_value.__iter__.return_value = [other, shape]
    shape.Chart.ChartType = 51
    with pytest.raises(RuntimeError, match="차트가 변경"):
        client.undo(key, "Data", change, expected_sheet=ws.key)
    shape.Delete.assert_not_called()
    shape.Chart.ChartType = 4
    shape.Chart.ChartTitle.Text = "Edited by user"
    with pytest.raises(RuntimeError, match="차트가 변경"):
        client.undo(key, "Data", change, expected_sheet=ws.key)
    shape.Delete.assert_not_called()
    shape.Chart.ChartTitle.Text = "Revenue"
    client.undo(key, "Data", change, expected_sheet=ws.key)
    shape.Delete.assert_called_once_with()
    other.Delete.assert_not_called()
    assert not ws.Parent.mock_calls


async def test_two_selections_reheader_and_query_fixed_addresses(windows: Mock) -> None:
    a = _grid(("Secret",), ("outside",))
    b = _grid(("Secret",), ("outside",))
    client, key = setup_sheet(windows, a)
    book = windows.applications.return_value[0].Workbooks[0]
    b.Name, b.Visible, b.key = "History", -1, object()
    book.Worksheets = (a, b)
    left = _grid(("Title", None, None), ("Model", "Hidden", "Amount"), ("AA", 33, 10)).UsedRange
    right = _grid(("Amount", "Model"), (20, "AA")).UsedRange
    right.Row, right.Column = 8, 1
    left.Worksheet, right.Worksheet = a, b
    _mock_selection_blocks(a, left, "C4:E6", {1, 3})
    b.Range.side_effect = {"A8:B9": right}.__getitem__
    service = ExcelService(lambda: client)
    try:
        window = book.Windows[0]
        window.Selection = left
        first = await service.selection(key)
        window.Selection = right
        second = await service.selection(key)
        header = await service.inspect_header(key, "Data", 2, first.id)
        assert header.selection == "C4:E6" and header.header_row == 5
        assert second.selection == "A8:B9" and second.header_row == 8
        window.Selection = a.UsedRange
        scope = await service.create_scope(
            key,
            [
                SheetPick(sheet="Data", header_id=header.id, columns=["C", "E"]),
                SheetPick(sheet="History", header_id=second.id, columns=None),
            ],
        )
        windows.applications.reset_mock()
        listing = await service.plan(key, ExcelPlan(action="sheets"), scope_id=scope)
        assert listing.rows == [["Data"], ["History"]]
        windows.applications.assert_called_once()
        left.Value2 = (*left.Value2[:2], ("AA", 50, 42))
        plan = ExcelPlan(
            action="query",
            sheets=["Data", "History"],
            columns=["Model", "Amount"],
            conditions=[Condition(column="Model", op="eq", value="AA")],
        )
        result = await service.plan(key, plan, scope_id=scope)
        assert result.rows == [["Data", "AA", 42], ["History", "AA", 20]]
        assert result.column_addresses == [None, None, None]
        assert a.UsedRange.Rows.Item.call_count == b.UsedRange.Rows.Item.call_count == 0
        with pytest.raises(InvalidRequestError):
            await service.plan(
                key, ExcelPlan(action="query", sheet="Data", range="D"), scope_id=scope
            )
        book.Worksheets = (a, SimpleNamespace(Name="History", Visible=-1, key=object()))
        with pytest.raises(ConflictError):
            await service.plan(key, plan, scope_id=scope)
        windows.applications.return_value[0].Workbooks = [workbook(a, b)]
        with pytest.raises(UnavailableError, match="열린 통합 문서"):
            await service.plan(key, plan, scope_id=scope)
    finally:
        await service.aclose()


def test_sheet_replaced_between_listing_and_first_header_read(windows: Mock) -> None:
    original = _grid(("Visible",), (1,))
    client, book_id = setup_sheet(windows, original)
    assert client.sheets(book_id) == ["Data"]
    replacement = _grid(("Private",), (2,))
    replacement.Name, replacement.Visible, replacement.key = "Data", -1, object()
    windows.applications.return_value[0].Workbooks[0].Worksheets = (replacement,)
    with pytest.raises(RuntimeError, match="교체"):
        client.headers(book_id, "Data")
    replacement.UsedRange.Rows.Item.assert_not_called()
    assert client.sheets(book_id) == ["Data"]
    assert client.headers(book_id, "Data", header_row=4).headers == ("Private",)
    client.close()


async def test_refresh_in_second_tab_cannot_rebind_old_draft(windows: Mock) -> None:
    client, key = setup_sheet(windows, _grid(("Name",), ("old",)))
    service = ExcelService(lambda: client)
    try:
        listing = ExcelPlan(action="sheets")
        old = await service.plan(key, listing)
        replacement = _grid(("Name",), ("new",))
        replacement.Name, replacement.Visible, replacement.key = "Data", -1, object()
        windows.applications.return_value[0].Workbooks[0].Worksheets = (replacement,)
        current = await service.plan(key, listing)
        pick = SheetPick(sheet="Data", header_id=None, columns=None, catalog_id=old.id)
        with pytest.raises(ConflictError, match="교체"):
            await service.create_scope(key, [pick])
        replacement.UsedRange.Rows.Item.assert_not_called()
        new_header = await service.plan(
            key, ExcelPlan(action="columns", sheet="Data", header_row=4)
        )
        with pytest.raises(ConflictError):
            await service.create_scope(key, [pick.model_copy(update={"header_id": new_header.id})])
        assert await service.create_scope(
            key, [pick.model_copy(update={"catalog_id": current.id, "header_id": new_header.id})]
        )
    finally:
        await service.aclose()
