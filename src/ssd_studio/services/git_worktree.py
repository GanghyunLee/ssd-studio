"""Worktree versioning with a shared deadline for all file reads."""

from __future__ import annotations

import asyncio
import hashlib
import io
import os
import stat
import sys
import time
from pathlib import Path

from ssd_studio.errors import ConflictError, UnavailableError
from ssd_studio.services.git_models import GitFile
from ssd_studio.services.reviews import checked_git_path


def _change_time(fd: int) -> int:
    if sys.platform != "win32":
        return os.fstat(fd).st_ctime_ns
    # Windows st_ctime can mean creation time, even on the same Python
    # version where a handle and a directory entry report different values.
    import ctypes
    import msvcrt
    from ctypes import wintypes

    class FileBasicInfo(ctypes.Structure):
        _fields_ = (
            ("creation", ctypes.c_int64),
            ("access", ctypes.c_int64),
            ("write", ctypes.c_int64),
            ("change", ctypes.c_int64),
            ("attributes", wintypes.DWORD),
        )

    info = FileBasicInfo()
    query = ctypes.WinDLL("kernel32", use_last_error=True).GetFileInformationByHandleEx
    query.argtypes = (wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD)
    if not query(msvcrt.get_osfhandle(fd), 0, ctypes.byref(info), ctypes.sizeof(info)):
        raise ctypes.WinError(ctypes.get_last_error())
    return info.change


def _check_deadline(deadline: float) -> None:
    if time.monotonic() >= deadline:
        raise UnavailableError("작업 파일 확인 시간이 초과됐습니다.")


def _hash_file(stream: io.BufferedReader, size: int, deadline: float) -> bytes:
    digest = hashlib.sha256()
    while size:
        _check_deadline(deadline)
        data = stream.read(min(size, 1_048_576))
        _check_deadline(deadline)
        if not data:
            raise ConflictError("작업 파일이 바뀌었습니다. 다시 확인하세요.")
        digest.update(data)
        size -= len(data)
    return digest.digest()


def check_same_file(before: os.stat_result, after: os.stat_result) -> None:
    if (
        not os.path.samestat(before, after)
        or before.st_size != after.st_size
        or before.st_mtime_ns != after.st_mtime_ns
    ):
        raise ConflictError("작업 파일이 바뀌었습니다. 다시 확인하세요.")


def _worktree_version(root: Path, files: list[GitFile], deadline: float) -> bytes:
    digest = hashlib.sha256()
    remaining = 8 * 1024**3
    observed: list[tuple[str, os.stat_result, int]] = []
    flags = (
        os.O_RDONLY
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_NONBLOCK", 0)
        | getattr(os, "O_BINARY", 0)
    )
    for file in files:
        _check_deadline(deadline)
        if not file.working:
            continue
        path = root / file.path
        try:
            info = path.lstat()
        except FileNotFoundError:
            if file.working == "?":
                raise ConflictError("미추적 파일이 사라졌습니다. 다시 확인하세요.") from None
            continue
        digest.update(
            f"{info.st_mtime_ns}/{info.st_ctime_ns}/{info.st_size}/{info.st_ino}\0".encode()
        )
        if not stat.S_ISREG(info.st_mode):
            continue
        _check_deadline(deadline)
        checked_git_path(root, file.path)
        remaining -= info.st_size
        if remaining < 0:
            raise UnavailableError("변경된 작업 파일이 합계 8 GiB를 초과했습니다.")
        _check_deadline(deadline)
        with os.fdopen(os.open(path, flags), "rb") as stream:
            _check_deadline(deadline)
            stamp = _change_time(stream.fileno())
            _check_deadline(deadline)
            check_same_file(info, os.fstat(stream.fileno()))
            digest.update(_hash_file(stream, info.st_size, deadline))
            _check_deadline(deadline)
            if stamp != _change_time(stream.fileno()):
                raise ConflictError("작업 파일이 바뀌었습니다. 다시 확인하세요.")
            _check_deadline(deadline)
            check_same_file(info, os.fstat(stream.fileno()))
            observed.append((file.path, info, stamp))
    # Revisit earlier paths after hashing the last file. This is an optimistic
    # snapshot, not a lock against external writers during a later Git command.
    for name, info, stamp in observed:
        _check_deadline(deadline)
        path = checked_git_path(root, name)
        _check_deadline(deadline)
        check_same_file(info, path.lstat())
        _check_deadline(deadline)
        with os.fdopen(os.open(path, flags), "rb") as stream:
            _check_deadline(deadline)
            check_same_file(info, os.fstat(stream.fileno()))
            _check_deadline(deadline)
            if _change_time(stream.fileno()) != stamp:
                raise ConflictError("작업 파일이 바뀌었습니다. 다시 확인하세요.")
    _check_deadline(deadline)
    return digest.digest()


async def version(root: Path, files: list[GitFile]) -> bytes:
    try:
        deadline = time.monotonic() + 15
        async with asyncio.timeout(deadline - time.monotonic()):
            return await asyncio.to_thread(_worktree_version, root, files, deadline)
    except TimeoutError as exc:
        raise UnavailableError("작업 파일 확인 시간이 초과됐습니다.") from exc
    except OSError as exc:
        raise ConflictError("작업 폴더의 변경을 확인할 수 없습니다.") from exc
