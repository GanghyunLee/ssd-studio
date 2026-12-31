"""Worktree index lock, alternate index and publication."""

from __future__ import annotations

import logging
import os
import re
import shutil
import stat
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from ssd_studio._checkout import read_git_marker
from ssd_studio.errors import ConflictError

_PENDING = "ssd-merge-pending"
# Cleanup runs in child tasks. Share unconfirmed PIDs across this writer's
# nested locks without affecting unrelated requests.
_UNCONFIRMED: ContextVar[set[int] | None] = ContextVar("git_unconfirmed", default=None)


def note_unconfirmed_exit(pid: int) -> None:
    pending = _UNCONFIRMED.get()
    if pending is not None:
        pending.add(pid)


def require_merge_exit(alternate: Path) -> None:
    if _UNCONFIRMED.get():
        raise ConflictError(
            f"Git 종료를 확인할 수 없습니다. 임시 인덱스 경로({alternate})를 확인하세요."
        )


def _merge_marker(directory: Path) -> Path | None:
    try:
        info = (directory / "MERGE_HEAD").lstat()
    except FileNotFoundError:
        return None
    return directory / f"ssd-merge-unpublished-{info.st_ino:x}-{info.st_mtime_ns:x}"


def merge_requires_recovery(directory: Path) -> bool:
    if (directory / _PENDING).exists():
        return True
    marker = _merge_marker(directory)
    return marker is not None and marker.exists()


def merge_head(directory: Path) -> tuple[Path, str] | None:
    try:
        marker = _merge_marker(directory)
        if marker is None:
            return None
        path = directory / "MERGE_HEAD"
        _require_regular_index(path)
        with path.open("rb") as stream:
            raw = stream.read(67)
        if not re.fullmatch(rb"(?:[0-9a-f]{40}|[0-9a-f]{64})(?:\r?\n)?", raw):
            raise ConflictError("병합 대상이 단일 커밋이 아닙니다.")
        return marker, raw.decode("ascii").rstrip("\r\n")
    except (OSError, UnicodeError) as exc:
        raise ConflictError("진행 중인 병합의 대상을 확인할 수 없습니다.") from exc


def has_auto_merge(directory: Path) -> bool:
    try:
        (directory / "AUTO_MERGE").lstat()
    except FileNotFoundError:
        return False
    except OSError as exc:
        raise ConflictError("자동 병합 상태를 확인할 수 없습니다.") from exc
    return True


def squash_message(directory: Path) -> tuple[int, int] | None:
    try:
        info = (directory / "SQUASH_MSG").lstat()
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise ConflictError("squash 병합 상태를 확인할 수 없습니다.") from exc
    if not stat.S_ISREG(info.st_mode):
        raise ConflictError("squash 병합 메시지가 일반 파일이 아닙니다.")
    return info.st_ino, info.st_mtime_ns


def begin_merge(directory: Path) -> None:
    pending = directory / _PENDING
    try:
        pending.touch(exist_ok=False)
    except OSError as exc:
        raise ConflictError(
            f"병합을 시작할 수 없습니다. 복구 표식({pending})을 확인하세요."
        ) from exc


def finish_merge(directory: Path, published: bool) -> None:
    pending = directory / _PENDING
    try:
        if not published:
            marker = _merge_marker(directory)
            if marker is not None:
                with suppress(FileExistsError):
                    marker.touch(exist_ok=False)
        pending.unlink()
    except OSError:
        # Keep the original guard across restarts even if the disk is full.
        logging.getLogger(__name__).warning(
            "Check merge recovery marker: %s", pending, exc_info=True
        )


class _MergeSaveError(Exception):
    """Keep recovery files in the temporary directory until manual inspection."""


@contextmanager
def exclusive_lock(lock: Path) -> Iterator[None]:
    try:
        with lock.open("xb") as stream:
            created = os.fstat(stream.fileno())
    except FileExistsError as exc:
        if lock.name != "index.lock":
            raise ConflictError(f"다른 Studio 작업의 잠금을 확인하세요({lock}).") from exc
        raise ConflictError(
            "다른 Git 작업이 인덱스를 사용 중입니다. 완료 후 다시 시도하세요."
        ) from exc
    pending = _UNCONFIRMED.get()
    token = _UNCONFIRMED.set(set() if pending is None else pending)
    conflict = None
    try:
        yield
    except ConflictError as exc:
        conflict = exc
        raise
    finally:
        unconfirmed = _UNCONFIRMED.get()
        _UNCONFIRMED.reset(token)
        try:
            if unconfirmed:
                logging.getLogger(__name__).warning(
                    "Git exit unconfirmed for %s, retained lock: %s", unconfirmed, lock
                )
            else:
                with suppress(FileNotFoundError):
                    if os.path.samestat(created, lock.lstat()):
                        lock.unlink(missing_ok=True)
        except OSError as exc:
            if conflict is None:
                raise
            raise ConflictError(f"{conflict} Git 잠금을 해제할 수 없습니다({lock}).") from exc


@contextmanager
def locked_index(index: Path) -> Iterator[Path]:
    with exclusive_lock(index.with_name(index.name + ".lock")):
        folder = TemporaryDirectory(prefix="ssd-git-", dir=index.parent, delete=False)
        alternate = Path(folder.name) / "index"
        preserve = False
        try:
            if index.exists():
                shutil.copyfile(index, alternate)
            yield alternate
        except _MergeSaveError as exc:
            preserve = True
            raise ConflictError(str(exc)) from exc
        finally:
            if not preserve and not _UNCONFIRMED.get():
                try:
                    folder.cleanup()
                except OSError:
                    logging.getLogger(__name__).warning(
                        "Git temporary directory cleanup failed: %s", folder.name, exc_info=True
                    )


def _require_regular_index(path: Path) -> None:
    if not stat.S_ISREG(path.lstat().st_mode):
        raise ConflictError("결과 인덱스가 일반 파일이 아닙니다. HEAD와 인덱스를 확인하세요.")


def install_index(alternate: Path, index: Path) -> None:
    _require_regular_index(alternate)
    os.replace(alternate, index)


@contextmanager
def merge_publication(
    alternate: Path,
    index: Path,
    pending: tuple[Path, str] | None,
    squash: tuple[int, int] | None,
    *,
    require_auto: bool,
    expected_squash: bytes | None,
) -> Iterator[Callable[[], None]]:
    def verify() -> None:
        if merge_head(index.parent) != pending or squash_message(index.parent) != squash:
            raise ConflictError("병합 진행 정보가 변경됐습니다.")
        if expected_squash is not None:
            try:
                message = read_git_marker(index.parent / "SQUASH_MSG", limit=len(expected_squash))
            except OSError as exc:
                raise ConflictError("squash 병합 메시지를 확인할 수 없습니다.") from exc
            if message is None or message[1] != expected_squash:
                raise ConflictError("squash 병합 메시지가 변경됐습니다.")
        if require_auto or pending is not None:
            try:
                pinned = alternate.with_name("auto-merge").lstat()
                current = read_git_marker(index.parent / "AUTO_MERGE")
                prepared = read_git_marker(alternate.with_name("auto-merge.oid"))
            except OSError as exc:
                raise ConflictError("병합 결과의 출처를 확인할 수 없습니다.") from exc
            if (
                not current
                or not prepared
                or not os.path.samestat(pinned, current[0])
                or not re.fullmatch(rb"(?:[0-9a-f]{40}|[0-9a-f]{64})\n", prepared[1])
                or current[1] != prepared[1]
            ):
                raise ConflictError("다른 병합의 결과를 보존했습니다.")
        elif has_auto_merge(index.parent):
            raise ConflictError("다른 병합의 진행 정보를 보존했습니다.")

    original = alternate.with_name("original-index")
    saved = installed = False

    def install() -> None:
        nonlocal saved, installed
        if index.exists():
            shutil.copyfile(index, original)
            saved = True
        verify()
        install_index(alternate, index)
        installed = True

    # merge --quit can remove metadata even while Git holds HEAD and index.lock.
    try:
        yield install
        verify()
    except BaseException as exc:
        if not installed:
            raise
        detail = f" 이전 인덱스는 {original}에 보관했습니다." if saved else ""
        raise _MergeSaveError(f"인덱스 교체 후 병합을 확인할 수 없습니다.{detail}") from exc


def save_merge_result(alternate: Path, index: Path) -> Path:
    saved = index.with_name(f"ssd-merge-index-{uuid4().hex}")
    try:
        _require_regular_index(alternate)
        os.replace(alternate, saved)
    except FileNotFoundError as exc:
        raise ConflictError(
            "병합 결과 인덱스를 찾을 수 없습니다. 현재 인덱스가 이전 HEAD 상태일 수 있습니다."
        ) from exc
    except OSError as exc:
        raise _MergeSaveError(
            f"병합 결과를 옮길 수 없습니다. 임시 인덱스({alternate})와 HEAD를 확인하세요."
        ) from exc
    return saved
