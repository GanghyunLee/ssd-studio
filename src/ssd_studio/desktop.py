"""Windows desktop shell for the loopback Studio app."""

from __future__ import annotations

import ctypes
import logging
import os
import signal
import sys
import webbrowser
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from ssd_studio import __version__, taskbar
from ssd_studio.services.paths import make_private_dir

_LOG = logging.getLogger(__name__)
_TITLE = f"SSD Studio v{__version__}"
_INITIALIZATION_TIMEOUT_MS = 45_000
_NAVIGATION_TIMEOUT_MS = 20_000
# Microsoft Evergreen Runtime client ID, shared by the machine and user installations.
_RUNTIME_KEY = r"SOFTWARE\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"


class DesktopUnavailable(RuntimeError):
    """The launcher can offer to open the already running server in a browser."""


def notify(message: str, *, offer_browser: bool = False, information: bool = False) -> bool:
    if sys.platform != "win32":
        return False
    # MB_SETFOREGROUND plus Yes/No (default No) or OK with the chosen icon.
    buttons = 0x124 if offer_browser else 0x40 if information else 0x10
    flags = 0x10000 | buttons
    return ctypes.WinDLL("user32").MessageBoxW(None, message, _TITLE, flags) == 6


@contextmanager
def console_shutdown(stop_server: Callable[[], None]) -> Iterator[None]:
    """Handle console interrupts after WinForms and the CLR have installed their handlers."""
    if sys.platform != "win32":
        yield
        return
    from ctypes import wintypes

    handler_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.DWORD)
    register = ctypes.WinDLL("kernel32").SetConsoleCtrlHandler
    register.argtypes = [ctypes.c_void_p, wintypes.BOOL]
    register.restype = wintypes.BOOL

    @handler_type
    def handle(event: int) -> bool:
        if event in (0, 1):  # CTRL_C_EVENT, CTRL_BREAK_EVENT
            stop_server()
            return True
        return False

    # The process can inherit a Ctrl+C ignore flag from its launcher.
    register(None, False)
    registered = register(handle, True)
    try:
        yield
    finally:
        if registered:
            register(handle, False)


def _has_runtime() -> bool:
    import winreg

    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        try:
            with winreg.OpenKey(
                hive, _RUNTIME_KEY, 0, winreg.KEY_READ | winreg.KEY_WOW64_32KEY
            ) as key:
                version, _ = winreg.QueryValueEx(key, "pv")
                if isinstance(version, str) and version and version != "0.0.0.0":
                    return True
        except OSError:
            continue
    return False


def show_window(
    url: str,
    profile: Path,
    stop_server: Callable[[], None],
    server_stopped: Callable[[], bool],
    on_ready: Callable[[], None] | None = None,
    *,
    startup_timeout_ms: int | None = None,
    relaunch: list[str] | None = None,
) -> None:
    if not _has_runtime():
        raise DesktopUnavailable(
            "Microsoft Edge WebView2 Evergreen Runtime을 찾을 수 없다. "
            "Microsoft에서 런타임을 설치한 뒤 SSD Studio를 다시 실행해야 한다."
        )

    original_sigint = signal.getsignal(signal.SIGINT)
    original_path = os.environ.get("PATH", "")

    def restore_path() -> None:
        # pywebview adds its SDK loaders to PATH on import. Keep them out of Studio's children.
        os.environ["PATH"] = original_path

    try:
        import webview
        from webview.guilib import initialize

        # Even gui="edgechromium" can select legacy MSHTML in pywebview 6.2.1.
        backend = initialize("edgechromium")
        if backend is None or backend.renderer != "edgechromium":
            raise DesktopUnavailable(
                "WebView2를 사용할 수 없다. .NET Framework 4.6.2 이상이 필요하다."
            )
        webview.settings["ALLOW_FILE_URLS"] = False
        try:
            make_private_dir(profile)
        except OSError as exc:
            raise DesktopUnavailable(
                f"WebView2 프로필 폴더를 준비할 수 없다 ({_error_details(exc)})."
            ) from None
        window = webview.create_window(
            f"{_TITLE} · 시작 중", width=1280, height=840, min_size=(720, 480)
        )
        if window is None:
            raise DesktopUnavailable("pywebview 창을 만들지 못했다.")
        shell = _DesktopWindow(
            url,
            stop_server,
            server_stopped,
            restore_path,
            on_ready,
            startup_timeout_ms=startup_timeout_ms,
            relaunch=relaunch,
        )
        window.events.before_show += shell.configure
        window.events.closing += shell.confirm_close
        webview.start(gui="edgechromium", private_mode=False, storage_path=str(profile))
        if shell.failure:
            raise DesktopUnavailable(shell.failure)
    except DesktopUnavailable:
        raise
    except Exception as exc:
        raise DesktopUnavailable(f"내장 창을 시작할 수 없다 ({_error_details(exc)}).") from None
    finally:
        restore_path()
        # pywebview installs its own handler. A browser fallback uses the console handler again.
        signal.signal(signal.SIGINT, original_sigint)


def _error_details(error: Any) -> str:
    # Exception messages can contain the bootstrap URL. Expose only the type and error code.
    hresult = getattr(error, "HResult", None)
    name = error.GetType().Name if isinstance(hresult, int) else type(error).__name__
    if isinstance(hresult, int):
        return f"{name}, HRESULT 0x{hresult & 0xFFFFFFFF:08X}"
    winerror = getattr(error, "winerror", None)
    return f"{name}, Windows 오류 {winerror}" if isinstance(winerror, int) else name


class _DesktopWindow:
    def __init__(
        self,
        url: str,
        stop_server: Callable[[], None],
        server_stopped: Callable[[], bool],
        restore_path: Callable[[], None],
        on_ready: Callable[[], None] | None = None,
        *,
        startup_timeout_ms: int | None = None,
        relaunch: list[str] | None = None,
    ) -> None:
        self.relaunch = relaunch
        self.clear_taskbar: Callable[[], None] | None = None
        self.url = url
        studio = urlsplit(url)
        self.origin = (studio.scheme, studio.netloc)
        self.port = studio.port
        self.stop_server = stop_server
        self.server_stopped = server_stopped
        self.restore_path = restore_path
        self.on_ready = on_ready
        self.startup_timeout_ms = startup_timeout_ms
        self.failure: str | None = None
        self.navigating = False
        self.ready = False
        self.stopping = False
        self.closed = False

    def configure(self, window: Any) -> None:
        """Runs synchronously on the WinForms STA, before any page is given to WebView2."""
        # Loaded dynamically by pythonnet, and referenced by pywebview's WinForms backend.
        from System.Windows import Forms  # pyright: ignore[reportMissingImports]

        self.form = window.native
        self.forms = Forms
        self.timer = Forms.Timer()
        self.timer.Interval = self.startup_timeout_ms or _INITIALIZATION_TIMEOUT_MS
        self.timer.Tick += self.on_timeout
        self.server_timer = Forms.Timer()
        self.server_timer.Interval = 100
        self.server_timer.Tick += self.finish_close
        self.form.FormClosed += self.on_closed
        if self.relaunch:
            self.clear_taskbar = taskbar.bind_window(self.form.Handle.ToInt64(), self.relaunch)
        self.timer.Start()
        self.server_timer.Start()
        try:
            browser = self.form.browser
            control = browser.webview
            # pywebview 6.2.1 wires up its bridge even without js_api. Replace the ready
            # callback and detach both bridge handlers before passing the URL to the engine.
            control.CoreWebView2InitializationCompleted -= browser.on_webview_ready
            control.NavigationCompleted -= browser.on_navigation_completed
            control.WebMessageReceived -= browser.on_script_notify
            control.CoreWebView2InitializationCompleted += self.on_initialized
            if control.CoreWebView2 is not None:
                self.configure_core(control.CoreWebView2)
            else:
                # A fast failure can precede before_show. Ensure again with our handler attached.
                initialization = control.EnsureCoreWebView2Async(None)
                if initialization.IsFaulted and self.failure is None:
                    self.fail_initialization(initialization.Exception.GetBaseException())
        except Exception as exc:
            self.fail(f"WebView2 보호 설정을 적용하지 못했다 ({_error_details(exc)}).")

    def configure_core(self, core: Any) -> None:
        self.restore_path()
        settings = core.Settings
        settings.AreDevToolsEnabled = False
        settings.AreDefaultContextMenusEnabled = False
        settings.AreBrowserAcceleratorKeysEnabled = False
        settings.IsStatusBarEnabled = False
        settings.IsBuiltInErrorPageEnabled = False
        settings.IsWebMessageEnabled = False
        settings.AreHostObjectsAllowed = False
        core.NavigationStarting += self.on_navigation
        core.NavigationCompleted += self.on_navigated
        core.NewWindowRequested += self.on_new_window
        core.LaunchingExternalUriScheme += self.cancel_request
        core.DownloadStarting += self.cancel_request
        self.navigating = True
        if self.startup_timeout_ms is None:
            self.timer.Stop()
            self.timer.Interval = _NAVIGATION_TIMEOUT_MS
            self.timer.Start()
        core.Navigate(self.url)

    def on_initialized(self, sender: Any, args: Any) -> None:
        if self.closed or self.stopping or self.failure or self.navigating:
            return
        try:
            if not args.IsSuccess:
                self.fail_initialization(args.InitializationException)
                return
            self.configure_core(sender.CoreWebView2)
        except Exception as exc:
            self.fail(f"WebView2를 시작하지 못했다 ({_error_details(exc)}).")

    def on_timeout(self, *_: Any) -> None:
        if self.ready or self.closed or self.stopping or self.failure:
            return
        if self.navigating and self.startup_timeout_ms is not None:
            reason = "WebView2에서 SSD Studio를 시작하는 데 시간이 초과되었다"
        elif self.navigating:
            reason = "WebView2에서 SSD Studio 화면을 여는 데 시간이 초과되었다"
        else:
            reason = "WebView2 엔진 초기화 시간이 초과되었다"
        self.fail(f"{reason} ({self.timer.Interval // 1000}초).")

    def on_navigated(self, _sender: Any, args: Any) -> None:
        if self.ready or self.closed or self.stopping or self.failure:
            return
        if not args.IsSuccess:
            self.fail(f"WebView2에서 SSD Studio 화면을 열지 못했다 ({args.WebErrorStatus}).")
            return
        self.ready = True
        self.timer.Stop()
        self.form.Text = _TITLE
        if self.on_ready is not None:
            try:
                self.on_ready()
            except OSError:
                self.fail("새 버전의 시작 확인을 기록하지 못했습니다.")

    def on_navigation(self, _sender: Any, args: Any) -> None:
        args.Cancel = not self.is_studio_origin(str(args.Uri))

    def on_new_window(self, _sender: Any, args: Any) -> None:
        args.Handled = True
        frame = args.OriginalSourceFrameInfo
        if (
            not args.IsUserInitiated
            or frame is None
            or not self.is_studio_origin(str(frame.Source))
        ):
            return
        url = str(args.Uri)
        if self.can_open_externally(url):
            try:
                webbrowser.open(url)
            except OSError:
                _LOG.warning("기본 브라우저에서 외부 링크를 열지 못했다.")

    def is_studio_origin(self, url: str) -> bool:
        try:
            address = urlsplit(url)
            return (address.scheme, address.netloc) == self.origin
        except ValueError:
            return False

    def can_open_externally(self, url: str) -> bool:
        try:
            address = urlsplit(url)
            port = address.port or (443 if address.scheme == "https" else 80)
            return (
                address.scheme in {"https", "http"}
                and bool(address.hostname)
                and address.username is None
                and not (address.hostname in {"127.0.0.1", "localhost"} and port == self.port)
            )
        except ValueError:
            return False

    def cancel_request(self, _sender: Any, args: Any) -> None:
        args.Cancel = True

    def fail(self, reason: str) -> None:
        self.failure = reason
        self.timer.Stop()
        if self.form.Visible:
            self.close_failed_window()
        else:
            self.form.Shown += self.close_failed_window

    def fail_initialization(self, error: Any) -> None:
        self.fail(f"WebView2 초기화 실패 ({_error_details(error)}).")

    def close_failed_window(self, *_: Any) -> None:
        self.form.Close()

    def confirm_close(self) -> bool:
        if self.failure or self.server_stopped():
            return True
        if self.stopping:
            return False
        if self.navigating:
            forms = self.forms
            decision = forms.MessageBox.Show(
                self.form,
                "SSD Studio를 닫으면 터미널과 실행 중인 작업이 종료됩니다. 계속하시겠습니까?",
                _TITLE,
                forms.MessageBoxButtons.YesNo,
                forms.MessageBoxIcon.Warning,
                forms.MessageBoxDefaultButton.Button2,
            )
            if decision != forms.DialogResult.Yes:
                return False
        self.stopping = True
        self.form.Text = f"{_TITLE} · 종료 중"
        self.form.webview.Enabled = False
        self.timer.Stop()
        self.stop_server()
        return False

    def finish_close(self, *_: Any) -> None:
        if self.server_stopped():
            self.form.Close()

    def on_closed(self, *_: Any) -> None:
        self.closed = True
        if self.clear_taskbar:
            self.clear_taskbar()
            self.clear_taskbar = None
        self.timer.Stop()
        self.timer.Dispose()
        self.server_timer.Stop()
        self.server_timer.Dispose()
        if not self.failure:
            self.stop_server()
