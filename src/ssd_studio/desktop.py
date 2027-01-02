"""Windows desktop shell for the loopback Studio app."""

from __future__ import annotations

import ctypes
import json
import logging
import os
import re
import signal
import sys
import time
import webbrowser
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from ssd_studio import __version__, taskbar
from ssd_studio.display_recovery import DisplayRecovery
from ssd_studio.services.paths import make_private_dir
from ssd_studio.task_notification import Completion, TaskNotifications, parse_completions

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
    server_stopping: Callable[[], bool],
    renew_url: Callable[[], str] | None,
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
        shell = _DesktopWindow(
            url,
            stop_server,
            server_stopped,
            restore_path,
            on_ready,
            startup_timeout_ms=startup_timeout_ms,
            relaunch=relaunch,
        )
        shell.server_stopping = server_stopping
        shell.renew_url = renew_url
        shell.profile = profile.resolve()
        shell.run()
        if shell.failure:
            raise DesktopUnavailable(shell.failure)
    except DesktopUnavailable:
        raise
    except Exception as exc:
        raise DesktopUnavailable(f"내장 창을 시작할 수 없다 ({_error_details(exc)}).") from None
    finally:
        restore_path()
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

        self.server_stopping = server_stopped
        self.renew_url: Callable[[], str] | None = None
        self.controller: Any = None
        self.creation: Any = None
        self.recovery: DisplayRecovery | None = None
        self.task_notifications: TaskNotifications | None = None
        self.notification_revision = 0
        self.profile: Path
        self.rebuilding = False
        self.offer_rebuild = False
        self.retry_rebuild = False
        self.confirming = False
        self.key_held = False
        self.auto_recovery = True
        self.recovery_paused = False
        self.recovery_attempts: list[float] = []
        self.recovery_result = "기록 없음"

    def run(self) -> None:
        # pywebview's EdgeChrome calls EnsureCoreWebView2Async(None) in its constructor.
        # Own the STA and the controller so exclusivity is set before the first WebView.
        from System.Threading import ApartmentState, Thread, ThreadStart  # pyright: ignore[reportMissingImports]

        def start() -> None:
            try:
                self.configure()
                self.forms.Application.Run(self.form)
            except Exception as exc:
                self.failure = f"내장 창 초기화 실패 ({_error_details(exc)})."
            finally:
                if not self.closed and hasattr(self, "form"):
                    self.dispose_view()
                    self.form.Dispose()

        ctypes.WinDLL("user32").SetProcessDPIAware()
        thread = Thread(ThreadStart(start))
        thread.SetApartmentState(ApartmentState.STA)
        with console_shutdown(self.stop_server):
            thread.Start()
            while thread.IsAlive:
                thread.Join(500)

    def configure(self) -> None:
        from System.Drawing import Icon, Size  # pyright: ignore[reportMissingImports]
        from System.Windows import Forms  # pyright: ignore[reportMissingImports]

        self.forms = Forms
        self.form = Forms.Form()
        self.form.Text = f"{_TITLE} · 시작 중"
        self.form.StartPosition = Forms.FormStartPosition.CenterScreen
        scale = getattr(self.form, "DeviceDpi", 96) / 96
        self.form.Size = Size(int(1280 * scale), int(840 * scale))
        self.form.MinimumSize = Size(int(720 * scale), int(480 * scale))
        with suppress(Exception):
            self.form.Icon = Icon.ExtractAssociatedIcon(sys.executable)
        self.form.FormClosing += self.on_closing
        self.form.Resize += self.resize
        self.form.Move += self.move
        self.form.Activated += self.focus
        self.form.KeyDown += self.key_down
        self.form.KeyUp += self.key_up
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
        self.begin_creation()

    def begin_creation(self) -> None:
        from Microsoft.Web.WebView2.Core import (  # pyright: ignore[reportMissingImports]
            CoreWebView2Environment,
            CoreWebView2EnvironmentOptions,
        )

        options = CoreWebView2EnvironmentOptions()
        options.AdditionalBrowserArguments = "--disable-features=ElasticOverscroll"
        options.ExclusiveUserDataFolderAccess = True
        if not options.ExclusiveUserDataFolderAccess:
            raise RuntimeError("WebView2 exclusive profile unavailable")
        self.creating_environment = True
        self.creation = CoreWebView2Environment.CreateAsync(None, str(self.profile), options)

    def advance_creation(self) -> None:
        task = self.creation
        if task is None or not task.IsCompleted:
            return
        self.creation = None
        if task.IsFaulted:
            raise task.Exception.GetBaseException()
        if self.creating_environment:
            env = task.Result
            if Path(str(env.UserDataFolder)) != self.profile:
                raise RuntimeError("Unexpected profile")
            self.creating_environment = False
            self.creation = env.CreateCoreWebView2ControllerAsync(self.form.Handle)
            return
        self.controller = task.Result
        self.controller.AcceleratorKeyPressed += self.accelerator
        self.resize()
        self.focus()
        self.configure_core(self.controller.CoreWebView2)

    def resize(self, *_: Any) -> None:
        if self.controller is not None:
            with suppress(Exception):
                self.controller.IsVisible = (
                    self.form.WindowState != self.forms.FormWindowState.Minimized
                )
                self.controller.Bounds = self.form.ClientRectangle

    def move(self, *_: Any) -> None:
        if self.controller is not None:
            with suppress(Exception):
                self.controller.NotifyParentWindowPositionChanged()

    def focus(self, *_: Any) -> None:
        from Microsoft.Web.WebView2.Core import CoreWebView2MoveFocusReason  # pyright: ignore[reportMissingImports]

        if self.controller is not None and self.form == self.forms.Form.ActiveForm:
            with suppress(Exception):
                self.controller.MoveFocus(CoreWebView2MoveFocusReason.Programmatic)

    def accelerator(self, _sender: Any, args: Any) -> None:
        # WebView2 blocks its browser during this callback. Only consume and enqueue.
        if args.VirtualKey != 82:
            return
        if str(args.KeyEventKind) == "KeyUp":
            self.key_held = False
        elif (
            str(args.KeyEventKind) == "KeyDown" and int(self.forms.Control.ModifierKeys) == 0x30000
        ):
            args.Handled = True
            if not args.PhysicalKeyStatus.WasKeyDown:
                self.request_recovery()

    def key_down(self, _sender: Any, args: Any) -> None:
        if args.KeyValue == 82 and args.Control and args.Shift and not args.Alt:
            args.Handled = True
            if not self.key_held:
                self.key_held = True
                self.request_recovery()

    def key_up(self, _sender: Any, args: Any) -> None:
        if args.KeyValue == 82:
            self.key_held = False

    def sync_recovery_key(self) -> None:
        # The modal dialog can consume the release after a native KeyDown.
        if self.key_held:
            import win32api  # pyright: ignore[reportMissingImports]

            self.key_held = bool(win32api.GetAsyncKeyState(82) & 0x8000)

    def request_recovery(self) -> None:
        if self.confirming or self.is_stopping() or self.rebuilding:
            return
        if self.recovery and self.recovery.foreground():
            self.recovery.request()
        elif self.ready and self.recovery is None and self.form == self.forms.Form.ActiveForm:
            self.offer_rebuild = True

    def configure_core(self, core: Any) -> None:
        self.restore_path()
        settings = core.Settings
        settings.AreDevToolsEnabled = False
        settings.AreDefaultContextMenusEnabled = False
        settings.AreBrowserAcceleratorKeysEnabled = False
        settings.IsStatusBarEnabled = False
        settings.IsBuiltInErrorPageEnabled = False
        settings.IsWebMessageEnabled = True
        settings.AreHostObjectsAllowed = False
        core.WebMessageReceived += self.on_file_drop
        core.WebMessageReceived += self.on_completions
        if self.controller is not None:
            settings.UserAgent = f"{settings.UserAgent} SSDStudioDesktop"
            self.recovery = DisplayRecovery(self, core)
            self.recovery.enabled = self.auto_recovery
            self.recovery.silenced = self.recovery_paused
            self.recovery.attempts = self.recovery_attempts
            self.recovery.last_result = self.recovery_result
        core.NavigationStarting += self.on_navigation
        core.NavigationCompleted += self.on_navigated
        core.NewWindowRequested += self.on_new_window
        core.LaunchingExternalUriScheme += self.cancel_request
        core.DownloadStarting += self.cancel_request
        self.navigating = True
        if not self.ready and self.startup_timeout_ms is None:
            self.timer.Stop()
            self.timer.Interval = _NAVIGATION_TIMEOUT_MS
            self.timer.Start()
        core.Navigate(self.url)

    def dispose_view(self) -> None:
        self.dispose_task_notifications()
        if self.recovery:
            # The budget and the user's preferences belong to the window.
            self.auto_recovery = self.recovery.enabled
            self.recovery_paused = self.recovery.silenced
            self.recovery_attempts = self.recovery.attempts
            self.recovery_result = self.recovery.last_result
            self.recovery.close()
            self.recovery = None
        if self.controller is not None:
            with suppress(Exception):
                self.controller.AcceleratorKeyPressed -= self.accelerator
            with suppress(Exception):
                self.controller.Close()
            self.controller = None

    def rebuild(self) -> None:
        if self.renew_url is None or self.is_stopping():
            return
        self.dispose_view()
        self.rebuilding = True
        self.rebuild_deadline = time.monotonic() + 45
        self.url = self.renew_url()
        self.begin_creation()

    def confirm_rebuild(self) -> None:
        self.offer_rebuild = False
        self.confirming = True
        forms = self.forms
        try:
            choice = forms.MessageBox.Show(
                self.form,
                "화면을 다시 열지 못했습니다. 다시 시도하시겠습니까?\n"
                "취소해도 Ctrl+Shift+R로 다시 시도할 수 있습니다.",
                _TITLE,
                forms.MessageBoxButtons.RetryCancel,
                forms.MessageBoxIcon.Warning,
                forms.MessageBoxDefaultButton.Button2,
            )
            self.retry_rebuild = choice == forms.DialogResult.Retry
        finally:
            self.confirming = False
            self.sync_recovery_key()

    def is_stopping(self) -> bool:
        return self.closed or self.stopping or bool(self.failure) or self.server_stopping()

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
        if self.is_stopping():
            return
        if self.recovery:
            self.recovery.navigated(args.IsSuccess)
        self.rebuilding = False
        if self.ready:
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
        if not args.Cancel:
            self.dispose_task_notifications()
        if not args.Cancel and self.recovery:
            self.recovery.navigating()

    def on_completions(self, core: Any, args: Any) -> None:
        try:
            if (
                self.is_stopping()
                or not self.is_studio_origin(str(args.Source))
                or not self.is_studio_origin(str(core.Source))
            ):
                return
            payload = parse_completions(args.TryGetWebMessageAsString())
            if payload is None:
                return
            self.notification_revision, items, theme = payload
        except Exception:
            return
        self.completion_status(core, self.show_completions(items, theme))

    def show_completions(self, items: list[Completion], theme: str) -> bool:
        try:
            if items and self.task_notifications is None:
                self.task_notifications = TaskNotifications(
                    self.completion_action, self.completion_failed
                )
            if self.task_notifications is not None:
                self.task_notifications.show(
                    items, self.form.Handle.ToInt64(), getattr(self.form, "DeviceDpi", 96), theme
                )
        except Exception as exc:
            _LOG.debug("Windows task notification unavailable (%s)", _error_details(exc))
            return False
        # SetWindowPos can synchronously paint and clear a failed popup before show returns.
        popup = self.task_notifications
        return bool(items and popup and popup.shown)

    def refresh_completions(self) -> None:
        popup = self.task_notifications
        if not popup or not popup.needs_refresh() or self.controller is None:
            return
        was_shown = popup.shown
        shown = self.show_completions(popup.items, popup.theme)
        if shown != was_shown:
            try:
                core = self.controller.CoreWebView2
                if self.is_studio_origin(str(core.Source)):
                    self.completion_status(core, shown)
            except Exception as exc:
                _LOG.debug("Windows notification refresh failed (%s)", _error_details(exc))

    def completion_failed(self) -> None:
        if self.controller is not None and not self.is_stopping():
            self.completion_status(self.controller.CoreWebView2, False)

    def completion_status(self, core: Any, shown: bool) -> None:
        try:
            core.PostWebMessageAsJson(
                json.dumps(
                    {
                        "type": "studio-completions-status",
                        "revision": self.notification_revision,
                        "shown": shown,
                    }
                )
            )
        except Exception as exc:
            _LOG.debug("Windows task notification status failed (%s)", _error_details(exc))

    def completion_action(self, action: str, item_id: int) -> None:
        try:
            if self.controller is None or self.is_stopping():
                return
            core = self.controller.CoreWebView2
            if not self.is_studio_origin(str(core.Source)):
                return
            core.PostWebMessageAsJson(
                json.dumps({"type": "studio-completion", "action": action, "id": item_id})
            )
            if action == "open":
                if self.form.WindowState == self.forms.FormWindowState.Minimized:
                    import win32con  # pyright: ignore[reportMissingImports]
                    import win32gui  # pyright: ignore[reportMissingImports]

                    win32gui.ShowWindow(self.form.Handle.ToInt64(), win32con.SW_RESTORE)
                self.form.Activate()
        except Exception as exc:
            _LOG.debug("Windows task notification action failed (%s)", _error_details(exc))

    def dispose_task_notifications(self) -> None:
        popup, self.task_notifications = self.task_notifications, None
        if popup is not None:
            try:
                popup.dispose()
            except Exception as exc:
                _LOG.debug("Windows notification cleanup failed (%s)", _error_details(exc))

    def on_file_drop(self, core: Any, args: Any) -> None:
        try:
            if not self.is_studio_origin(str(args.Source)) or not self.is_studio_origin(
                str(core.Source)
            ):
                return
            request = args.TryGetWebMessageAsString()
            if not re.fullmatch(r"studio-file-drop:[0-9a-f-]{36}", request):
                return
            files = args.AdditionalObjects
            if files is None or not 1 <= files.Count <= 100:
                return
            # Only native File objects carry a path. Never resolve a path from message text.
            paths = [file.Path for file in files]
            if not all(isinstance(path, str) and os.path.isabs(path) for path in paths):
                return
            core.PostWebMessageAsJson(json.dumps({"id": request, "paths": paths}))
        except Exception:
            # A malformed message or an older runtime must not interrupt the UI thread.
            _LOG.debug("WebView2 file drop unavailable")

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
        if self.recovery and url == f"{self.origin[0]}://{self.origin[1]}/_studio/display-recovery":
            self.recovery.settings_requested = True
            return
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

    def on_closing(self, _sender: Any, args: Any) -> None:
        if self.server_stopped() or self.failure:
            return
        args.Cancel = True
        if self.confirming or self.is_stopping():
            return
        self.confirming = True
        try:
            self.confirm_close()
        finally:
            self.confirming = False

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
        self.form.Enabled = False
        self.timer.Stop()
        self.stop_server()
        return False

    def finish_close(self, *_: Any) -> None:
        if self.closed:
            return
        if self.server_stopped():
            if self.recovery and self.recovery.dialog is not None:
                self.recovery.dialog.Close()
                return
            self.form.Close()
            return
        if self.is_stopping() or self.confirming:
            return
        try:
            if self.offer_rebuild:
                self.confirm_rebuild()
                return
            if self.retry_rebuild:
                self.retry_rebuild = False
                self.rebuild()
                return
            if self.rebuilding and time.monotonic() >= self.rebuild_deadline:
                raise TimeoutError
            self.advance_creation()
            if self.ready and self.recovery:
                self.recovery.tick()
            if self.ready:
                self.refresh_completions()
        except Exception as exc:
            if not self.ready:
                self.fail_initialization(exc)
            elif self.rebuilding:
                self.rebuilding = False
                self.creation = None
                self.dispose_view()
                _LOG.warning("WebView2 rebuild failed %s", _error_details(exc))
                self.offer_rebuild = True
            else:
                _LOG.warning("WebView2 recovery error %s", _error_details(exc))

    def on_closed(self, *_: Any) -> None:
        self.closed = True
        self.dispose_view()
        self.creation = None
        if self.clear_taskbar:
            self.clear_taskbar()
            self.clear_taskbar = None
        self.timer.Stop()
        self.timer.Tick -= self.on_timeout
        self.timer.Dispose()
        self.server_timer.Stop()
        self.server_timer.Tick -= self.finish_close
        self.server_timer.Dispose()
        if not self.failure:
            self.stop_server()
