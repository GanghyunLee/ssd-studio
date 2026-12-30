"""Reset and first-merge recovery while holding the worktree index lock."""

from __future__ import annotations

import asyncio
import logging
import os
import shutil
import stat
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Literal
from uuid import uuid4

from ssd_studio.errors import ConflictError, StudioError
from ssd_studio.services import git_commands, git_index
from ssd_studio.services.git_inspection import GitInspection
from ssd_studio.services.git_models import GitStatus
from ssd_studio.services.git_worktree import check_same_file
from ssd_studio.services.projects import GitRefReceipt, defer_git_cancellation
from ssd_studio.services.reviews import checked_git_path

_LOG = logging.getLogger(__name__)


def _save_index(alternate: Path) -> Path | None:
    if not alternate.exists():
        return None
    original = alternate.with_name("original-index")
    shutil.copyfile(alternate, original)
    return original


def _discard_index(original: Path) -> None:
    try:
        original.unlink(missing_ok=True)
    except OSError:
        _LOG.warning("Reset index backup cleanup failed: %s", original, exc_info=True)


def _restore_index(original: Path | None, index: Path) -> None:
    if original is not None:
        try:
            os.replace(original, index)
        except OSError as exc:
            raise ConflictError(
                f"인덱스를 원복할 수 없습니다. 이전 인덱스 백업 경로는 {original}입니다."
            ) from exc
    else:
        try:
            index.unlink(missing_ok=True)
        except OSError as exc:
            raise ConflictError("리셋 중 생성된 인덱스를 제거할 수 없습니다.") from exc


def _prepare_reset_checkout(shadow: Path, common: Path, git_dir: Path, snapshot: str) -> None:
    shadow.mkdir()
    (shadow / "commondir").write_bytes(os.fsencode(common) + b"\n")
    (shadow / "HEAD").write_text(snapshot + "\n", encoding="ascii")
    for name in ("config.worktree", "info/sparse-checkout"):
        source = git_dir / name
        if source.is_file():
            destination = shadow / name
            destination.parent.mkdir(exist_ok=True)
            shutil.copyfile(source, destination)


def _back_up_raw_files(root: Path, names: bytes, backup: Path) -> bool:
    saved = False
    flags = (
        os.O_RDONLY
        | getattr(os, "O_BINARY", 0)
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_NONBLOCK", 0)
    )
    for raw in names.split(b"\0"):
        if not raw:
            continue
        name = raw.decode()
        path = root / name
        try:
            info = path.lstat()
        except (FileNotFoundError, NotADirectoryError):
            continue
        if not stat.S_ISREG(info.st_mode):
            continue
        path = checked_git_path(root, name)
        destination = backup / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        with os.fdopen(os.open(path, flags), "rb") as source, destination.open("xb") as out:
            check_same_file(info, os.fstat(source.fileno()))
            shutil.copyfileobj(source, out)
            check_same_file(info, os.fstat(source.fileno()))
        os.chmod(destination, stat.S_IMODE(info.st_mode))
        os.utime(destination, ns=(info.st_atime_ns, info.st_mtime_ns))
        saved = True
    return saved


class GitReset:
    """One reset under index.lock. Only a published index can require rollback."""

    def __init__(
        self,
        repos: GitInspection,
        project: str,
        root: Path,
        state: GitStatus,
        index: Path,
        alternate: Path,
    ):
        self.repos = repos
        self.projects = repos.projects
        self.project = project
        self.root = root
        self.state = state
        self.index = index
        self.alternate = alternate
        self.original: Path | None = None
        self.receipt = GitRefReceipt(f"SSD Studio reset {uuid4().hex}")
        self.phase: Literal["prepared", "started", "published"] = "prepared"

    async def run(self, target: str, mode: str) -> None:
        if mode != "soft":
            self.original = await defer_git_cancellation(
                asyncio.to_thread(_save_index, self.alternate)
            )
        if mode == "hard":
            await self._hard_reset(target)
        else:
            await self._reset_head(target, mixed=mode == "mixed")

    def _start(self) -> None:
        if self.original is not None:
            saved = self.index.with_name(f"ssd-reset-index-{uuid4().hex}")
            os.replace(self.original, saved)
            self.original = saved
        self.phase = "started"

    def _publish(self) -> None:
        try:
            git_index.install_index(self.alternate, self.index)
        except OSError as exc:
            raise ConflictError("리셋 인덱스를 교체할 수 없습니다.") from exc
        self.phase = "published"

    def _rollback_if_aborted(self) -> None:
        if self.phase == "published" and self.receipt.outcome == "aborted":
            _restore_index(self.original, self.index)
            self.original = None

    async def _reset_ref(self, target: str, before_commit: Callable[[], Awaitable[None]]) -> None:
        state, receipt = self.state, self.receipt

        async def verified() -> None:
            await self.repos.confirm_head(self.root, state)
            await before_commit()

        update = (
            f"update HEAD {target} {state.head}\nupdate ORIG_HEAD {state.head}\n"
            if state.head
            else f"update HEAD {target} {'0' * len(target)}\n"
        )
        transaction = f"start\n{update}prepare\n"
        await self.projects.run_git_action(
            self.project,
            self.root,
            "update-ref",
            "-m",
            receipt.message,
            "--stdin",
            data=transaction.encode(),
            reflog_action=receipt.message,
            before_ref_commit=verified,
            ref_receipt=receipt,
        )

    async def _reset_head(self, target: str, *, mixed: bool) -> None:
        if mixed:
            await self.projects.run_review_git(
                self.root, "read-tree", "--reset", target, index_file=self.alternate
            )

        async def apply_index() -> None:
            if mixed:
                self._start()
                self._publish()

        try:
            await self._reset_ref(target, apply_index)
        except BaseException as error:
            self._rollback_if_aborted()
            if (
                self.phase == "published"
                and self.receipt.outcome == "unknown"
                and self.original is not None
            ):
                raise ConflictError(
                    "리셋 참조 결과를 확인할 수 없습니다. "
                    f"이전 인덱스 백업 경로는 {self.original}입니다."
                ) from error
            raise
        finally:
            if self.original is not None and (
                self.phase == "started" or self.receipt.outcome == "committed"
            ):
                await defer_git_cancellation(asyncio.to_thread(_discard_index, self.original))

    async def _reset_snapshot(self) -> str:
        root, head, index = self.root, self.state.head, self.alternate
        git = self.projects.run_review_git
        flags = await git(root, "ls-files", "-v", "-z", index_file=index, limit=32_000_000)
        assumed = b"".join(row[2:] + b"\0" for row in flags.split(b"\0") if row[:1].islower())
        if assumed:
            await git(
                root,
                "update-index",
                "--no-assume-unchanged",
                "-z",
                "--stdin",
                index_file=index,
                data=assumed,
            )
        await git(root, "update-index", "--no-split-index", index_file=index)
        await git(root, "add", "-u", index_file=index)
        tree = (await git(root, "write-tree", index_file=index)).decode().strip()
        return (
            (
                await git(
                    root,
                    "-c",
                    "user.name=SSD Studio",
                    "-c",
                    "user.email=studio@localhost",
                    "commit-tree",
                    tree,
                    "--no-gpg-sign",
                    *(["-p", head] if head else []),
                    "-m",
                    "SSD Studio reset snapshot",
                    index_file=index,
                )
            )
            .decode()
            .strip()
        )

    async def _prepare_checkout(
        self, snapshot: str, target: str, raw_backup: Path
    ) -> tuple[bool, list[str]]:
        root, index, alternate = self.root, self.index, self.alternate
        git = self.projects.run_review_git
        affected = await git(
            root,
            "diff",
            *git_commands.PATCH,
            "--diff-filter=a",
            "--name-only",
            "-z",
            snapshot,
            target,
            "--",
            limit=32_000_000,
        )
        saved = await defer_git_cancellation(
            asyncio.to_thread(_back_up_raw_files, root, affected, raw_backup)
        )
        common = Path(
            os.fsdecode(
                (
                    await git(root, "rev-parse", "--path-format=absolute", "--git-common-dir")
                ).removesuffix(b"\n")
            )
        )
        shadow = alternate.parent / "checkout"
        await defer_git_cancellation(
            asyncio.to_thread(_prepare_reset_checkout, shadow, common, index.parent, snapshot)
        )
        checkout = [
            f"--git-dir={shadow}",
            f"--work-tree={root}",
            "-c",
            f"core.hooksPath={shadow / 'hooks'}",
            "checkout",
            "--quiet",
            "--detach",
            "--no-overwrite-ignore",
            "--no-recurse-submodules",
        ]
        return saved, checkout

    async def _hard_reset(self, target: str) -> None:
        root, project, alternate = self.root, self.project, self.alternate
        if self.original is None:
            await self.projects.run_review_git(root, "read-tree", "--empty", index_file=alternate)
        snapshot = await self._reset_snapshot()
        raw_backup = alternate.with_name("raw-preimage")
        saved, checkout = await self._prepare_checkout(snapshot, target, raw_backup)
        recovery_id = uuid4().hex
        recovery = f"refs/ssd-studio/reset-recovery/{recovery_id}"
        saved_files = self.index.parent / f"ssd-reset-recovery-{recovery_id}"
        files_moved = False

        async def apply_checkout() -> None:
            nonlocal files_moved
            await self.repos.confirmed_state(root, self.state.version)
            if saved:
                os.replace(raw_backup, saved_files)
                files_moved = True
            self._start()
            await self.projects.run_git_action(
                project, root, *checkout, target, "--", index_file=alternate
            )
            self._publish()

        async def discard_backup() -> None:
            if self.original is not None:
                await asyncio.to_thread(_discard_index, self.original)
            if files_moved:
                try:
                    await asyncio.to_thread(shutil.rmtree, saved_files)
                except OSError:
                    _LOG.warning("Reset file backup cleanup failed: %s", saved_files, exc_info=True)
            try:
                await self.projects.run_git_action(
                    project, root, "update-ref", "-d", recovery, snapshot
                )
            except StudioError:
                _LOG.warning("Hard reset recovery ref cleanup failed: %s", recovery, exc_info=True)

        try:
            await self.projects.run_git_action(project, root, "update-ref", recovery, snapshot)
            await self._reset_ref(target, apply_checkout)
        except BaseException as exc:
            if self.phase == "prepared" or self.receipt.outcome == "committed":
                await defer_git_cancellation(discard_backup())
                raise
            detail = f" 현재 작업 파일을 보존했습니다. 리셋 전 스냅샷은 {recovery}에 있습니다."
            if files_moved:
                detail += f" 원본 파일은 {saved_files}에 있습니다."
            try:
                self._rollback_if_aborted()
            except (StudioError, OSError) as failure:
                raise ConflictError(f"{failure}{detail}") from failure
            if self.original is not None:
                detail += f" 원래 인덱스 백업 경로는 {self.original}입니다."
            raise ConflictError(f"리셋을 완료하지 못했습니다.{detail}") from exc
        await defer_git_cancellation(discard_backup())
