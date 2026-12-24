"""Open a verified path on the Windows desktop running Studio."""

import os
import sys
from pathlib import Path
from typing import Literal
from urllib.parse import quote

from ssd_studio.errors import UnavailableError, UnsupportedError

PathApp = Literal["explorer", "vscode"]


def require_windows() -> None:
    if sys.platform != "win32":
        raise UnsupportedError("외부 앱에서 열기는 Windows에서만 사용할 수 있습니다.")


def open_path(path: Path, app: PathApp, *, directory: bool) -> None:
    if app == "vscode":
        encoded = quote(path.as_posix(), safe="/:")
        if not encoded.startswith("/"):
            encoded = "/" + encoded
        try:
            os.startfile(f"vscode://file{encoded}")
        except OSError as exc:
            raise UnavailableError("VS Code를 열 수 없습니다. VS Code 설치를 확인하세요.") from exc
    elif directory:
        try:
            os.startfile(path, "explore")
        except OSError as exc:
            raise UnavailableError("파일 탐색기를 열 수 없습니다.") from exc
    else:
        _select_in_explorer(path)


def _select_in_explorer(path: Path) -> None:
    import pythoncom  # pyright: ignore[reportMissingImports]
    import pywintypes  # pyright: ignore[reportMissingImports]
    from win32com.shell import shell  # pyright: ignore[reportMissingImports, reportMissingModuleSource]

    try:
        pythoncom.CoInitializeEx(pythoncom.COINIT_APARTMENTTHREADED)
        try:
            item, _ = shell.SHILCreateFromPath(str(path), 0)
            # With no child IDs, the shell selects this item in its parent folder.
            shell.SHOpenFolderAndSelectItems(item, ())
        finally:
            pythoncom.CoUninitialize()
    except (pywintypes.error, pywintypes.com_error) as exc:
        raise UnavailableError("파일 탐색기에서 항목을 선택할 수 없습니다.") from exc
