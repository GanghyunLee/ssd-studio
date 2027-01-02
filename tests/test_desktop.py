from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest
import uvicorn

from ssd_studio import __main__ as entry
from ssd_studio import desktop, task_notification, taskbar, update_launcher
from ssd_studio.task_notification import Completion, TaskNotifications

BOOTSTRAP = "http://127.0.0.1:8765/_studio/bootstrap/desktop-test"


def test_task_completions_require_both_studio_origins_and_valid_payload(monkeypatch) -> None:
    shell = desktop._DesktopWindow(BOOTSTRAP, lambda: None, lambda: False, lambda: None)
    shell.form = SimpleNamespace(Handle=SimpleNamespace(ToInt64=lambda: 42))
    native = Mock()
    create = Mock(return_value=native)
    monkeypatch.setattr(desktop, "TaskNotifications", create)
    core = SimpleNamespace(Source=BOOTSTRAP, PostWebMessageAsJson=Mock())
    args = SimpleNamespace(
        Source="https://example.com/",
        TryGetWebMessageAsString=Mock(
            return_value='studio-completions:{"revision":1,"items":'
            '[{"id":1,"heading":"Done","title":"Chat"}]}'
        ),
    )
    shell.on_completions(core, args)
    args.Source = BOOTSTRAP
    shell.on_completions(SimpleNamespace(Source="https://example.com/"), args)
    create.assert_not_called()

    shell.on_completions(core, args)
    native.show.assert_called_once_with([Completion(1, "Done", "Chat")], 42, 96, "dark")
    assert json.loads(core.PostWebMessageAsJson.call_args.args[0])["shown"] is True
    args.TryGetWebMessageAsString.return_value = (
        'studio-completions:{"revision":2,"items":[{"id":true}]}'
    )
    shell.on_completions(core, args)
    native.show.assert_called_once()
    args.TryGetWebMessageAsString.return_value = (
        'studio-completions:{"revision":2,"theme":"invalid","items":[]}'
    )
    shell.on_completions(core, args)
    native.show.assert_called_once()
    args.TryGetWebMessageAsString.return_value = (
        'studio-completions:{"revision":3,"items":[],"theme":"light"}'
    )
    shell.on_completions(core, args)
    native.show.assert_called_with([], 42, 96, "light")
    args.TryGetWebMessageAsString.return_value = (
        'studio-completions:{"revision":4,"items":[{"id":2,"heading":"Done","title":"Chat"}]}'
    )
    # A synchronous paint failure may clear the popup without raising from show().
    native.shown = False
    shell.on_completions(core, args)
    assert json.loads(core.PostWebMessageAsJson.call_args.args[0])["shown"] is False
    native.show.side_effect = OSError("Could not create notification window")
    shell.on_completions(core, args)
    assert json.loads(core.PostWebMessageAsJson.call_args.args[0]) == {
        "type": "studio-completions-status",
        "revision": 4,
        "shown": False,
    }

    shell.controller = SimpleNamespace(CoreWebView2=core)
    shell.completion_action("disable", 1)
    assert json.loads(core.PostWebMessageAsJson.call_args.args[0]) == {
        "type": "studio-completion",
        "action": "disable",
        "id": 1,
    }


def test_borderless_fullscreen_uses_client_area_on_foreground_monitor(monkeypatch) -> None:
    monkeypatch.setattr(task_notification, "_shell_busy", lambda: False)
    native = TaskNotifications.__new__(TaskNotifications)
    gui, api = Mock(), Mock()
    monkeypatch.setattr(native, "gui", gui, raising=False)
    monkeypatch.setattr(native, "api", api, raising=False)
    monkeypatch.setattr(native, "con", Mock(), raising=False)
    api.GetMonitorInfo.return_value = {"Monitor": (-1920, 0, 0, 1080)}
    gui.ClientToScreen.return_value = (-1920, 0)
    gui.GetClientRect.return_value = (0, 0, 1920, 1040)
    assert not native.should_defer(10, 42)
    gui.GetClientRect.return_value = (0, 0, 1920, 1080)
    assert native.should_defer(10, 42)
    assert not native.should_defer(42, 42)
    gui.GetClassName.return_value = "WorkerW"
    assert not native.should_defer(10, 42)
    assert native.should_defer(0, 42)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows notification window")
def test_fullscreen_defers_popup_and_restores_only_current_completions(monkeypatch) -> None:
    import win32api  # pyright: ignore[reportMissingImports]
    import win32gui  # pyright: ignore[reportMissingImports]

    owner = win32gui.GetDesktopWindow()
    foreground = Mock(return_value=owner)
    monkeypatch.setattr(win32gui, "GetForegroundWindow", foreground)
    position = Mock()
    monkeypatch.setattr(win32gui, "SetWindowPos", position)
    busy = Mock(return_value=True)
    monkeypatch.setattr(task_notification, "_shell_busy", busy)
    shell = desktop._DesktopWindow(BOOTSTRAP, lambda: None, lambda: False, lambda: None)
    shell.ready = True
    shell.form = Mock()
    shell.form.Handle.ToInt64.return_value = owner
    shell.form.DeviceDpi = 96
    core = SimpleNamespace(Source=BOOTSTRAP, PostWebMessageAsJson=Mock())
    shell.controller = SimpleNamespace(CoreWebView2=core)

    def send(revision, ids, theme="dark"):
        items = [{"id": i, "heading": "Done", "title": "Chat"} for i in ids]
        data = json.dumps({"revision": revision, "items": items, "theme": theme})
        args = SimpleNamespace(
            Source=BOOTSTRAP, TryGetWebMessageAsString=lambda: "studio-completions:" + data
        )
        shell.on_completions(core, args)

    try:
        send(1, [1])
        send(2, [2, 1], "light")
        popup = shell.task_notifications
        assert popup and not popup.window
        popup.next_check = 0
        shell.finish_close()
        position.assert_not_called()
        assert core.PostWebMessageAsJson.call_count == 2
        assert not json.loads(core.PostWebMessageAsJson.call_args.args[0])["shown"]

        busy.return_value = False
        with monkeypatch.context() as patch:
            patch.setattr(win32api, "MonitorFromWindow", Mock(side_effect=OSError("window gone")))
            popup.next_check = 0
            shell.finish_close()
            position.assert_not_called()
            assert not popup.window and popup.items
        position.side_effect = win32api.error(1400, "SetWindowPos", "window gone")
        popup.next_check = 0
        shell.finish_close()
        position.assert_called_once()
        assert not popup.window and popup.items
        position.reset_mock(side_effect=True)
        popup.next_check = 0
        shell.finish_close()
        shell.finish_close()
        position.assert_called_once()
        assert popup.window and popup.theme == "light" and list(popup.cards) == [2, 1]
        assert json.loads(core.PostWebMessageAsJson.call_args.args[0]) == {
            "type": "studio-completions-status",
            "revision": 2,
            "shown": True,
        }
        busy.return_value = True
        foreground.return_value = owner + 1
        popup.next_check = float("inf")
        with monkeypatch.context() as patch:
            patch.setattr(win32gui, "DestroyWindow", Mock(side_effect=OSError("busy")))
            shell.finish_close()
            assert popup.window and not popup.shown
        assert not json.loads(core.PostWebMessageAsJson.call_args.args[0])["shown"]
        busy.return_value = False
        foreground.return_value = owner
        shell.finish_close()
        assert popup.shown and json.loads(core.PostWebMessageAsJson.call_args.args[0])["shown"]
        position.reset_mock()
        busy.return_value = True
        popup.next_check = 0
        shell.finish_close()
        assert not popup.window
        send(3, [])
        busy.return_value = False
        foreground.return_value = owner
        shell.finish_close()
        position.assert_not_called()
        shell.form.Activate.assert_not_called()
    finally:
        shell.dispose_task_notifications()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows notification window")
def test_native_completion_stack_scrolls_and_reports_actions(monkeypatch) -> None:
    import win32api  # pyright: ignore[reportMissingImports]
    import win32con  # pyright: ignore[reportMissingImports]
    import win32gui  # pyright: ignore[reportMissingImports]

    # Create real Win32 controls while keeping the popup hidden during tests.
    position = Mock()
    monkeypatch.setattr(win32gui, "SetWindowPos", position)
    action = Mock()
    failed = Mock()
    native = TaskNotifications(action, failed)
    monkeypatch.setattr(win32gui, "GetForegroundWindow", win32gui.GetDesktopWindow)
    monkeypatch.setattr(native, "should_defer", lambda *_: False)
    items = [Completion(index, "Done", "Chat") for index in range(200, 0, -1)]
    try:
        native.show(items, win32gui.GetDesktopWindow(), 96)
        assert position.call_args.args[1] == win32con.HWND_TOPMOST
        assert position.call_args.args[-1] & win32con.SWP_NOACTIVATE
        assert native.offset == 0
        monitor = win32api.MonitorFromWindow(native.window, win32con.MONITOR_DEFAULTTONEAREST)
        left, top, right, bottom = win32api.GetMonitorInfo(monitor)["Work"]
        x, y, edge, base = win32gui.GetWindowRect(native.window)
        assert left <= x < edge == right - native.scaled(12)
        assert top <= y < base == bottom - native.scaled(12)
        assert win32gui.GetWindowLong(native.window, win32con.GWL_EXSTYLE) & (
            win32con.WS_EX_NOACTIVATE
        )
        native.scroll(win32con.SB_LINEDOWN)
        assert native.offset == 1
        window = native.window
        assert native.cards[199].GetPixel(native.scaled(8), native.scaled(25)).Name == "ff131619"
        native.show(items, win32gui.GetDesktopWindow(), 96, "light")
        assert native.window == window and native.offset == 1
        assert native.cards[199].GetPixel(native.scaled(8), native.scaled(25)).Name == "fffbfbfc"
        assert native.cards[199].Width == native.scaled(340)
        assert native.cards[199].Height == native.scaled(52)
        region = win32gui.CreateRoundRectRgn(0, 0, 0, 0, 0, 0)
        win32gui.GetWindowRgn(window, region)
        assert not win32gui.PtInRegion(region, 0, 0)
        assert win32gui.PtInRegion(region, native.scaled(20), native.scaled(20))
        assert not win32gui.PtInRegion(region, native.scaled(20), native.scaled(56))
        for handle, value in native.controls.items():
            style = win32gui.GetWindowLong(handle, win32con.GWL_STYLE)
            assert style & 0xF == win32con.BS_OWNERDRAW
            if value[1] == 199:
                native.window_proc(native.window, win32con.WM_COMMAND, 0, handle)
        assert [call.args for call in action.call_args_list] == [
            ("open", 199),
            ("disable", 199),
            ("dismiss", 199),
        ]
        with monkeypatch.context() as patch:
            patch.setattr(native, "scroll", Mock(side_effect=OSError("failed to render")))
            patch.setattr(win32gui, "DestroyWindow", Mock(side_effect=OSError("busy")))
            native.window_proc(native.window, win32con.WM_VSCROLL, 0, 0)
            failed.assert_called_once()
            assert native.window and not win32gui.IsWindowVisible(native.window)
    finally:
        native.dispose()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows notification painting")
def test_native_completion_paints_studio_card_and_buttons(monkeypatch) -> None:
    import win32con  # pyright: ignore[reportMissingImports]
    import win32gui  # pyright: ignore[reportMissingImports]

    monkeypatch.setattr(win32gui, "SetWindowPos", Mock())
    failed = Mock()
    native = TaskNotifications(Mock(), failed)
    monkeypatch.setattr(win32gui, "GetForegroundWindow", win32gui.GetDesktopWindow)
    monkeypatch.setattr(native, "should_defer", lambda *_: False)
    from System.Drawing import Bitmap, Graphics  # pyright: ignore[reportMissingImports]

    try:
        item = Completion(1, "Dev Studio · Codex 작업 완료", "한글 & 긴 대화 제목 " * 15)
        native.show([item], win32gui.GetDesktopWindow(), 96)
        button = next(handle for handle, action in native.controls.items() if action[0] == "open")
        native.hover(button)
        card = native.cards[1]
        # WM_PRINT exercises the native owner-drawn controls even on a hidden popup.
        with Bitmap(card.Width, card.Height) as output:
            with Graphics.FromImage(output) as graphics:
                dc = graphics.GetHdc()
                try:
                    win32gui.SendMessage(
                        native.window,
                        win32con.WM_PRINT,
                        dc.ToInt64(),
                        win32con.PRF_CLIENT | win32con.PRF_CHILDREN,
                    )
                finally:
                    graphics.ReleaseHdc(dc)
            failed.assert_not_called()
            assert output.GetPixel(native.scaled(12), native.scaled(26)).Name == "ff21262b"
            for x, y in [(1, 1), (295, 26), (319, 26)]:
                point = (native.scaled(x), native.scaled(y))
                assert output.GetPixel(*point).Name == card.GetPixel(*point).Name
            native.window_proc(native.window, win32con.WM_TIMER, 1, 0)
            assert native.hot == 0
    finally:
        native.dispose()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows taskbar")
def test_taskbar_relaunch_uses_gui_and_normalized_options(monkeypatch, tmp_path: Path):
    import win32api  # pyright: ignore[reportMissingImports]
    import win32gui  # pyright: ignore[reportMissingImports]
    from win32com.propsys import propsys, pscon  # pyright: ignore[reportMissingImports, reportMissingModuleSource]

    folder = tmp_path / "SSD Studio"
    monkeypatch.setattr(sys, "executable", str(folder / "ssd-studio-console.exe"))
    data = tmp_path / "내 데이터"
    launcher = update_launcher.UpdateLauncher(data, ["--port", "8080"], None)
    hwnd = win32gui.CreateWindow("STATIC", "hidden", 0, 0, 0, 1, 1, 0, 0, 0, None)
    try:
        store = propsys.SHGetPropertyStoreForWindow(hwnd, propsys.IID_IPropertyStore)
        clear = taskbar.bind_window(hwnd, launcher.desktop_command())
        assert clear is not None
        try:
            assert store.GetValue(pscon.PKEY_AppUserModel_ID).GetValue() == "GanghyunLee.SSDStudio"
            command = store.GetValue(pscon.PKEY_AppUserModel_RelaunchCommand).GetValue()
            assert win32api.CommandLineToArgv(command) == [
                str(folder / "ssd-studio.exe"),
                "--data-dir",
                str(data),
                "--port",
                "8080",
            ]
            assert (
                store.GetValue(pscon.PKEY_AppUserModel_RelaunchDisplayNameResource).GetValue()
                == "SSD Studio"
            )
            icon = store.GetValue(pscon.PKEY_AppUserModel_RelaunchIconResource).GetValue()
            assert icon == f"{folder / 'ssd-studio.exe'},-1"
        finally:
            clear()
        assert store.GetValue(pscon.PKEY_AppUserModel_ID).GetValue() is None
        assert store.GetValue(pscon.PKEY_AppUserModel_RelaunchCommand).GetValue() is None
        assert store.GetValue(pscon.PKEY_AppUserModel_RelaunchIconResource).GetValue() is None
    finally:
        win32gui.DestroyWindow(hwnd)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows process creation flags")
def test_server_hides_codex_sdk_processes_only(monkeypatch, tmp_path: Path) -> None:
    from openai_codex import _runtime_requirements, client

    cli = tmp_path / "codex.exe"
    cli.touch()
    launches = []

    def capture(argv, **kwargs):
        launches.append((argv, kwargs))
        raise FileNotFoundError("mock CLI")

    monkeypatch.setattr(subprocess, "Popen", capture)

    async def serve(*, sockets):
        sdk = client.CodexClient(client.CodexConfig(codex_bin=str(cli)))
        with pytest.raises(FileNotFoundError, match="mock CLI"):
            sdk.start()
        probe = _runtime_requirements.CheckoutCapabilities(
            command=(str(cli), "app-server"), cwd=str(tmp_path), env={}
        )
        with pytest.raises(ValueError, match="Could not inspect"):
            _ = probe.fields
        assert subprocess.Popen is capture
        assert len(launches) == 2
        (app, options), (schema, probe_options) = launches
        assert app == [str(cli), "app-server", "--listen", "stdio://"]
        assert options["creationflags"] == subprocess.CREATE_NO_WINDOW
        assert all(options[channel] == subprocess.PIPE for channel in ("stdin", "stdout", "stderr"))
        assert schema[:3] == [str(cli), "app-server", "generate-json-schema"]
        assert probe_options["creationflags"] == subprocess.CREATE_NO_WINDOW

    server = uvicorn.Server(uvicorn.Config("unused"))
    monkeypatch.setattr(server, "serve", serve)
    with entry._bind(0) as sock:
        entry._serve(server, sock)
    assert vars(client)["subprocess"] is subprocess
    assert vars(_runtime_requirements)["subprocess"] is subprocess


@pytest.mark.skipif(sys.platform != "win32", reason="Windows process creation flags")
def test_server_hides_piped_claude_processes(monkeypatch) -> None:
    launches = []
    pipe = asyncio.subprocess.PIPE

    async def start(loop, protocol_factory, program, *args, **kwargs):
        launches.append((program, args, kwargs["creationflags"]))

    monkeypatch.setattr(asyncio.BaseEventLoop, "subprocess_exec", start)

    async def serve(*, sockets):
        loop = asyncio.get_running_loop()
        claude = r"C:\Program Files\Claude\Claude.exe"
        await loop.subprocess_exec(asyncio.SubprocessProtocol, claude, "--version", stdout=pipe)
        await loop.subprocess_exec(
            asyncio.SubprocessProtocol,
            claude,
            "auth",
            "status",
            stdout=pipe,
            creationflags=subprocess.CREATE_NEW_PROCESS_GROUP,
        )
        await loop.subprocess_exec(asyncio.SubprocessProtocol, claude)
        await loop.subprocess_exec(
            asyncio.SubprocessProtocol,
            claude,
            stdout=pipe,
            creationflags=subprocess.CREATE_NEW_CONSOLE,
        )
        await loop.subprocess_exec(asyncio.SubprocessProtocol, "ssh.exe", stdout=pipe)
        assert launches == [
            (claude, ("--version",), subprocess.CREATE_NO_WINDOW),
            (
                claude,
                ("auth", "status"),
                subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW,
            ),
            (claude, (), 0),
            (claude, (), subprocess.CREATE_NEW_CONSOLE),
            ("ssh.exe", (), 0),
        ]

    server = uvicorn.Server(uvicorn.Config("unused"))
    monkeypatch.setattr(server, "serve", serve)
    with entry._bind(0) as sock:
        entry._serve(server, sock)


def test_only_studio_stays_in_main_window_and_external_links_need_user_gesture(monkeypatch) -> None:
    shell = desktop._DesktopWindow(BOOTSTRAP, lambda: None, lambda: False, lambda: None)
    opened: list[str] = []
    monkeypatch.setattr(desktop.webbrowser, "open", opened.append)
    studio = "http://127.0.0.1:8765/"
    preview = "http://localhost:3000/"
    for url in (studio, preview, "file:///C:/Windows", "https://github.com/"):
        navigation = SimpleNamespace(Uri=url, Cancel=False)
        shell.on_navigation(None, navigation)
        assert navigation.Cancel == (url != studio)
    for source, url, user in (
        (studio, BOOTSTRAP, True),
        (studio, "http://localhost:8765/", True),
        (studio, "file:///C:/Windows", True),
        (studio, "https://github.com/", False),
        (preview, "https://github.com/", True),
        (studio, preview, True),
        (studio, "https://github.com/", True),
    ):
        popup = SimpleNamespace(
            OriginalSourceFrameInfo=SimpleNamespace(Source=source),
            Uri=url,
            IsUserInitiated=user,
            Handled=False,
        )
        shell.on_new_window(None, popup)
        assert popup.Handled
    assert opened == [preview, "https://github.com/"]


@pytest.mark.parametrize("startup_timeout_ms", [None, 20_000])
def test_webview_navigation_timeout_respects_shared_startup_budget(startup_timeout_ms) -> None:
    shell = desktop._DesktopWindow(
        BOOTSTRAP,
        lambda: None,
        lambda: False,
        lambda: None,
        startup_timeout_ms=startup_timeout_ms,
    )
    core = MagicMock()
    timer = Mock(Interval=startup_timeout_ms or desktop._INITIALIZATION_TIMEOUT_MS)
    close = Mock()
    shell.timer = timer
    shell.form = SimpleNamespace(Visible=True, Close=close)

    shell.configure_core(core)

    if startup_timeout_ms is None:
        assert timer.Interval == desktop._NAVIGATION_TIMEOUT_MS
        timer.Stop.assert_called_once()
        timer.Start.assert_called_once()
        failure = "화면을 여는 데"
    else:
        assert timer.Interval == startup_timeout_ms
        timer.Stop.assert_not_called()
        timer.Start.assert_not_called()
        failure = "SSD Studio를 시작하는 데"
    core.Navigate.assert_called_once_with(BOOTSTRAP)
    shell.on_timeout()
    assert shell.failure is not None and failure in shell.failure
    close.assert_called_once()


def test_file_drop_only_returns_native_paths_to_studio(tmp_path: Path) -> None:
    shell = desktop._DesktopWindow(BOOTSTRAP, lambda: None, lambda: False, lambda: None)
    core = Mock(Source=BOOTSTRAP)
    request = "studio-file-drop:aa124526-b823-4424-a91b-50205454316e"
    paths = [str(tmp_path / name) for name in ("a.txt", "설계 #.md")]
    files = MagicMock(Count=len(paths))
    files.__iter__.return_value = [SimpleNamespace(Path=path) for path in paths]
    args = SimpleNamespace(
        Source=BOOTSTRAP,
        TryGetWebMessageAsString=Mock(return_value=request),
        AdditionalObjects=files,
    )
    shell.on_file_drop(core, args)
    assert json.loads(core.PostWebMessageAsJson.call_args.args[0]) == {
        "id": request,
        "paths": paths,
    }
    core.reset_mock()
    other = "https://example.com/"
    args.Source = other
    shell.on_file_drop(core, args)
    args.Source, core.Source = BOOTSTRAP, other
    shell.on_file_drop(core, args)
    core.Source = BOOTSTRAP
    files.__iter__.return_value = paths
    shell.on_file_drop(core, args)
    files.__iter__.return_value = [SimpleNamespace(Path=path) for path in paths]
    args.TryGetWebMessageAsString.return_value = paths[0]
    shell.on_file_drop(core, args)
    core.PostWebMessageAsJson.assert_not_called()


def test_popup_cleanup_failure_cannot_prevent_webview_disposal() -> None:
    shell = desktop._DesktopWindow(BOOTSTRAP, lambda: None, lambda: False, lambda: None)
    popup = Mock()
    popup.dispose.side_effect = OSError("window already gone")
    shell.task_notifications = popup
    shell.controller = controller = MagicMock()
    shell.dispose_view()
    controller.Close.assert_called_once()
    assert shell.task_notifications is None


def test_webview_initialization_error_preserves_only_safe_diagnostics() -> None:
    shell = desktop._DesktopWindow(BOOTSTRAP, lambda: None, lambda: False, lambda: None)
    shell.timer = Mock()
    shell.form = SimpleNamespace(Visible=True, Close=Mock())
    error = Mock(HResult=-2147024891, Message=BOOTSTRAP)
    error.GetType.return_value.Name = "UnauthorizedAccessException"

    shell.fail_initialization(error)

    assert shell.failure is not None
    assert "UnauthorizedAccessException, HRESULT 0x80070005" in shell.failure
    assert BOOTSTRAP not in shell.failure


def test_desktop_fallback_uses_ready_server_and_separate_browser_bootstrap(
    monkeypatch, tmp_path: Path
) -> None:
    server = uvicorn.Server(uvicorn.Config("unused"))
    browser_opened = Event()
    browser_url = "http://127.0.0.1:8765/_studio/bootstrap/browser-test"

    def serve(server, sock):
        server.started = True
        assert browser_opened.wait(5)

    def show(
        url,
        profile,
        stop,
        stopped,
        *,
        on_ready,
        startup_timeout_ms,
        relaunch,
        server_stopping,
        renew_url,
    ):
        assert on_ready is startup_timeout_ms is relaunch is None
        assert server.started and not server.should_exit and not stopped()
        assert url == BOOTSTRAP and profile == tmp_path
        raise desktop.DesktopUnavailable("WebView2 unavailable")

    def notify(message, *, offer_browser):
        assert offer_browser and "WebView2 unavailable" in message
        assert str(tmp_path / "studio.log") in message
        assert BOOTSTRAP not in message and browser_url not in message
        return True

    def open_browser(url):
        assert url == browser_url and not server.should_exit
        browser_opened.set()
        return True

    monkeypatch.setattr(entry, "_serve", serve)
    monkeypatch.setattr(entry, "show_window", show)
    monkeypatch.setattr(entry, "notify", notify)
    monkeypatch.setattr(entry, "_open_browser", open_browser)
    with entry._bind(0) as sock:
        assert (
            entry._serve_desktop(
                server, sock, BOOTSTRAP, browser_url, tmp_path, tmp_path / "studio.log"
            )
            == 0
        )
    assert server.should_exit and browser_opened.is_set()
