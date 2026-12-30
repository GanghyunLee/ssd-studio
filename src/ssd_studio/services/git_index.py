"""Worktree index lock, alternate index and publication."""

from __future__ import annotations

import filecmp
import os
import shutil
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from ssd_studio.errors import ConflictError


@contextmanager
def locked_index(index: Path) -> Iterator[Path]:
    lock = index.with_name(index.name + ".lock")
    try:
        lock.touch(exist_ok=False)
    except FileExistsError as exc:
        raise ConflictError(
            "다른 Git 작업이 인덱스를 사용 중입니다. 완료 후 다시 시도하세요."
        ) from exc
    try:
        with TemporaryDirectory(prefix="ssd-git-", dir=index.parent) as folder:
            alternate = Path(folder) / "index"
            if index.exists():
                shutil.copyfile(index, alternate)
            yield alternate
    finally:
        lock.unlink(missing_ok=True)


def install_index(alternate: Path, index: Path) -> None:
    if alternate.exists():
        os.replace(alternate, index)


def index_changed(alternate: Path, index: Path) -> bool:
    return alternate.is_file() and (
        not index.is_file() or not filecmp.cmp(alternate, index, shallow=False)
    )


def save_merge_result(alternate: Path, index: Path) -> Path:
    saved = index.with_name(f"ssd-merge-index-{uuid4().hex}")
    os.replace(alternate, saved)
    return saved
