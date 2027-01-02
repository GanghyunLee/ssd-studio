"""Non-activating Windows desktop notifications on the Studio UI thread."""

from __future__ import annotations

import ctypes
import json
import time
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from typing import Any

_QUNS_BUSY = 2
_QUNS_RUNNING_D3D_FULL_SCREEN = 3
_QUNS_PRESENTATION_MODE = 4


def _shell_busy() -> bool:
    state = ctypes.c_int()
    result = ctypes.windll.shell32.SHQueryUserNotificationState(ctypes.byref(state))
    return result == 0 and state.value in (
        _QUNS_BUSY,
        _QUNS_RUNNING_D3D_FULL_SCREEN,
        _QUNS_PRESENTATION_MODE,
    )


class _DrawItem(ctypes.Structure):
    # DRAWITEMSTRUCT through hDC. The button's DC is already clipped to its bounds.
    _fields_ = [
        ("info", ctypes.c_uint * 4),
        ("state", ctypes.c_uint),
        ("child", ctypes.c_void_p),
        ("dc", ctypes.c_ssize_t),
    ]


@dataclass(frozen=True)
class Completion:
    id: int
    heading: str
    title: str


def parse_completions(message: str) -> tuple[int, list[Completion], str] | None:
    prefix = "studio-completions:"
    if not message.startswith(prefix):
        return None
    payload = json.loads(message[len(prefix) :])
    if not isinstance(payload, dict) or type(payload.get("revision")) is not int:
        raise ValueError("Expected completion revision")
    theme = payload.get("theme", "dark")
    if theme not in ("dark", "light"):
        raise ValueError("Invalid completion theme")
    value = payload.get("items")
    if not isinstance(value, list):
        raise ValueError("Expected completion list")
    items: list[Completion] = []
    ids: set[int] = set()
    for entry in value:
        if not isinstance(entry, dict):
            raise ValueError("Expected completion object")
        number, heading, title = (entry.get(key) for key in ("id", "heading", "title"))
        if (
            type(number) is not int
            or number < 1
            or number in ids
            or not isinstance(heading, str)
            or not isinstance(title, str)
        ):
            raise ValueError("Invalid completion")
        ids.add(number)
        items.append(Completion(number, heading, title))
    return payload["revision"], items, theme


class TaskNotifications:
    def __init__(self, action: Callable[[str, int], None], failed: Callable[[], None]) -> None:
        import win32api  # pyright: ignore[reportMissingImports]
        import win32con  # pyright: ignore[reportMissingImports]
        import win32gui  # pyright: ignore[reportMissingImports]

        from ssd_studio import notification_card

        self.layout = notification_card
        self.hot = 0
        self.api = win32api
        self.con = win32con
        self.gui = win32gui
        self.action = action
        self.failed = failed
        self.window = 0
        self.foreground = 0
        self.next_check = 0.0
        self.items: list[Completion] = []
        self.controls: dict[int, tuple[str, int]] = {}
        self.cards: dict[int, Any] = {}
        self.theme = "dark"
        self.offset = 0
        self.visible_rows = 0
        self.dpi = 96
        window_class: Any = win32gui.WNDCLASS()
        window_class.hInstance = self.instance = win32api.GetModuleHandle(None)
        window_class.lpszClassName = f"SSDStudioTaskNotification{id(self)}"
        window_class.lpfnWndProc = self.window_proc
        window_class.hCursor = win32gui.LoadCursor(None, win32con.IDC_ARROW)
        self.atom = win32gui.RegisterClass(window_class)

    def scaled(self, value: int) -> int:
        return round(value * self.dpi / 96)

    @property
    def shown(self) -> bool:
        # A hidden HWND can survive a failed DestroyWindow until the next cleanup.
        return bool(self.window and self.cards)

    def needs_refresh(self) -> bool:
        # Check app switches on the next UI tick. Also catch toggling fullscreen in place.
        return bool(self.items) and (
            self.gui.GetForegroundWindow() != self.foreground or time.monotonic() >= self.next_check
        )

    def should_defer(self, target: int, owner: int) -> bool:
        # A topmost window can interrupt exclusive fullscreen even with SWP_NOACTIVATE.
        if not target or _shell_busy():
            return True
        if target == owner:
            return False
        gui = self.gui
        try:
            if gui.GetClassName(target) in ("Progman", "WorkerW"):
                return False
            # Borderless games may not register with the shell. Compare client bounds
            # to the whole monitor so ordinary maximized windows still get popups.
            monitor = self.api.MonitorFromWindow(target, self.con.MONITOR_DEFAULTTONEAREST)
            left, top, right, bottom = self.api.GetMonitorInfo(monitor)["Monitor"]
            _, _, width, height = gui.GetClientRect(target)
            x, y = gui.ClientToScreen(target, (0, 0))
            return x <= left and y <= top and x + width >= right and y + height >= bottom
        except self.api.error:
            # The foreground window may disappear during a display switch.
            return True

    def show(self, items: list[Completion], owner: int, dpi: int, theme: str = "dark") -> None:
        if not items:
            self.clear()
            return
        gui, con = self.gui, self.con
        target = self.foreground = gui.GetForegroundWindow()
        self.next_check = time.monotonic() + 1
        if self.should_defer(target, owner):
            self.items, self.theme = items, theme
            self.offset = 0
            self.hide()
            return
        if self.shown and items == self.items:
            if theme != self.theme:
                self.theme = theme
                try:
                    self.render()
                except Exception:
                    self.clear()
                    raise
            return
        previous_first = self.items[0] if self.items else None
        offset = self.offset if items[0] == previous_first else 0
        # Keep the latest list even if window cleanup or creation needs another attempt.
        self.items, self.theme = items, theme
        self.hide()
        monitor = self.api.MonitorFromWindow(target, con.MONITOR_DEFAULTTONEAREST)
        # Foreground applications may be DPI-unaware. Query the monitor in Studio's context.
        x, y = ctypes.c_uint(), ctypes.c_uint()
        result = ctypes.windll.shcore.GetDpiForMonitor(
            ctypes.c_void_p(int(monitor)), 0, ctypes.byref(x), ctypes.byref(y)
        )
        self.dpi = x.value if not result and x.value else dpi
        left, top, right, bottom = self.api.GetMonitorInfo(monitor)["Work"]
        self.visible_rows = min(len(items), max(1, (bottom - top) // self.scaled(160)))
        self.offset = min(offset, len(items) - self.visible_rows)
        scroll = len(items) > self.visible_rows
        width = self.scaled(self.layout.WIDTH)
        if scroll:
            metrics = getattr(ctypes.windll.user32, "GetSystemMetricsForDpi", None)
            width += metrics(con.SM_CXVSCROLL, self.dpi) if metrics else self.scaled(17)
        self.pitch = self.scaled(self.layout.HEIGHT) + self.scaled(self.layout.GAP)
        height = self.pitch * self.visible_rows - self.scaled(self.layout.GAP)
        self.window = gui.CreateWindowEx(
            con.WS_EX_TOOLWINDOW | con.WS_EX_NOACTIVATE,
            self.atom,
            "SSD Studio",
            con.WS_POPUP | (con.WS_VSCROLL if scroll else 0),
            max(left, right - width - self.scaled(12)),
            max(top, bottom - height - self.scaled(12)),
            width,
            height,
            0,
            0,
            self.instance,
            None,
        )
        try:
            self.shape(width, height)
            self.render()
            if gui.GetForegroundWindow() != target or self.should_defer(target, owner):
                self.hide()
                return
            gui.SetWindowPos(
                self.window,
                con.HWND_TOPMOST,
                0,
                0,
                0,
                0,
                con.SWP_NOMOVE | con.SWP_NOSIZE | con.SWP_NOACTIVATE | con.SWP_SHOWWINDOW,
            )
        except (self.api.error, OSError):
            self.hide()
            raise
        except Exception:
            self.clear()
            raise

    def shape(self, width: int, height: int) -> None:
        # Leave the desktop (and clicks) visible between cards.
        gui = self.gui
        edge = self.scaled(self.layout.WIDTH)
        bounds = (edge, 0, width, height)
        region = gui.CreateRectRgnIndirect(bounds)  # pyright: ignore[reportArgumentType]
        diameter = self.scaled(20)
        for y in range(0, height, self.pitch):
            row = gui.CreateRoundRectRgn(
                0, y, edge + 1, y + self.scaled(self.layout.HEIGHT) + 1, diameter, diameter
            )
            gui.CombineRgn(region, region, row, self.con.RGN_OR)
        gui.SetWindowRgn(self.window, region, True)
        region.Detach()  # Windows owns the region after SetWindowRgn.

    def release_cards(self) -> None:
        if self.hot:
            ctypes.windll.user32.KillTimer(ctypes.c_void_p(self.window), 1)
            self.hot = 0
        for bitmap in self.cards.values():
            bitmap.Dispose()
        self.cards.clear()

    def render(self) -> None:
        gui, con = self.gui, self.con
        for child in self.controls:
            gui.DestroyWindow(child)
        self.controls.clear()
        self.release_cards()
        for row, item in enumerate(self.items[self.offset : self.offset + self.visible_rows]):
            self.cards[item.id] = self.layout.card(
                self.scaled(self.layout.WIDTH),
                self.scaled(self.layout.HEIGHT),
                self.theme,
                item.heading,
                item.title,
            )
            self.button(f"{item.heading} {item.title}", row, ("open", item.id))
            self.button("작업 완료 알림 끄기", row, ("disable", item.id))
            self.button("완료 알림 닫기", row, ("dismiss", item.id))
        gui.InvalidateRect(self.window, None, False)
        if len(self.items) > self.visible_rows:
            gui.SetScrollInfo(
                self.window,
                con.SB_VERT,
                (
                    con.SIF_RANGE | con.SIF_PAGE | con.SIF_POS,
                    0,
                    len(self.items) - 1,
                    self.visible_rows,
                    self.offset,
                    0,
                ),
                True,
            )

    def button(self, text: str, row: int, action: tuple[str, int]) -> None:
        gui, con = self.gui, self.con
        x, y, width, height = self.layout.BUTTONS[action[0]]
        left, top = self.scaled(x), self.scaled(y)
        child = gui.CreateWindowEx(
            0,
            "BUTTON",
            text.replace("&", "&&"),
            con.WS_CHILD | con.WS_VISIBLE | con.BS_OWNERDRAW,
            left,
            top + row * self.pitch,
            self.scaled(x + width) - left,
            self.scaled(y + height) - top,
            self.window,
            0,
            self.instance,
            None,
        )
        self.controls[child] = action

    def hover(self, child: int) -> None:
        # Buttons forward WM_SETCURSOR to the parent, but not WM_MOUSELEAVE.
        # Check for exit only while a button is highlighted.
        if child == self.hot:
            return
        for button in (self.hot, child):
            if button:
                self.gui.InvalidateRect(button, None, False)  # pyright: ignore[reportArgumentType]
        self.hot = child
        if child:
            ctypes.windll.user32.SetTimer(ctypes.c_void_p(self.window), 1, 80, None)
        else:
            ctypes.windll.user32.KillTimer(ctypes.c_void_p(self.window), 1)

    def draw(self, window: int, message: int, wparam: int, lparam: int) -> None:
        if message == self.con.WM_DRAWITEM:
            item = _DrawItem.from_address(lparam)
            action = self.controls.get(item.child)
            if action:
                name, key = action
                x, y, _, _ = map(self.scaled, self.layout.BUTTONS[name])
                bitmap = self.cards[key]
                if item.child == self.hot or item.state & self.con.ODS_SELECTED:
                    entry = self.items[self.offset + list(self.cards).index(key)]
                    with self.layout.card(
                        bitmap.Width, bitmap.Height, self.theme, entry.heading, entry.title, name
                    ) as pressed:
                        self.layout.paint(item.dc, pressed, -x, -y)
                else:
                    self.layout.paint(item.dc, bitmap, -x, -y)
            return
        dc, ps = wparam, None
        if message == self.con.WM_PAINT:
            dc, ps = self.gui.BeginPaint(window)  # pyright: ignore[reportCallIssue]
        try:
            for row, bitmap in enumerate(self.cards.values()):
                self.layout.paint(dc, bitmap, 0, row * self.pitch)
        finally:
            if ps is not None:
                self.gui.EndPaint(window, ps)

    def scroll(self, wparam: int) -> None:
        con = self.con
        operation = self.api.LOWORD(wparam)
        maximum = len(self.items) - self.visible_rows
        destinations = {
            con.SB_LINEUP: self.offset - 1,
            con.SB_LINEDOWN: self.offset + 1,
            con.SB_PAGEUP: self.offset - self.visible_rows,
            con.SB_PAGEDOWN: self.offset + self.visible_rows,
            con.SB_TOP: 0,
            con.SB_BOTTOM: maximum,
        }
        if operation in (con.SB_THUMBPOSITION, con.SB_THUMBTRACK):
            info: Any = self.gui.GetScrollInfo(self.window, con.SB_VERT, con.SIF_TRACKPOS)
            position = info[5]
        else:
            position = destinations.get(operation, self.offset)
        offset = min(maximum, max(0, position))
        if offset != self.offset:
            self.offset = offset
            self.render()

    def window_proc(self, window: int, message: int, wparam: int, lparam: int) -> int:
        if message == self.con.WM_MOUSEACTIVATE:
            return self.con.MA_NOACTIVATE
        if message == self.con.WM_SETCURSOR and wparam in self.controls:
            self.hover(wparam)
            self.gui.SetCursor(self.gui.LoadCursor(None, self.con.IDC_HAND))
            return 1
        if message == self.con.WM_TIMER and wparam == 1:
            if self.hot and self.gui.WindowFromPoint(self.gui.GetCursorPos()) != self.hot:
                self.hover(0)
            return 0
        if message in (
            self.con.WM_VSCROLL,
            self.con.WM_PAINT,
            self.con.WM_PRINTCLIENT,
            self.con.WM_DRAWITEM,
        ):
            try:
                if message == self.con.WM_VSCROLL:
                    self.scroll(wparam)
                else:
                    self.draw(window, message, wparam, lparam)
            except Exception:
                with suppress(Exception):
                    self.clear()
                with suppress(Exception):
                    self.failed()
            return int(message == self.con.WM_DRAWITEM)
        if message == self.con.WM_COMMAND and self.api.HIWORD(wparam) == self.con.BN_CLICKED:
            action = self.controls.get(lparam)
            if action:
                self.action(*action)
                return 0
        result: int = self.gui.DefWindowProc(window, message, wparam, lparam)
        return result

    def clear(self) -> None:
        self.items = []
        self.hide()

    def hide(self) -> None:
        self.controls.clear()
        self.release_cards()
        if self.window:
            if self.gui.IsWindow(self.window):
                # Do not leave a topmost popup in view if destruction fails.
                self.gui.ShowWindow(self.window, self.con.SW_HIDE)
                self.gui.DestroyWindow(self.window)
            self.window = 0

    def dispose(self) -> None:
        try:
            self.clear()
        finally:
            self.gui.UnregisterClass(self.atom, self.instance)
