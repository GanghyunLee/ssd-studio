"""Windows ZIP 배포본의 검증과 게시."""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath
from tempfile import NamedTemporaryFile
from zipfile import ZipFile

from ssd_studio.errors import UnavailableError

APP_DIR = "SSDStudio"
EXE_NAME = "ssd-studio.exe"
_MAX_EXTRACTED_BYTES = 2 * 1024**3
_INVALID_WINDOWS_CHARS = re.compile(r'[<>:"\\|?*\x00-\x1f]')
VERSION = re.compile(r"v?(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})")
_RELEASE_DIR = re.compile(r"([0-9]+\.[0-9]+\.[0-9]+)-([1-9][0-9]*)")
_MANIFEST = "verified.json"


def version_key(tag: str) -> tuple[int, int, int]:
    if tag.removeprefix("v") == "0.01":
        return (0, 0, 1)
    match = VERSION.fullmatch(tag)
    if match is None:
        raise UnavailableError("GitHub 릴리스의 버전 태그를 해석할 수 없습니다.")
    major, minor, patch = match.groups()
    return int(major), int(minor), int(patch)


def read_json(path: Path) -> dict[str, object]:
    try:
        value: object = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(value, dict):
            return value
    except (OSError, ValueError):
        pass
    return {}


def write_json(path: Path, value: dict[str, object]) -> None:
    with NamedTemporaryFile(dir=path.parent, delete=False) as file:
        temporary = Path(file.name)
    try:
        temporary.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _ordinary(path: Path, *, directory: bool = False) -> bool:
    info = path.lstat()
    kind = stat.S_ISDIR if directory else stat.S_ISREG
    return kind(info.st_mode) and not (
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def _bundle_files(bundle: Path) -> dict[str, str]:
    def raise_error(error: OSError) -> None:
        raise error

    if not _ordinary(bundle, directory=True):
        raise UnavailableError("업데이트 폴더 경로를 확인할 수 없습니다.")
    files: dict[str, str] = {}
    for directory, dirs, names in bundle.walk(on_error=raise_error):
        if any(not _ordinary(directory / name, directory=True) for name in dirs):
            raise UnavailableError("업데이트 폴더에 연결된 경로가 있습니다.")
        for name in names:
            path = directory / name
            if not _ordinary(path):
                raise UnavailableError("업데이트 폴더에 일반 파일이 아닌 항목이 있습니다.")
            with path.open("rb") as file:
                files[path.relative_to(bundle).as_posix()] = hashlib.file_digest(
                    file, "sha256"
                ).hexdigest()
    return files


@dataclass(frozen=True)
class VerifiedRelease:
    directory: Path
    version: str
    asset_id: int

    @property
    def executable(self) -> Path:
        return self.directory / APP_DIR / EXE_NAME

    @classmethod
    def load(cls, root: Path, key: object) -> VerifiedRelease | None:
        match = _RELEASE_DIR.fullmatch(key) if isinstance(key, str) else None
        if match is None:
            return None
        version, asset_id = match.groups()
        directory = root / match[0]
        try:
            if VERSION.fullmatch(version) is None or not all(
                _ordinary(path, directory=True) for path in (root, directory, directory / APP_DIR)
            ):
                return None
            marker = directory / _MANIFEST
            exe = directory / APP_DIR / EXE_NAME
            if (
                _ordinary(marker)
                and _ordinary(exe)
                and isinstance(read_json(marker).get("files"), dict)
            ):
                return cls(directory, version, int(asset_id))
        except (OSError, ValueError):
            pass
        return None

    def verify(self) -> Path:
        if self.load(self.directory.parent, self.directory.name) is None or _bundle_files(
            self.executable.parent
        ) != read_json(self.directory / _MANIFEST).get("files"):
            raise UnavailableError("준비된 업데이트 파일이 검증 기록과 다릅니다.")
        return self.executable


def find_prepared(
    data_dir: Path, current: str, version: str | None = None
) -> VerifiedRelease | None:
    root = data_dir / "updates"
    releases = (VerifiedRelease.load(root, directory.name) for directory in root.glob("*"))
    return max(
        (
            release
            for release in releases
            if release is not None
            and version_key(release.version) > version_key(current)
            and (version is None or release.version == version)
        ),
        key=lambda release: (version_key(release.version), release.asset_id),
        default=None,
    )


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

    verified = _bundle_files(unpacked / APP_DIR)
    write_json(unpacked / _MANIFEST, {"files": verified})
    try:
        unpacked.rename(destination)
    except OSError:
        # 이전 배포본의 캐시나 동시에 게시된 폴더는 검증한 ZIP과 같은 경우에만 재사용한다.
        if not _ordinary(destination, directory=True):
            raise
        if _bundle_files(destination / APP_DIR) != verified:
            raise UnavailableError("기존 업데이트 폴더의 내용이 릴리스 ZIP과 다릅니다.") from None
        write_json(destination / _MANIFEST, {"files": verified})
    return destination / exe
