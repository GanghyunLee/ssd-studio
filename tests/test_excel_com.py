import ctypes
import sys
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock, call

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


def test_filter_checks_before_changes(windows: Mock) -> None:
    ws = Mock(FilterMode=True, AutoFilterMode=True)
    ws.UsedRange.Columns.Count = 2
    client, key = setup_sheet(windows, ws)
    with pytest.raises(RuntimeError):
        client.filter(key, "Data", {1: "=a", 3: ">3"}, expected_sheet=ws.key)
    ws.ShowAllData.assert_not_called()
    client.filter(key, "Data", {1: "=a", 2: ">3"}, expected_sheet=ws.key)
    assert ws.UsedRange.AutoFilter.call_args_list == [call(1, "=a"), call(2, ">3")]
    client.filter(key, "Data", {}, expected_sheet=ws.key)
    assert ws.ShowAllData.call_count == 2
    assert ws.UsedRange.AutoFilter.call_count == 2


@pytest.mark.parametrize(("kind", "code"), [("bar", 51), ("line", 4)])
def test_insert_only_uses_literal_arrays(windows: Mock, kind: str, code: int) -> None:
    ws = Mock()
    ws.UsedRange = SimpleNamespace(Left=0, Width=120, Top=10)
    shape = ws.ChartObjects.return_value.Add.return_value
    series = shape.Chart.SeriesCollection.return_value
    series.Count = 0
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
