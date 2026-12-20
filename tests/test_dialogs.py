"""폴더 선택 창(docs 3.2 `pick_folder`, 4.2 `POST /dialogs/folder`).

자동 테스트는 실제 창을 열지 않는다. 창을 띄우는 함수(`_show_folder_dialog`, API에서는
`pick_folder`)를 바꿔 끼운다. 실제 창은 사람이 확인한다(README "검증한 범위").
"""

from __future__ import annotations

import asyncio
import ctypes
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from fastapi.routing import APIRoute

from ssd_studio.api import studio as studio_api
from ssd_studio.api.studio import FOLDER_DIALOG_TITLE, FolderDialogRequest, create_studio_router
from ssd_studio.errors import ConflictError, UnavailableError, UnsupportedError
from ssd_studio.services import StudioServices, dialogs

API = "/api/studio"


# --- 순수 부분 ---


def test_guid_matches_the_win32_layout() -> None:
    value = dialogs.guid(dialogs.CLSID_FILE_OPEN_DIALOG)
    assert ctypes.sizeof(dialogs.GUID) == 16
    assert (value.Data1, value.Data2, value.Data3) == (0xDC1C5A9C, 0xE88A, 0x4DDE)
    assert bytes(value.Data4) == bytes.fromhex("A5A160F82A20AEF7")
    assert dialogs.guid(dialogs.IID_IFILE_OPEN_DIALOG).Data1 == 0xD57C7288
    assert dialogs.guid(dialogs.IID_ISHELL_ITEM).Data1 == 0x43826D1E


@pytest.mark.parametrize(
    ("hr", "cancelled"),
    [
        (0x800704C7, True),
        (0x800704C7 - (1 << 32), True),  # 부호 있는 HRESULT(c_long)
        (0, False),
        (0x80004005, False),  # E_FAIL
    ],
)
def test_cancel_hresult(hr: int, cancelled: bool) -> None:
    assert dialogs.is_cancelled(hr) is cancelled


def test_hresult_text_is_unsigned_hex() -> None:
    assert dialogs.hresult_text(0x80004005 - (1 << 32)) == "HRESULT 0x80004005"


def test_initial_folder_only_uses_an_existing_absolute_directory(tmp_path: Path) -> None:
    (tmp_path / "file.txt").write_text("x", encoding="utf-8")
    assert dialogs.initial_folder(tmp_path) == str(tmp_path)
    assert dialogs.initial_folder(None) is None
    assert dialogs.initial_folder(Path("relative/dir")) is None
    assert dialogs.initial_folder(tmp_path / "missing") is None
    assert dialogs.initial_folder(tmp_path / "file.txt") is None
    assert dialogs.initial_folder(tmp_path / "bad\0name") is None


def test_initial_folder_ignores_errors(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(self: Path) -> bool:
        raise PermissionError("denied")

    monkeypatch.setattr(Path, "is_dir", refuse)
    assert dialogs.initial_folder(tmp_path) is None


def test_pick_folder_is_unsupported_off_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(dialogs, "_IS_WINDOWS", False)

    def never(*args: object) -> None:
        raise AssertionError("창을 열면 안 된다")

    monkeypatch.setattr(dialogs, "_show_folder_dialog", never)
    with pytest.raises(UnsupportedError) as caught:
        dialogs.pick_folder(None, "t")
    assert caught.value.status == 501
    assert caught.value.code == "unsupported"


class FakeDialog:
    """`_show_folder_dialog` 대역. 받은 인수와 스레드를 기록한다."""

    def __init__(self, result: str | BaseException | None) -> None:
        self.result = result
        self.calls: list[tuple[str | None, str, threading.Event | None]] = []
        self.thread: threading.Thread | None = None

    def __call__(self, folder: str | None, title: str, cancel: threading.Event | None):
        self.calls.append((folder, title, cancel))
        self.thread = threading.current_thread()
        if isinstance(self.result, BaseException):
            raise self.result
        return self.result


@pytest.fixture
def fake_dialog(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(dialogs, "_IS_WINDOWS", True)

    def install(result: str | BaseException | None) -> FakeDialog:
        fake = FakeDialog(result)
        monkeypatch.setattr(dialogs, "_show_folder_dialog", fake)
        return fake

    return install


def test_pick_folder_runs_the_dialog_in_its_own_thread(fake_dialog, tmp_path: Path) -> None:
    fake = fake_dialog(str(tmp_path / "chosen"))
    cancel = threading.Event()
    assert dialogs.pick_folder(tmp_path, "제목", cancel=cancel) == tmp_path / "chosen"
    assert fake.calls == [(str(tmp_path), "제목", cancel)]
    assert fake.thread is not None and fake.thread is not threading.current_thread()
    assert fake.thread.daemon


def test_pick_folder_passes_no_initial_folder_when_it_does_not_exist(
    fake_dialog, tmp_path: Path
) -> None:
    fake = fake_dialog(None)
    assert dialogs.pick_folder(tmp_path / "missing", "t") is None
    assert fake.calls == [(None, "t", None)]


def test_pick_folder_reraises_dialog_errors(fake_dialog) -> None:
    fake_dialog(UnavailableError("폴더 선택 창을 열지 못했다(HRESULT 0x80004005)."))
    with pytest.raises(UnavailableError, match="0x80004005"):
        dialogs.pick_folder(None, "t")


@pytest.mark.skipif(sys.platform != "win32", reason="Windows COM 바인딩")
def test_com_bindings_work_without_showing_the_dialog(tmp_path: Path) -> None:
    """vtable 번호·인수 형식을 실제 COM 객체로 확인한다. `Show`는 부르지 않는다(창이 안 뜬다)."""
    failures: list[BaseException] = []

    def run() -> None:
        try:
            _exercise_bindings(tmp_path)
        except BaseException as exc:
            failures.append(exc)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(30)
    assert not thread.is_alive()
    if failures:
        raise failures[0]


GET_FOLDER = 13  # IFileDialog::GetFolder (shobjidl_core.h `IFileDialogVtbl`). 테스트에서만 쓴다.


def _exercise_bindings(tmp_path: Path) -> None:
    from ctypes import wintypes

    api = dialogs._Win32()
    flags = dialogs._COINIT_APARTMENTTHREADED | dialogs._COINIT_DISABLE_OLE1DDE
    assert api.ole32.CoInitializeEx(None, flags) >= 0
    try:
        # IShellItem → 경로(GetDisplayName, CoTaskMemFree)
        item = ctypes.c_void_p()
        hr = api.shell32.SHCreateItemFromParsingName(
            str(tmp_path),
            None,
            ctypes.byref(dialogs.guid(dialogs.IID_ISHELL_ITEM)),
            ctypes.byref(item),
        )
        assert hr >= 0 and item.value
        try:
            assert Path(dialogs._display_path(api, item)) == tmp_path
        finally:
            dialogs._release(item)

        # 있는 폴더(SetFolder까지)와 없는 폴더(건너뜀) 모두 만들 수 있다.
        for folder in (str(tmp_path), str(tmp_path / "missing"), None):
            dialog = dialogs._create_dialog(api, folder, "폴더 선택 - 테스트")
            try:
                options = dialogs._get_options(dialog)
                wanted = (
                    dialogs.FOS_PICKFOLDERS
                    | dialogs.FOS_FORCEFILESYSTEM
                    | dialogs.FOS_PATHMUSTEXIST
                    | dialogs.FOS_NOCHANGEDIR
                )
                assert options & wanted == wanted
                if folder == str(tmp_path):
                    # 보이기 전 GetFolder는 열 때 쓸 폴더다: SetFolder가 받아들였다.
                    current = ctypes.c_void_p()
                    get_folder = dialogs._method(
                        dialog, GET_FOLDER, ctypes.c_long, ctypes.POINTER(ctypes.c_void_p)
                    )
                    assert get_folder(dialog, ctypes.byref(current)) >= 0 and current.value
                    try:
                        assert Path(dialogs._display_path(api, current)) == tmp_path
                    finally:
                        dialogs._release(current)
            finally:
                dialogs._release(dialog)
            assert dialog.value is None

        owner = dialogs._create_owner_window(api, "폴더 선택 - 테스트", (0, 0, 640, 480))
        try:
            user32 = ctypes.WinDLL("user32")
            user32.GetWindowLongW.restype = ctypes.c_long
            user32.GetWindowLongW.argtypes = (wintypes.HWND, ctypes.c_int)
            ex_style = user32.GetWindowLongW(owner, -20)  # GWL_EXSTYLE
            assert ex_style & dialogs._WS_EX_TOPMOST
            assert ex_style & dialogs._WS_EX_TOOLWINDOW
            assert not api.user32.IsWindowVisible(owner)
        finally:
            assert api.user32.DestroyWindow(owner)
    finally:
        api.ole32.CoUninitialize()


# --- REST ---


class FakePicker:
    """API가 부르는 `pick_folder` 대역. `release`가 설정될 때까지 막을 수 있다."""

    def __init__(self, result: Path | BaseException | None = None, *, block: bool = False) -> None:
        self.result = result
        self.calls: list[tuple[Path | None, str, threading.Event | None]] = []
        self.entered = threading.Event()
        self.release = threading.Event()
        if not block:
            self.release.set()

    def __call__(self, initial: Path | None, title: str, *, cancel=None):
        self.calls.append((initial, title, cancel))
        self.entered.set()
        assert self.release.wait(10), "테스트가 창을 닫지 않았다"
        if isinstance(self.result, BaseException):
            raise self.result
        return self.result


def test_api_returns_the_chosen_folder(make_studio, monkeypatch, tmp_path: Path) -> None:
    picker = FakePicker(tmp_path)
    monkeypatch.setattr(dialogs, "pick_folder", picker)
    studio = make_studio()
    response = studio.client.post(f"{API}/dialogs/folder", json={"initial": "  C:\\work\\fw  "})
    assert response.status_code == 200, response.text
    assert response.json() == {"path": str(tmp_path)}
    [(initial, title, cancel)] = picker.calls
    assert initial == Path("C:\\work\\fw")
    assert title == FOLDER_DIALOG_TITLE
    assert isinstance(cancel, threading.Event) and not cancel.is_set()


@pytest.mark.parametrize("body", [None, {}, {"initial": ""}, {"initial": "   "}, {"initial": None}])
def test_api_cancel_returns_null_and_blank_initial_is_none(
    make_studio, monkeypatch, body: dict | None
) -> None:
    picker = FakePicker(None)
    monkeypatch.setattr(dialogs, "pick_folder", picker)
    studio = make_studio()
    response = studio.client.post(f"{API}/dialogs/folder", json=body)
    assert response.status_code == 200, response.text
    assert response.json() == {"path": None}
    assert picker.calls[0][0] is None


def test_api_allows_one_dialog_at_a_time(make_studio, monkeypatch, tmp_path: Path) -> None:
    picker = FakePicker(tmp_path, block=True)
    monkeypatch.setattr(dialogs, "pick_folder", picker)
    studio = make_studio()
    first: list = []
    waiter = threading.Thread(
        target=lambda: first.append(studio.client.post(f"{API}/dialogs/folder", json={}))
    )
    waiter.start()
    try:
        assert picker.entered.wait(10)
        busy = studio.client.post(f"{API}/dialogs/folder", json={})
        assert busy.status_code == 409, busy.text
        assert busy.json()["error"]["code"] == "dialog_open"
        assert "이미 열려 있다" in busy.json()["error"]["message"]
    finally:
        picker.release.set()
        waiter.join(10)
    assert first[0].status_code == 200 and first[0].json() == {"path": str(tmp_path)}
    assert len(picker.calls) == 1
    # 닫힌 뒤에는 다시 열 수 있다.
    again = studio.client.post(f"{API}/dialogs/folder", json={})
    assert again.status_code == 200 and len(picker.calls) == 2


def test_api_reports_dialog_errors_and_releases_the_lock(make_studio, monkeypatch) -> None:
    picker = FakePicker(UnavailableError("폴더 선택 창을 열지 못했다(HRESULT 0x80004005)."))
    monkeypatch.setattr(dialogs, "pick_folder", picker)
    studio = make_studio()
    failed = studio.client.post(f"{API}/dialogs/folder", json={})
    assert failed.status_code == 503
    assert failed.json()["error"] == {
        "code": "unavailable",
        "message": "폴더 선택 창을 열지 못했다(HRESULT 0x80004005).",
    }
    picker.result = None
    assert studio.client.post(f"{API}/dialogs/folder", json={}).status_code == 200


def test_api_requires_a_session(make_studio, monkeypatch) -> None:
    picker = FakePicker(None)
    monkeypatch.setattr(dialogs, "pick_folder", picker)
    studio = make_studio(login=False)
    assert studio.client.post(f"{API}/dialogs/folder", json={}).status_code == 401
    assert picker.calls == []


def test_api_is_unsupported_off_windows(make_studio, monkeypatch) -> None:
    # 실제 pick_folder가 플랫폼을 확인한다(창을 열기 전에 끝난다).
    monkeypatch.setattr(dialogs, "_IS_WINDOWS", False)
    studio = make_studio()
    response = studio.client.post(f"{API}/dialogs/folder", json={})
    assert response.status_code == 501
    assert response.json()["error"] == {
        "code": "unsupported",
        "message": dialogs.UNSUPPORTED_MESSAGE,
    }


@pytest.mark.parametrize("body", [{"initial": "x" * 32_768}, {"initial": "C:\\", "title": "x"}])
def test_api_rejects_invalid_bodies(make_studio, monkeypatch, body: dict) -> None:
    picker = FakePicker(None)
    monkeypatch.setattr(dialogs, "pick_folder", picker)
    studio = make_studio()
    response = studio.client.post(f"{API}/dialogs/folder", json=body)
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_request"
    assert picker.calls == []


# 요청이 끝나지 않고 사라질 때: 엔드포인트를 직접 불러 브라우저 연결 끊김과 요청 취소를 흉내 낸다.


class CancellablePicker:
    """`cancel`이 설정될 때까지 열려 있는 창. 닫힘은 `release`가 설정될 때까지 늦출 수 있다."""

    def __init__(self, error: BaseException | None = None) -> None:
        self.error = error
        self.calls: list[threading.Event | None] = []
        self.entered = threading.Event()
        self.release = threading.Event()

    def __call__(self, initial: Path | None, title: str, *, cancel=None):
        self.calls.append(cancel)
        self.entered.set()
        assert cancel is not None and cancel.wait(10), "취소 신호가 오지 않았다"
        assert self.release.wait(10), "테스트가 창을 닫지 않았다"
        if self.error is not None:
            raise self.error
        return None


class FakeRequest:
    def __init__(self) -> None:
        self.gone = False
        self.checks = 0

    async def is_disconnected(self) -> bool:
        self.checks += 1
        return self.gone


def folder_endpoint() -> Any:
    services = SimpleNamespace(projects=None, environments=None, artifacts=None, state=None)
    router = create_studio_router(cast(StudioServices, services))
    [route] = [
        route
        for route in router.routes
        if isinstance(route, APIRoute) and route.path == "/dialogs/folder"
    ]
    return route.endpoint


async def test_api_closes_the_dialog_when_the_browser_goes_away(monkeypatch) -> None:
    monkeypatch.setattr(studio_api, "FOLDER_DIALOG_POLL_SECONDS", 0.01)
    picker = CancellablePicker()
    monkeypatch.setattr(dialogs, "pick_folder", picker)
    endpoint = folder_endpoint()
    request = FakeRequest()
    task = asyncio.create_task(endpoint(request, FolderDialogRequest()))
    assert await asyncio.to_thread(picker.entered.wait, 10)
    await asyncio.sleep(0.05)
    [cancel] = picker.calls
    assert cancel is not None
    assert not task.done() and not cancel.is_set() and request.checks > 0

    request.gone = True
    assert await asyncio.to_thread(cancel.wait, 10)
    # 창이 실제로 닫힐 때까지 잠금을 쥐고 있다.
    with pytest.raises(ConflictError):
        await endpoint(FakeRequest(), None)
    assert not task.done()

    picker.release.set()
    result = await asyncio.wait_for(task, 10)
    assert result.path is None


async def test_api_closes_the_dialog_when_the_request_is_cancelled(monkeypatch) -> None:
    picker = CancellablePicker()
    monkeypatch.setattr(dialogs, "pick_folder", picker)
    endpoint = folder_endpoint()
    task = asyncio.create_task(endpoint(FakeRequest(), None))
    assert await asyncio.to_thread(picker.entered.wait, 10)

    task.cancel()
    [cancel] = picker.calls
    assert cancel is not None and await asyncio.to_thread(cancel.wait, 10)
    # 연결 끊김과 같이 창이 실제로 닫힐 때까지 잠금을 쥐고 있다.
    with pytest.raises(ConflictError):
        await endpoint(FakeRequest(), None)
    picker.release.set()
    with pytest.raises(asyncio.CancelledError):
        await task

    # 잠금이 풀려 다시 열 수 있다.
    monkeypatch.setattr(dialogs, "pick_folder", FakePicker(None))
    result = await endpoint(FakeRequest(), None)
    assert result.path is None


async def test_api_closes_the_dialog_when_waiting_fails(monkeypatch, caplog) -> None:
    monkeypatch.setattr(studio_api, "FOLDER_DIALOG_POLL_SECONDS", 0.01)
    picker = CancellablePicker(UnavailableError("폴더 선택 창을 열지 못했다(HRESULT 0x80004005)."))
    picker.release.set()
    monkeypatch.setattr(dialogs, "pick_folder", picker)

    class BrokenRequest:
        async def is_disconnected(self) -> bool:
            raise RuntimeError("receive failed")

    with pytest.raises(RuntimeError, match="receive failed"):
        await folder_endpoint()(BrokenRequest(), None)
    [cancel] = picker.calls
    assert cancel is not None and cancel.is_set()
    await asyncio.sleep(0)
    # 응답으로 갈 곳이 없는 창의 오류는 로그에 남는다.
    assert "닫힌 요청의 폴더 선택 창이 실패했다" in caplog.text
    assert "0x80004005" in caplog.text
