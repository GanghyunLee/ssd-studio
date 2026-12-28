"""Keep the packaged Windows desktop app grouped across versioned ZIP directories."""

from __future__ import annotations

import logging
import subprocess
from collections.abc import Callable
from contextlib import suppress

_LOG = logging.getLogger(__name__)
APP_ID = "GanghyunLee.SSDStudio"


def set_process_id() -> None:
    try:
        from win32com.shell import shell  # pyright: ignore[reportMissingImports, reportMissingModuleSource]

        shell.SetCurrentProcessExplicitAppUserModelID(APP_ID)
    except Exception:
        _LOG.warning("Windows 작업 표시줄 앱 ID를 지정하지 못했습니다.", exc_info=True)


def bind_window(hwnd: int, command: list[str]) -> Callable[[], None] | None:
    """Set relaunch properties before the window ID and release them before HWND destruction."""
    try:
        import pythoncom  # pyright: ignore[reportMissingImports]
        from win32com.propsys import propsys, pscon  # pyright: ignore[reportMissingImports, reportMissingModuleSource]

        store = propsys.SHGetPropertyStoreForWindow(hwnd, propsys.IID_IPropertyStore)
        properties = (
            (pscon.PKEY_AppUserModel_RelaunchCommand, subprocess.list2cmdline(command)),
            (pscon.PKEY_AppUserModel_RelaunchDisplayNameResource, "SSD Studio"),
            # PyInstaller embeds the GUI icon as RT_GROUP_ICON resource 1.
            (pscon.PKEY_AppUserModel_RelaunchIconResource, f"{command[0]},-1"),
            (pscon.PKEY_AppUserModel_ID, APP_ID),
        )

        def clear() -> None:
            for key, _ in reversed(properties):
                with suppress(Exception):
                    store.SetValue(key, propsys.PROPVARIANTType(None, pythoncom.VT_EMPTY))

        try:
            for key, value in properties:
                store.SetValue(key, propsys.PROPVARIANTType(value, pythoncom.VT_LPWSTR))
        except Exception:
            clear()
            raise
        return clear
    except Exception:
        _LOG.warning("Windows 작업 표시줄 재실행 정보를 지정하지 못했습니다.", exc_info=True)
        return None
