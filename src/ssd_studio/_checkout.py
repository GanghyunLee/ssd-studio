"""Small, interruptible filesystem probes for worktree discovery and verification."""

from __future__ import annotations

import json
import os
import stat
import sys
import time
from pathlib import Path

PROBE_ARG = "--studio-checkout-probe"


def normalize_path(path: str | os.PathLike[str]) -> str:
    """비교·해시용 정규형. Windows에서는 대소문자와 구분자를 통일한다."""
    return os.path.normcase(os.path.normpath(os.path.abspath(path)))


def project_kind(path: Path, check_git: bool = True) -> str:
    if not path.is_dir():
        return "missing"
    if check_git and any((p / ".git").exists() for p in (path, *path.parents)):
        return "git"
    return "plain"


def _checkout_available(path: str, root: str, common: Path) -> bool:
    """Check both Git links without invoking Git inside a potentially replaced checkout."""

    observed: dict[Path, os.stat_result] = {}

    def read_marker(file: Path) -> bytes:
        before = file.lstat()
        if not stat.S_ISREG(before.st_mode):
            return b""
        flags = os.O_RDONLY | getattr(os, "O_BINARY", 0)
        flags |= getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        fd = os.open(file, flags)
        try:
            opened = os.fstat(fd)
            if not stat.S_ISREG(opened.st_mode) or not os.path.samestat(before, opened):
                return b""
            observed[file] = opened
            return os.read(fd, 65_537)
        finally:
            os.close(fd)

    def linked_path(file: Path, expected: Path, *, admin_link: bool = False) -> Path | None:
        prefix = b"gitdir: " if admin_link else b""
        raw = read_marker(file)
        if len(raw) > 65_536 or not raw.startswith(prefix):
            return None
        link = os.fsdecode(raw[len(prefix) :].rstrip(b"\r\n"))
        if not link:
            return None
        candidate = file.parent / link
        normalized = Path(normalize_path(candidate))
        if (normalized.parent if admin_link else normalized) != expected:
            return None
        # Resolve the original components to catch ".." crossing a symlink.
        return normalized if candidate.resolve(strict=True) == normalized else None

    try:
        common = common.resolve(strict=True)
        marker = Path(root) / ".git"
        admin = linked_path(marker, common / "worktrees", admin_link=True)
        if admin is None or linked_path(admin / "commondir", common) is None:
            return False
        # The backlink must name the registered root, even if that root was replaced
        # with a symlink or junction to a different, valid worktree.
        if linked_path(admin / "gitdir", Path(normalize_path(marker))) is None:
            return False
        checkout = Path(path)
        if not checkout.is_dir():
            return False
        if not checkout.is_relative_to(root) or checkout.resolve(strict=True) != checkout:
            return False
        # Git discovers the nearest repository, which may now be nested inside the checkout.
        directory = checkout
        while directory != Path(root):
            try:
                (directory / ".git").lstat()
            except FileNotFoundError:
                pass
            else:
                return False
            if (
                (directory / "HEAD").is_file()
                and (directory / "objects").is_dir()
                and (directory / "refs").is_dir()
            ):
                return False
            directory = directory.parent
        # Check the marker last so a replacement during the backlink reads is detected.
        for file, opened in reversed(observed.items()):
            current = file.lstat()
            if (
                not os.path.samestat(opened, current)
                or current.st_size != opened.st_size
                or current.st_mtime_ns != opened.st_mtime_ns
            ):
                return False
        return True
    except (OSError, ValueError, RuntimeError):
        return False


def probe_workspace_path(worktree_path: str, prefix: str) -> tuple[str, int]:
    """하위 디렉터리를 프로젝트로 등록했으면 각 worktree에서도 같은 하위 디렉터리를 쓴다."""
    candidate = os.path.normpath(os.path.join(worktree_path, prefix))
    # The performance counter is system-wide, including on Windows (Python 3.12+).
    # Stamp at the probe, after subprocess startup and executor queueing.
    revision = time.perf_counter_ns() // 1000
    return (candidate if os.path.isdir(candidate) else worktree_path), revision


def main() -> None:
    action, *args = json.loads(sys.stdin.buffer.readline())
    revision = 0
    if action in ("project", "directory"):
        result = project_kind(Path(args[0]), check_git=action == "project")
    elif action == "path":
        result, revision = probe_workspace_path(*args)
    elif action == "links":
        result = "ok" if _checkout_available(args[0], args[1], Path(args[2])) else "missing"
    else:
        raise ValueError(action)
    sys.stdout.buffer.write(json.dumps([result, revision]).encode("ascii"))


if __name__ == "__main__":
    main()
