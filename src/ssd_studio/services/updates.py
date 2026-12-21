"""Windows ZIP 배포본의 검증과 게시."""

from __future__ import annotations

import re
from pathlib import Path, PureWindowsPath
from zipfile import ZipFile

from ssd_studio.errors import UnavailableError

APP_DIR = "SSDStudio"
EXE_NAME = "ssd-studio.exe"
_MAX_EXTRACTED_BYTES = 2 * 1024**3
_INVALID_WINDOWS_CHARS = re.compile(r'[<>:"\\|?*\x00-\x1f]')


def publish_update(archive: Path, destination: Path) -> Path:
    """임시 폴더에서 모두 검사하고 푼 뒤 한 번에 게시한다."""
    unpacked = archive.parent / "unpacked"
    exe = Path(APP_DIR) / EXE_NAME
    seen: set[str] = set()
    files: set[str] = set()
    with ZipFile(archive) as bundle:
        entries = bundle.infolist()
        if sum(entry.file_size for entry in entries) > _MAX_EXTRACTED_BYTES:
            raise UnavailableError("업데이트 ZIP의 압축 해제 크기가 너무 큽니다.")
        for entry in entries:
            parts = entry.orig_filename.removesuffix("/").split("/")
            if parts[0] != APP_DIR or any(
                not part
                or part.endswith((" ", "."))
                or _INVALID_WINDOWS_CHARS.search(part)
                or PureWindowsPath(part).is_reserved()
                for part in parts
            ):
                raise UnavailableError("업데이트 ZIP에 올바르지 않은 파일 경로가 있습니다.")
            normalized = "/".join(parts).casefold()
            if normalized in seen:
                raise UnavailableError("업데이트 ZIP에 중복된 파일 경로가 있습니다.")
            seen.add(normalized)
            if not entry.is_dir():
                files.add(entry.filename)
        internal = f"{APP_DIR}/_internal/".casefold()
        if exe.as_posix() not in files or not any(
            name.casefold().startswith(internal) for name in files
        ):
            raise UnavailableError("업데이트 ZIP에 SSD Studio 실행 파일 또는 구성 파일이 없습니다.")
        bundle.extractall(unpacked)

    try:
        unpacked.rename(destination)
    except OSError:
        # 같은 릴리스를 준비한 다른 Studio 프로세스가 먼저 게시했을 수 있다.
        if not (destination / exe).is_file():
            raise
    return destination / exe
