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
from ssd_studio import desktop, taskbar, update_launcher

BOOTSTRAP = "http://127.0.0.1:8765/_studio/bootstrap/desktop-test"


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
