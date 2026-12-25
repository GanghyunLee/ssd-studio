"""활성 Workspace의 디렉터리와 기존 UTF-8 텍스트 파일."""

from __future__ import annotations

import asyncio
import codecs
import hashlib
import heapq
import os
import re
import stat
import tempfile
import threading
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from io import BufferedReader
from pathlib import Path, PureWindowsPath
from typing import Literal

from ssd_studio.errors import (
    ConflictError,
    InvalidRequestError,
    NotFoundError,
    StudioError,
    UnavailableError,
)
from ssd_studio.models import (
    WorkspaceDirectory,
    WorkspaceFileChange,
    WorkspaceFileEntry,
    WorkspaceFileGitStatus,
    WorkspaceTextFile,
)
from ssd_studio.services import path_open
from ssd_studio.services.projects import ProjectService

MAX_FILE_BYTES = 1024 * 1024
MAX_IMAGE_BYTES = 5 * 1024 * 1024
_IMAGE_TYPES = {
    ".png": ("image/png", (b"\x89PNG\r\n\x1a\n",)),
    ".jpg": ("image/jpeg", (b"\xff\xd8\xff",)),
    ".jpeg": ("image/jpeg", (b"\xff\xd8\xff",)),
    ".gif": ("image/gif", (b"GIF87a", b"GIF89a")),
    ".webp": ("image/webp", (b"RIFF",)),
}
MAX_PATH_LENGTH = 4096
_MAX_ENTRIES = 5000
_BAD_NAME_CHAR = re.compile(r"[\\:/\x00-\x1f\x7f]")
_BINARY_CONTROL = re.compile(r"[\x00-\x08\x0b\x0e-\x1f\x7f]")
_READ_FLAGS = (
    os.O_RDONLY
    | getattr(os, "O_NOFOLLOW", 0)
    | getattr(os, "O_NONBLOCK", 0)
    | getattr(os, "O_BINARY", 0)
)


class WorkspaceFilesService:
    def __init__(self, projects: ProjectService) -> None:
        self._projects = projects
        # 요청 취소 후에도 작업 스레드는 계속 실행될 수 있다. 스레드 안에서 저장을 직렬화한다.
        self._writes = threading.Lock()

    async def list_directory(
        self, project_id: str, workspace_id: str, path: str
    ) -> WorkspaceDirectory:
        parts = _relative_parts(path, allow_root=True)
        root = await self._workspace_path(project_id, workspace_id)
        return await asyncio.to_thread(_list_directory, root, parts)

    async def open_project_path(self, project_id: str, app: path_open.PathApp) -> None:
        path_open.require_windows()
        path = Path(self._projects.get(project_id).path)
        await asyncio.to_thread(_open_project_path, path, app)

    async def open_workspace_path(
        self, project_id: str, workspace_id: str, path: str, app: path_open.PathApp
    ) -> None:
        path_open.require_windows()
        parts = _relative_parts(path, allow_root=True)
        root = await self._workspace_path(project_id, workspace_id)
        await asyncio.to_thread(_open_workspace_path, root, parts, app)

    async def git_status(self, project_id: str, workspace_id: str) -> list[WorkspaceFileChange]:
        workspace, root, _ = await self._projects.review_workspace(project_id, workspace_id)
        scope = Path(workspace.path).relative_to(root)
        with _file_errors():
            resolved_root = await asyncio.to_thread(_workspace_root, root)
            await asyncio.to_thread(_target, resolved_root, scope.parts, directory=True)
        output = await self._projects.run_review_git(
            root,
            "status",
            "--porcelain=v1",
            "-z",
            "--untracked-files=all",
            "--renames",
            "--ignore-submodules=none",
            "--",
            scope.as_posix(),
        )
        return _git_changes(output, scope)

    async def read_file(self, project_id: str, workspace_id: str, path: str) -> WorkspaceTextFile:
        parts = _relative_parts(path)
        root = await self._workspace_path(project_id, workspace_id)
        return await asyncio.to_thread(_read_file, root, parts)

    async def read_image(self, project_id: str, workspace_id: str, path: str) -> tuple[bytes, str]:
        root = await self._workspace_path(project_id, workspace_id)
        return await asyncio.to_thread(_read_image, root, path)

    async def save_file(
        self, project_id: str, workspace_id: str, path: str, text: str, version: str
    ) -> WorkspaceTextFile:
        parts = _relative_parts(path)
        root = await self._workspace_path(project_id, workspace_id)
        return await asyncio.to_thread(self._save_file, root, parts, text, version)

    async def _workspace_path(self, project_id: str, workspace_id: str) -> Path:
        for workspace in await self._projects.workspaces(project_id):
            if workspace.id == workspace_id and not workspace.prunable:
                return Path(workspace.path)
        raise NotFoundError(f"Workspace를 찾을 수 없다: {workspace_id}")

    def _save_file(
        self, root: Path, parts: tuple[str, ...], text: str, version: str
    ) -> WorkspaceTextFile:
        with self._writes, _file_errors():
            root = _workspace_root(root)
            original, target, metadata = _read_for_save(root, parts)
            if _version(original) != version:
                raise _file_changed()
            original_text = _decode_text(original)
            text = _normalize_text(text)
            if text == original_text:
                return WorkspaceTextFile(path="/".join(parts), text=text, version=version)
            data = _encode_text(text, original)
            _replace_file(root, parts, target, metadata, original, data)
            return WorkspaceTextFile(path="/".join(parts), text=text, version=_version(data))


def _open_project_path(path: Path, app: path_open.PathApp) -> None:
    with _file_errors():
        if not path.is_dir():
            raise NotFoundError("프로젝트 폴더를 찾을 수 없습니다.")
    path_open.open_path(path, app, directory=True)


def _open_workspace_path(root: Path, parts: tuple[str, ...], app: path_open.PathApp) -> None:
    with _file_errors():
        target, metadata = _target(_workspace_root(root), parts, directory=None)
    path_open.open_path(target, app, directory=stat.S_ISDIR(metadata.st_mode))


def _list_directory(root: Path, parts: tuple[str, ...]) -> WorkspaceDirectory:
    with _file_errors():
        root = _workspace_root(root)
        target, metadata = _target(root, parts, directory=True)
        prefix = "/".join(parts)
        with os.scandir(target) as directory:
            entries = heapq.nsmallest(
                _MAX_ENTRIES + 1,
                _children(directory, prefix),
                key=lambda entry: (entry.kind != "directory", entry.name.casefold(), entry.name),
            )
        _, current = _target(root, parts, directory=True)
        if not os.path.samestat(metadata, current):
            raise ConflictError("파일 목록을 읽는 동안 폴더가 바뀌었다. 새로 고침한다.")
        return WorkspaceDirectory(
            entries=entries[:_MAX_ENTRIES], truncated=len(entries) > _MAX_ENTRIES
        )


def _children(directory: Iterator[os.DirEntry[str]], prefix: str) -> Iterator[WorkspaceFileEntry]:
    for child in directory:
        if not _valid_name(child.name):
            continue
        path = f"{prefix}/{child.name}" if prefix else child.name
        if len(path) > MAX_PATH_LENGTH:
            continue
        try:
            metadata = child.stat(follow_symlinks=False)
        except FileNotFoundError:
            continue  # 목록을 읽는 사이에 지워진 항목
        kind: Literal["directory", "file", "unsupported"] = "unsupported"
        if not _is_link(metadata):
            if stat.S_ISDIR(metadata.st_mode):
                kind = "directory"
            elif stat.S_ISREG(metadata.st_mode):
                kind = "file"
        yield WorkspaceFileEntry(name=child.name, path=path, kind=kind)


def _git_changes(output: bytes, scope: Path) -> list[WorkspaceFileChange]:
    prefix = f"{scope.as_posix()}/".encode() if scope.parts else b""
    records = iter(output.split(b"\0")[:-1])
    changes: dict[str, WorkspaceFileChange] = {}
    for record in records:
        code, path = record[:2], record[3:]
        if b"R" in code or b"C" in code:
            next(records, None)  # The NUL-delimited porcelain format puts the old path second.
        if not path.startswith(prefix):
            continue
        try:
            relative = path[len(prefix) :].removesuffix(b"/").decode("utf-8")
            _relative_parts(relative)
        except (UnicodeDecodeError, InvalidRequestError):
            continue
        changes[relative] = WorkspaceFileChange(path=relative, status=_git_file_status(code))
    return list(changes.values())


def _git_file_status(code: bytes) -> WorkspaceFileGitStatus:
    if code == b"??":
        return "untracked"
    if b"U" in code or code in (b"AA", b"DD"):
        return "conflict"
    if b"D" in code:
        return "deleted"
    if b"R" in code:
        return "renamed"
    if b"A" in code or b"C" in code:
        return "added"
    return "modified"


def _read_file(root: Path, parts: tuple[str, ...]) -> WorkspaceTextFile:
    with _file_errors():
        data, _, _ = _read_bytes(_workspace_root(root), parts)
        return WorkspaceTextFile(
            path="/".join(parts), text=_decode_text(data), version=_version(data)
        )


def _read_for_save(root: Path, parts: tuple[str, ...]) -> tuple[bytes, Path, os.stat_result]:
    try:
        with _file_errors():
            return _read_bytes(root, parts)
    except NotFoundError as exc:
        raise _file_changed() from exc
    except InvalidRequestError as exc:
        if exc.code in ("file_too_large", "file_unsupported"):
            raise _file_changed() from exc
        raise


@contextmanager
def open_workspace_binary(root: Path, path: str) -> Iterator[BufferedReader]:
    """Stream a regular workspace file with the same containment checks as the editor."""
    with _file_errors():
        root = _workspace_root(root)
        parts = _relative_parts(path)
        target, metadata = _target(root, parts, directory=False)
        with open(os.open(target, _READ_FLAGS), "rb") as handle:
            opened = os.fstat(handle.fileno())
            _, current = _target(root, parts, directory=False)
            if not (os.path.samestat(metadata, opened) and os.path.samestat(current, opened)):
                raise _file_changed()
            yield handle


def _read_image(root: Path, path: str) -> tuple[bytes, str]:
    image_type = _IMAGE_TYPES.get(Path(path).suffix.lower())
    if not image_type:
        raise InvalidRequestError("지원하지 않는 이미지 형식입니다.")
    media_type, signatures = image_type
    with open_workspace_binary(root, path) as handle:
        data = handle.read(MAX_IMAGE_BYTES + 1)
    if len(data) > MAX_IMAGE_BYTES:
        raise InvalidRequestError("이미지는 5 MiB까지 표시할 수 있습니다.")
    if not data.startswith(signatures) or (media_type == "image/webp" and data[8:12] != b"WEBP"):
        raise InvalidRequestError("파일 내용이 이미지 형식과 일치하지 않습니다.")
    return data, media_type


def _read_bytes(root: Path, parts: tuple[str, ...]) -> tuple[bytes, Path, os.stat_result]:
    target, metadata = _target(root, parts, directory=False)
    if metadata.st_size > MAX_FILE_BYTES:
        raise _file_limit()
    with os.fdopen(os.open(target, _READ_FLAGS), "rb") as handle:
        opened = os.fstat(handle.fileno())
        _, current = _target(root, parts, directory=False)
        if not stat.S_ISREG(opened.st_mode) or not (
            os.path.samestat(metadata, opened) and os.path.samestat(current, opened)
        ):
            raise _file_changed()
        data = handle.read(MAX_FILE_BYTES + 1)
        after = os.fstat(handle.fileno())
        _, current = _target(root, parts, directory=False)
        if not os.path.samestat(current, opened) or not _same_write_state(opened, after):
            raise _file_changed()
        if len(data) > MAX_FILE_BYTES:
            raise _file_limit()
    return data, target, after


def _replace_file(
    root: Path,
    parts: tuple[str, ...],
    target: Path,
    metadata: os.stat_result,
    original: bytes,
    data: bytes,
) -> None:
    if not metadata.st_mode & 0o222 or not os.access(target, os.W_OK):
        raise UnavailableError("읽기 전용 파일이다.")
    _, parent = _target(root, parts[:-1], directory=True)
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb", prefix=".ssd-studio-", suffix=".tmp", dir=target.parent, delete=False
        ) as handle:
            temporary = Path(handle.name)
            if os.name == "nt":
                from ssd_studio.services._workspace_files_windows import prepare_temporary

                if metadata.st_file_attributes & stat.FILE_ATTRIBUTE_ENCRYPTED:
                    raise InvalidRequestError(
                        "Windows에서 암호화된 파일은 저장할 수 없다.", code="file_unsupported"
                    )
                prepare_temporary(target, temporary, handle.fileno())
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        if os.name != "nt":
            staged = temporary.stat()
            if (staged.st_uid, staged.st_gid) != (metadata.st_uid, metadata.st_gid):
                os.chown(temporary, metadata.st_uid, metadata.st_gid)
            # 새 실행 파일에 원본의 권한 상승 비트가 남지 않게 한다.
            os.chmod(temporary, stat.S_IMODE(metadata.st_mode) & ~(stat.S_ISUID | stat.S_ISGID))
        current, _, current_metadata = _read_for_save(root, parts)
        _, current_parent = _target(root, parts[:-1], directory=True)
        if (
            current != original
            or not os.path.samestat(metadata, current_metadata)
            or not _same_write_state(metadata, current_metadata)
            or not os.path.samestat(parent, current_parent)
        ):
            raise _file_changed()
        os.replace(temporary, target)
        temporary = None
    except (FileNotFoundError, NotADirectoryError) as exc:
        raise _file_changed() from exc
    finally:
        if temporary is not None:
            with suppress(OSError, StudioError):
                _, current_parent = _target(root, parts[:-1], directory=True)
                if os.path.samestat(parent, current_parent):
                    temporary.unlink(missing_ok=True)


def _workspace_root(path: Path) -> Path:
    root = _real_path(path)
    if any(part.casefold() == ".git" for part in root.parts):
        raise _invalid_path()
    return root


def _target(
    root: Path, parts: tuple[str, ...], *, directory: bool | None
) -> tuple[Path, os.stat_result]:
    path = root
    metadata = path.lstat()
    if _is_link(metadata) or not stat.S_ISDIR(metadata.st_mode) or _real_path(path) != root:
        raise _invalid_path()
    for part in parts:
        path = path / part
        metadata = path.lstat()
        if _is_link(metadata):
            raise _unsupported_path()
    resolved = _real_path(path)
    if not resolved.is_relative_to(root) or any(
        part.casefold() == ".git" for part in resolved.relative_to(root).parts
    ):
        # Windows의 짧은 파일 이름으로도 Git 메타데이터에 접근할 수 없다.
        raise _invalid_path()
    is_directory = stat.S_ISDIR(metadata.st_mode)
    if directory is True and not is_directory:
        raise InvalidRequestError("폴더가 아니다.")
    if (directory is False or not is_directory) and not stat.S_ISREG(metadata.st_mode):
        raise _unsupported_path()
    return path, metadata


def _real_path(path: Path) -> Path:
    try:
        return path.resolve(strict=True)
    except RuntimeError as exc:  # Python 3.12의 pathlib는 링크 루프에서 RuntimeError를 낸다.
        raise _invalid_path() from exc


def _relative_parts(path: str, *, allow_root: bool = False) -> tuple[str, ...]:
    if path == "" and allow_root:
        return ()
    parts = tuple(path.split("/"))
    if len(path) > MAX_PATH_LENGTH or not all(_valid_name(part) for part in parts):
        raise _invalid_path()
    return parts


def _valid_name(name: str) -> bool:
    if not name or name.casefold() in (".", "..", ".git") or _BAD_NAME_CHAR.search(name):
        return False
    if os.name == "nt" and (name.endswith((" ", ".")) or PureWindowsPath(name).is_reserved()):
        return False
    try:
        name.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _is_link(metadata: os.stat_result) -> bool:
    return stat.S_ISLNK(metadata.st_mode) or bool(
        getattr(metadata, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def _same_write_state(before: os.stat_result, after: os.stat_result) -> bool:
    return (
        before.st_mtime_ns,
        before.st_ctime_ns,
        before.st_size,
        before.st_mode,
    ) == (
        after.st_mtime_ns,
        after.st_ctime_ns,
        after.st_size,
        after.st_mode,
    )


def _normalize_text(text: str) -> str:
    if _BINARY_CONTROL.search(text):
        raise _unsupported_text()
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _decode_text(data: bytes) -> str:
    try:
        return _normalize_text(data.decode("utf-8-sig"))
    except UnicodeDecodeError as exc:
        raise _unsupported_text() from exc


def _encode_text(text: str, original: bytes) -> bytes:
    crlf = original.count(b"\r\n")
    count, newline = max(
        (original.count(b"\n") - crlf, "\n"),
        (crlf, "\r\n"),
        (original.count(b"\r") - crlf, "\r"),
        key=lambda pair: pair[0],
    )
    if count and newline != "\n":
        text = text.replace("\n", newline)
    try:
        data = text.encode("utf-8-sig" if original.startswith(codecs.BOM_UTF8) else "utf-8")
    except UnicodeEncodeError as exc:
        raise _unsupported_text() from exc
    if len(data) > MAX_FILE_BYTES:
        raise _file_limit()
    return data


def _version(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@contextmanager
def _file_errors() -> Iterator[None]:
    try:
        yield
    except (FileNotFoundError, NotADirectoryError) as exc:
        raise NotFoundError("Workspace에서 요청한 파일 또는 폴더를 찾을 수 없다.") from exc
    except OSError as exc:
        raise UnavailableError("Workspace 파일 또는 폴더에 접근할 수 없다.") from exc


def _invalid_path() -> InvalidRequestError:
    return InvalidRequestError(
        "Workspace 안에서 열 수 있는 상대 경로를 입력한다.", code="file_path"
    )


def _unsupported_path() -> InvalidRequestError:
    return InvalidRequestError("링크 및 특수 파일은 열 수 없다.", code="file_unsupported")


def _unsupported_text() -> InvalidRequestError:
    return InvalidRequestError("UTF-8 텍스트 파일만 열고 편집할 수 있다.", code="file_unsupported")


def _file_limit() -> InvalidRequestError:
    return InvalidRequestError("파일 크기가 1 MiB를 넘는다.", code="file_too_large")


def _file_changed() -> ConflictError:
    return ConflictError("디스크에서 파일이 변경되었다. 파일을 다시 읽는다.", code="file_changed")
