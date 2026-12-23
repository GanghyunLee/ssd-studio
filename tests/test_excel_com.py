import ctypes
import sys
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, Mock, PropertyMock

import pytest

from ssd_studio.services import excel_com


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
        key=object(), Workbooks=[workbook(SimpleNamespace(Name="First", Visible=-1))]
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
        client.filter(key, "Data", {}, expected_sheet=original)
    ws.ShowAllData.assert_not_called()


def test_same_name_replacement_rejected_before_any_changes(windows: Mock) -> None:
    client, key = setup_sheet(windows, Mock())
    original = client.sheet_identity(key, "Data")
    replacement = Mock(Name="Data", Visible=-1, key=object())
    windows.applications.return_value[0].Workbooks[0].Worksheets = [replacement]
    with pytest.raises(RuntimeError, match="시트가 변경"):
        client.filter(key, "Data", {1: "=a"}, expected_sheet=original)
    with pytest.raises(RuntimeError, match="시트가 변경"):
        client.insert(key, "Data", "bar", ["a"], [1], expected_sheet=original)
    replacement.ShowAllData.assert_not_called()
    replacement.ChartObjects.assert_not_called()


def test_header_only_and_cell_limit(windows: Mock) -> None:
    ws = Mock()
    client, key = setup_sheet(windows, ws)
    used = ws.UsedRange
    used.Rows.Count = 50001
    used.Columns.Count = 2
    used.Rows.Item.return_value.Value2 = (("Year", "Price"),)
    del used.Value2
    assert client.headers(key, "Data") == ["Year", "Price"]
    used.Rows.Item.assert_called_once_with(1)
    with pytest.raises(RuntimeError, match="10만"):
        client.read(key, "Data")
    used.Rows.Count = 50000
    used.Value2 = (("Year", "Price"), (2025, 1))
    assert client.read(key, "Data") == [["Year", "Price"], [2025, 1]]
    used.Rows.Count = used.Columns.Count = 1
    used.Rows.Item.return_value.Value2 = used.Value2 = "Title"
    assert client.headers(key, "Data") == ["Title"]
    assert client.read(key, "Data") == [["Title"]]


def filter_sheet() -> Mock:
    ws = Mock(AutoFilterMode=False)
    ws.ListObjects.Count = 0
    ws.AutoFilter.Filters.Count = 2
    items: dict[int, Mock] = {}
    ws.AutoFilter.Filters.Item.side_effect = lambda n: items.get(n, Mock(On=False))
    type(ws).FilterMode = PropertyMock(side_effect=lambda: ws.AutoFilterMode and bool(items))

    def area(address: str) -> Mock:
        result = Mock(Address=address)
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


def test_filter_checks_before_changes(windows: Mock) -> None:
    ws = filter_sheet()
    client, key = setup_sheet(windows, ws)
    with pytest.raises(RuntimeError):
        client.filter(key, "Data", {1: "=a", 3: ">3"}, expected_sheet=ws.key)
    ws.UsedRange.AutoFilter.assert_not_called()
    first = client.filter(key, "Data", {1: "=a", 2: ">3"}, expected_sheet=ws.key)
    assert ws.AutoFilter.Filters.Item(2).Criteria1 == ">3"
    second = client.filter(key, "Data", {}, expected_sheet=ws.key)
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
        client.filter(key, "Data", {1: "=b", 2: "=fail"}, expected_sheet=ws.key)
    assert ws.AutoFilter.Range is original
    assert ws.AutoFilter.Filters.Item(2).Criteria2 == "<8"
    change = client.filter(key, "Data", {1: "=x"}, expected_sheet=ws.key)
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
        client.filter(key, "Data", {1: "=fail"}, expected_sheet=ws.key)
    assert "private" not in str(error.value)


def test_refuse_filter_undo_when_original_range_headers_changed(windows: Mock) -> None:
    ws = filter_sheet()
    original = ws.Range("$A$1:$B$5")
    original.AutoFilter(1, "=a")
    client, key = setup_sheet(windows, ws)
    change = client.filter(key, "Data", {1: "=x"}, expected_sheet=ws.key)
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
        client.filter(key, "Data", {}, expected_sheet=ws.key)
    assert ws.FilterMode and ws.AutoFilter.Filters.Item(1).Criteria1 == "=existing"


@pytest.mark.parametrize("op", [7, 8, 11])
def test_unsupported_filter_rejected_without_reset(windows: Mock, op: int) -> None:
    ws = filter_sheet()
    ws.UsedRange.AutoFilter(1, "=x", op)
    client, key = setup_sheet(windows, ws)
    with pytest.raises(RuntimeError, match="기본 비교"):
        client.filter(key, "Data", {}, expected_sheet=ws.key)
    assert ws.AutoFilterMode and ws.AutoFilter.Filters.Item(1).Operator == op


@pytest.mark.parametrize(
    ("attribute", "value"), [("ReadOnly", True), ("AutoSaveOn", True), ("AutoSaveOn", None)]
)
def test_read_only_or_autosave_blocks_mutation_and_undo(
    windows: Mock, attribute: str, value: object
) -> None:
    ws = filter_sheet()
    client, key = setup_sheet(windows, ws)
    change = client.filter(key, "Data", {1: "=a"}, expected_sheet=ws.key)
    setattr(ws.Parent, attribute, value)
    with pytest.raises(RuntimeError):
        client.undo(key, "Data", change, expected_sheet=ws.key)
    with pytest.raises(RuntimeError):
        client.filter(key, "Data", {}, expected_sheet=ws.key)
    with pytest.raises(RuntimeError):
        client.insert(key, "Data", "line", ["a"], [1], expected_sheet=ws.key)
    assert ws.FilterMode
    ws.ChartObjects.assert_not_called()


def test_only_genuinely_missing_autosave_property_allowed(windows: Mock) -> None:
    ws = filter_sheet()
    client, key = setup_sheet(windows, ws)
    del ws.Parent.AutoSaveOn
    with pytest.raises(RuntimeError, match="상태"):
        client.filter(key, "Data", {1: "=a"}, expected_sheet=ws.key)
    assert not ws.AutoFilterMode

    class UnknownName(RuntimeError):
        hresult = -2147352570

    ws.Parent._oleobj_.GetIDsOfNames.side_effect = UnknownName()
    client.filter(key, "Data", {1: "=a"}, expected_sheet=ws.key)
    assert ws.FilterMode


@pytest.mark.parametrize(("kind", "code"), [("bar", 51), ("line", 4)])
def test_insert_only_uses_literal_arrays(windows: Mock, kind: str, code: int) -> None:
    ws = Mock()
    ws.UsedRange = SimpleNamespace(Left=0, Width=120, Top=10)
    shape = ws.ChartObjects.return_value.Add.return_value
    series = shape.Chart.SeriesCollection.return_value
    series.Count = 1
    client, key = setup_sheet(windows, ws)
    client.insert(key, "Data", kind, ["=1+1", "+foo"], [1, 2], expected_sheet=ws.key)
    item = series.NewSeries.return_value
    assert shape.Chart.ChartType == code
    assert item.XValues == ("=1+1", "+foo")
    assert item.Values == (1, 2)
    assert "Formula" not in vars(item)
    ws.Cells.assert_not_called()
    series.NewSeries.side_effect = Exception("sensitive path")
    with pytest.raises(RuntimeError, match="Excel") as exc:
        client.insert(key, "Data", kind, ["a"], [2], expected_sheet=ws.key)
    assert "sensitive" not in str(exc.value)
    assert exc.value.__context__ is None
    shape.Delete.assert_called_once_with()


def test_undo_chart_only_matches_unmodified_original(windows: Mock) -> None:
    ws = MagicMock()
    ws.UsedRange = SimpleNamespace(Left=0, Width=120, Top=10)
    shape = ws.ChartObjects.return_value.Add.return_value
    shape.Chart.SeriesCollection.return_value.Count = 1
    shape.Chart.HasTitle = True
    shape.Chart.ChartTitle.Text = "Revenue"
    client, key = setup_sheet(windows, ws)
    change = client.insert(key, "Data", "line", ["a"], [1], expected_sheet=ws.key)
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
