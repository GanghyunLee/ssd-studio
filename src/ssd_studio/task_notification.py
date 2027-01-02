"""Non-activating Windows desktop notifications on the Studio UI thread."""

from __future__ import annotations

import ctypes
import json
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from typing import Any

_DEFAULT_GUI_FONT = 17


@dataclass(frozen=True)
class Completion:
    id: int
    heading: str
    title: str


def parse_completions(message: str) -> tuple[int, list[Completion]] | None:
    prefix = "studio-completions:"
    if not message.startswith(prefix):
        return None
    payload = json.loads(message[len(prefix) :])
    if not isinstance(payload, dict) or type(payload.get("revision")) is not int:
        raise ValueError("Expected completion revision")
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
    return payload["revision"], items


class TaskNotifications:
    def __init__(self, action: Callable[[str, int], None], failed: Callable[[], None]) -> None:
        import win32api  # pyright: ignore[reportMissingImports]
        import win32con  # pyright: ignore[reportMissingImports]
        import win32gui  # pyright: ignore[reportMissingImports]

        self.api = win32api
        self.con = win32con
        self.gui = win32gui
        self.action = action
        self.failed = failed
        self.window = 0
        self.items: list[Completion] = []
        self.controls: dict[int, tuple[str, int]] = {}
        self.offset = 0
        self.visible_rows = 0
        self.dpi = 96
        window_class: Any = win32gui.WNDCLASS()
        window_class.hInstance = self.instance = win32api.GetModuleHandle(None)
        window_class.lpszClassName = f"SSDStudioTaskNotification{id(self)}"
        window_class.lpfnWndProc = self.window_proc
        window_class.hbrBackground = win32con.COLOR_WINDOW + 1
        window_class.hCursor = win32gui.LoadCursor(None, win32con.IDC_ARROW)
        self.atom = win32gui.RegisterClass(window_class)

    def scaled(self, value: int) -> int:
        return round(value * self.dpi / 96)

    def show(self, items: list[Completion], owner: int, dpi: int) -> None:
        if items == self.items:
            return
        previous_first = self.items[0] if self.items else None
        offset = self.offset if items and items[0] == previous_first else 0
        self.clear()
        if not items:
            return
        gui, con = self.gui, self.con
        target = gui.GetForegroundWindow() or owner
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
        width = self.scaled(394)
        if scroll:
            metrics = getattr(ctypes.windll.user32, "GetSystemMetricsForDpi", None)
            width += metrics(con.SM_CXVSCROLL, self.dpi) if metrics else self.scaled(17)
        height = self.scaled(80) * self.visible_rows + self.scaled(8)
        self.window = gui.CreateWindowEx(
            con.WS_EX_TOOLWINDOW | con.WS_EX_NOACTIVATE,
            self.atom,
            "SSD Studio",
            con.WS_POPUP | con.WS_BORDER | (con.WS_VSCROLL if scroll else 0),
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
            self.items = items
            self.render()
            gui.SetWindowPos(
                self.window,
                con.HWND_TOPMOST,
                0,
                0,
                0,
                0,
                con.SWP_NOMOVE | con.SWP_NOSIZE | con.SWP_NOACTIVATE | con.SWP_SHOWWINDOW,
            )
        except Exception:
            self.clear()
            raise

    def render(self) -> None:
        gui, con = self.gui, self.con
        for child in self.controls:
            gui.DestroyWindow(child)
        self.controls.clear()
        for row, item in enumerate(self.items[self.offset : self.offset + self.visible_rows]):
            y = row * 80 + 6
            caption = item.heading.replace("&", "&&") + "\r\n" + item.title.replace("&", "&&")
            self.button(caption, (6, y, 258, 73), ("open", item.id), con.BS_MULTILINE)
            self.button("알림 끄기", (268, y, 86, 32), ("disable", item.id))
            self.button("X", (358, y, 29, 32), ("dismiss", item.id))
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

    def button(
        self, text: str, bounds: tuple[int, int, int, int], action: tuple[str, int], style: int = 0
    ) -> None:
        gui, con = self.gui, self.con
        x, y, width, height = map(self.scaled, bounds)
        child = gui.CreateWindowEx(
            0,
            "BUTTON",
            text,
            con.WS_CHILD | con.WS_VISIBLE | style,
            x,
            y,
            width,
            height,
            self.window,
            0,
            self.instance,
            None,
        )
        self.controls[child] = action
        gui.SendMessage(child, con.WM_SETFONT, gui.GetStockObject(_DEFAULT_GUI_FONT), 1)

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
        if message == self.con.WM_VSCROLL:
            try:
                self.scroll(wparam)
            except Exception:
                with suppress(Exception):
                    self.clear()
                with suppress(Exception):
                    self.failed()
            return 0
        if message == self.con.WM_COMMAND and self.api.HIWORD(wparam) == self.con.BN_CLICKED:
            action = self.controls.get(lparam)
            if action:
                self.action(*action)
                return 0
        result: int = self.gui.DefWindowProc(window, message, wparam, lparam)
        return result

    def clear(self) -> None:
        self.items = []
        self.controls.clear()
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
