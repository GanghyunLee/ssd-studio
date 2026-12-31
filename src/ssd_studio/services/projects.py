"""프로젝트 등록과 Workspace(루트 + Git Worktree) 관리.

Workspace는 저장하지 않고 매번 `git worktree list --porcelain`에서 유도한다. git 실행 파일이 없거나
Git 저장소가 아니면 루트 하나만 보여 준다(프로젝트 자체는 계속 쓸 수 있어야 한다). Git 저장소인데
목록을 얻지 못하면 루트만 돌려주지 않고 `UnavailableError`(503)를 낸다(`_git_layout` 참고).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import secrets
import shutil
import subprocess
import sys
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Coroutine
from contextlib import AsyncExitStack, suppress
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from ssd_studio._checkout import (
    PROBE_ARG,
    normalize_path,
    probe_workspace_path,
    project_kind,
    removal_lock,
)
from ssd_studio.errors import (
    ConflictError,
    InvalidRequestError,
    NotFoundError,
    StudioError,
    UnavailableError,
)
from ssd_studio.models import Project, Workspace
from ssd_studio.services import git_index
from ssd_studio.services._proc import (
    NO_WINDOW,
    TREE_SPAWN_FLAGS,
    ProcessTree,
    ProtectedEnv,
    child_env,
    decode_output,
)
from ssd_studio.services.events import EventBus
from ssd_studio.services.state import StateStore, StoredProject, StudioState

_LOG = logging.getLogger(__name__)
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_WINDOWS_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10))} | {
    f"LPT{i}" for i in range(1, 10)
}
_MAX_REMEMBERED_REMOVALS = 64
_RMDIR_ATTEMPTS = 5
_RMDIR_RETRY_DELAY = 0.2
_REVIEW_GIT_OUTPUT = 1_000_000
_REVIEW_GIT_TIMEOUT = 15
_CHECKOUT_GIT_TIMEOUT = 180


def find_git() -> str | None:
    return shutil.which("git")


def workspace_id_for(path: str | os.PathLike[str]) -> str:
    return hashlib.sha1(normalize_path(path).encode("utf-8")).hexdigest()[:12]


class GitError(ConflictError):
    code = "git_error"


@dataclass
class GitRefReceipt:
    message: str
    submitted: bool = False
    committed: bool = False

    @property
    def outcome(self) -> Literal["committed", "aborted", "unknown"]:
        if self.committed:
            return "committed"
        # A later ref value or reflog entry cannot prove a lost acknowledgement.
        return "unknown" if self.submitted else "aborted"


@dataclass(frozen=True)
class GitMergeGuard:
    hooks: Path
    original_hooks: Path
    head: str
    branch_ref: str


class WorktreeRemoval(BaseModel):
    """Worktree 제거 결과. 제거되지 않았으면 예외가 나므로 `removed`는 항상 true다.

    `already_removed`: 이 요청 전에 이미 제거돼 있었다.
    `leftover_path`: Git 등록은 없어졌지만 지우지 못한 폴더. 다른 프로세스가 그 폴더를 쓰고
    있거나(Windows) 파일이 남은 경우다. 비어 있지 않은 폴더는 사용자 파일일 수 있어 지우지 않는다.
    """

    removed: bool = True
    already_removed: bool = False
    leftover_path: str | None = None


@dataclass(frozen=True)
class _Worktree:
    path: str  # worktree 최상위 (git 출력 기준)
    head: str | None
    branch: str | None
    bare: bool
    locked: bool
    prunable: bool
    registration: str = ""


class ProjectService:
    def __init__(
        self,
        state: StateStore,
        events: EventBus,
        *,
        git: str | None,
        protected_env: ProtectedEnv | None = None,
    ) -> None:
        """`git`: git 실행 파일 경로. None이면 모든 프로젝트를 Git이 아닌 것으로 다룬다.

        `protected_env`: git 자식 환경에서 뺄 변수 목록(EnvironmentService와 공유). 저장소의
        hook이나 설정된 명령(core.fsmonitor 등)이 git 자식으로 실행되기 때문이다.
        """
        self._state = state
        self._events = events
        self._git = git
        self._protected = protected_env or ProtectedEnv()
        self._checkout_slots = asyncio.Semaphore(2)
        self._reaping: set[asyncio.Task[int]] = set()
        self._listed_paths: dict[str, OrderedDict[tuple[str, str], tuple[str, int]]] = {}
        # 제거한 worktree: workspace_id → (project_id, 폴더). 재요청에 답하기 위해 메모리에만 둔다.
        self._removed: OrderedDict[str, tuple[str, str]] = OrderedDict()
        self.git_write = asyncio.Lock()
        self._checkout_keys: dict[str, str] = {}

    def checkout_key(self, workspace_id: str) -> str:
        return self._checkout_keys.get(workspace_id, workspace_id)

    # --- 프로젝트 ---

    def list(self) -> list[Project]:
        return [self._project(p) for p in self._state.projects()]

    def get(self, project_id: str) -> Project:
        return self._project(self._stored(project_id))

    def register(self, path: str, name: str | None = None) -> Project:
        """디렉터리를 프로젝트로 등록한다. 이미 등록된 경로면 기존 프로젝트를 돌려준다."""
        raw = Path(path.strip()).expanduser() if path else Path()
        if not path or not raw.is_absolute():
            raise InvalidRequestError("프로젝트 경로는 절대 경로여야 한다.")
        if not raw.is_dir():
            raise InvalidRequestError(f"디렉터리가 없다: {path}")
        resolved = os.path.normpath(os.path.abspath(raw))
        key = normalize_path(resolved)
        label = _validate_name(name) if name is not None else (Path(resolved).name or resolved)

        def add(state: StudioState) -> tuple[StoredProject, bool]:
            for existing in state.projects:
                if normalize_path(existing.path) == key:
                    return existing, False
            stored = StoredProject(id=secrets.token_hex(6), name=label, path=resolved)
            state.projects.append(stored)
            return stored, True

        stored, created = self._state.update(add)
        if created:
            self._publish(stored.id)
        return self._project(stored)

    def rename(self, project_id: str, name: str) -> Project:
        label = _validate_name(name)

        def change(state: StudioState) -> StoredProject:
            for project in state.projects:
                if project.id == project_id:
                    project.name = label
                    return project
            raise NotFoundError(f"프로젝트를 찾을 수 없다: {project_id}")

        stored = self._state.update(change)
        self._publish(project_id)
        return self._project(stored)

    def unregister(self, project_id: str) -> None:
        """등록만 해제한다. 파일은 건드리지 않는다. 프로젝트에 딸린 산출물 등록도 함께 지운다."""

        def remove(state: StudioState) -> None:
            before = len(state.projects)
            state.projects = [p for p in state.projects if p.id != project_id]
            if len(state.projects) == before:
                raise NotFoundError(f"프로젝트를 찾을 수 없다: {project_id}")
            state.artifacts = [a for a in state.artifacts if a.project_id != project_id]
            state.review_comments = [c for c in state.review_comments if c.project_id != project_id]

        self._state.update(remove)
        self._listed_paths.pop(project_id, None)
        self._publish(project_id)
        self._events.publish({"type": "artifacts_changed", "project_id": project_id})

    # --- Workspace ---

    async def find_workspace(self, project_id: str, workspace_id: str) -> Workspace | None:
        entries = await self._workspaces(self._stored(project_id), only_id=workspace_id)
        return entries[0] if entries else None

    async def workspaces(
        self,
        project_id: str,
        *,
        verify_checkout: str | None = None,
        discovery: bool = False,
        discover_checkout: str | None = None,
    ) -> list[Workspace]:
        stored = self._stored(project_id)
        if not verify_checkout and not discovery and not discover_checkout:
            return await self._workspaces(stored)
        pairs = await self._workspace_pairs(
            stored,
            review=bool(verify_checkout or discover_checkout),
            verify_id=verify_checkout or discover_checkout,
            discovery=discovery,
        )
        for workspace, tree in pairs:
            if workspace.id != verify_checkout or workspace.is_main or not tree:
                continue
            workspace.checkout_available = not tree.prunable and await self._verify_checkout(
                Path(stored.path), workspace.path, tree
            )
        return [workspace for workspace, _ in pairs]

    async def _verify_checkout(self, cwd: Path, path: str, tree: _Worktree) -> bool:
        output = await self.run_review_git(
            cwd, "rev-parse", "--git-common-dir", seconds=_CHECKOUT_GIT_TIMEOUT
        )
        common = cwd / os.fsdecode(output.removesuffix(b"\n"))

        async def links() -> bool:
            return await self._checkout_io("links", path, tree.path, str(common)) == "ok"

        if not await links():
            return False
        # Ask Git for the current ref, including on reftable repositories. Do not run Git
        # inside the target directory, which may have been replaced during verification.
        trees = await self._list_worktrees(str(cwd), _REVIEW_GIT_OUTPUT, _CHECKOUT_GIT_TIMEOUT)
        current = next((item for item in trees if item.path == tree.path), None)
        if current is None or current.prunable or current.bare:
            return False
        if current.branch != tree.branch or (tree.branch is None and current.head != tree.head):
            raise ConflictError("확인 중 워크트리의 HEAD가 바뀌었습니다.")
        # Even locked checkouts can disappear during the Git read without becoming prunable.
        return await links()

    async def _checkout_io(self, *args: str) -> str:
        value, _ = await self._run_checkout_probe(*args)
        return value

    async def _run_checkout_probe(self, *args: str) -> tuple[str, int]:
        # A thread blocked in a filesystem call cannot cooperate with cancellation.
        # A dedicated worker lets us stop just that probe and recover its slot.
        if getattr(sys, "frozen", False):
            from ssd_studio.update_launcher import CONSOLE_EXE_NAME

            command = [str(Path(sys.executable).with_name(CONSOLE_EXE_NAME)), PROBE_ARG]
        else:
            command = [sys.executable, "-I", "-m", "ssd_studio._checkout"]
        try:
            async with asyncio.timeout(_CHECKOUT_GIT_TIMEOUT), self._checkout_slots:
                process = await asyncio.create_subprocess_exec(
                    *command,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    creationflags=NO_WINDOW,
                )
                try:
                    output, _ = await process.communicate(json.dumps(args).encode("ascii") + b"\n")
                finally:
                    if process.returncode is None:
                        with suppress(ProcessLookupError):
                            process.kill()
                        # A kernel I/O wait may outlast the kill request. Reap it in
                        # the background without holding a slot past the grace period.
                        reaper = asyncio.create_task(process.wait())
                        self._reaping.add(reaper)
                        reaper.add_done_callback(self._reaping.discard)
                        await asyncio.wait({reaper}, timeout=1)
                if not process.returncode:
                    value, revision = json.loads(output)
                    if isinstance(value, str) and isinstance(revision, int):
                        return value, revision
        except (OSError, ValueError, TimeoutError) as exc:
            raise UnavailableError("워크트리 파일 확인을 마치지 못했습니다.") from exc
        raise UnavailableError("워크트리 확인 프로세스가 실패했습니다.")

    async def worktree_by_root(self, project_id: str, checkout: Path) -> Workspace | None:
        """Match the checkout itself even for a project registered below its root."""
        pairs = await self._workspace_pairs(
            self._stored(project_id),
            review=True,
            require_project_directory=True,
            only_root=checkout,
            verify_id=workspace_id_for(checkout),
        )
        return next(
            (
                ws
                for ws, tree in pairs
                if tree
                and ws.kind == "worktree"
                and not ws.prunable
                and Path(tree.path) == checkout
            ),
            None,
        )

    async def review_workspace(
        self, project_id: str, workspace_id: str, *, require_project_directory: bool = False
    ) -> tuple[Workspace, Path, str | None]:
        stored = self._stored(project_id)
        self._require_git()
        for workspace, worktree in await self._workspace_pairs(
            stored,
            review=True,
            only_id=workspace_id,
            require_project_directory=require_project_directory,
        ):
            if worktree is None:
                raise ConflictError("Git 저장소가 아니다.", code="not_git")
            if worktree.prunable or not await asyncio.to_thread(os.path.isdir, workspace.path):
                break
            root = Path(worktree.path)
            project_git, workspace_git = await asyncio.gather(
                self._review_common_dir(Path(stored.path)), self._review_common_dir(root)
            )
            if project_git != workspace_git:
                break
            head = worktree.head
            if head is not None and not head.strip("0"):
                head = None  # unborn branch
            return workspace, root, head
        raise NotFoundError(f"Workspace를 찾을 수 없다: {workspace_id}")

    async def run_review_git(
        self,
        root: Path,
        *args: str,
        limit: int = _REVIEW_GIT_OUTPUT,
        seconds: int = _REVIEW_GIT_TIMEOUT,
        data: bytes | None = None,
        index_file: Path | None = None,
        truncate_output: bool = False,
        digest_output: bool = False,
    ) -> bytes:
        result = await self._run_git(
            str(root),
            *args,
            review_limit=limit,
            seconds=seconds,
            data=data,
            index_file=index_file,
            truncate_output=truncate_output,
            digest_output=digest_output,
        )
        if result.returncode != 0:
            raise UnavailableError(_git_message(result, args[0]))
        return result.stdout

    async def run_git_action(
        self,
        project_id: str,
        root: Path,
        *args: str,
        network: bool = False,
        data: bytes | None = None,
        index_file: Path | None = None,
        reflog_action: str | None = None,
        before_ref_commit: Callable[[], Awaitable[None]] | None = None,
        ref_receipt: GitRefReceipt | None = None,
        merge_guard: GitMergeGuard | None = None,
    ) -> str:
        try:
            result = await self._run_git(
                str(root),
                *args,
                review_limit=_REVIEW_GIT_OUTPUT,
                data=data,
                action=True,
                network=network,
                index_file=index_file,
                reflog_action=reflog_action,
                before_ref_commit=before_ref_commit,
                ref_receipt=ref_receipt,
                merge_guard=merge_guard,
            )
        finally:
            # Failed merges can still change the checkout.
            self._publish(project_id)
        output = decode_output(result.stdout + result.stderr).strip()
        output = mask_git_urls(output)
        if result.returncode:
            raise GitError(output or "Git 작업에 실패했습니다.")
        if ref_receipt is not None and not ref_receipt.committed:
            raise GitError("Git 참조 갱신 완료 응답을 확인할 수 없습니다.")
        return output

    async def _review_common_dir(self, cwd: Path, *, seconds: int = _REVIEW_GIT_TIMEOUT) -> str:
        output = await self.run_review_git(cwd, "rev-parse", "--git-common-dir", seconds=seconds)
        folder = cwd / os.fsdecode(output.removesuffix(b"\n"))
        return normalize_path(await asyncio.to_thread(os.path.realpath, folder))

    async def resolve_workspace(
        self, workspace_id: str, *, project_id: str | None = None
    ) -> tuple[Project, Workspace]:
        projects = [self._stored(project_id)] if project_id else self._state.projects()
        results = await asyncio.gather(
            *(self._workspaces(p, only_id=workspace_id) for p in projects), return_exceptions=True
        )
        failure: StudioError | None = None
        for stored, workspaces in zip(projects, results, strict=True):
            if isinstance(workspaces, StudioError):
                # 다른 프로젝트의 git 실패가 이 조회를 막지 않게 한다.
                failure = failure or workspaces
                continue
            if isinstance(workspaces, BaseException):
                raise workspaces
            if workspaces:
                return await asyncio.to_thread(self._project, stored), workspaces[0]
        if failure is not None:
            # 목록을 못 읽은 프로젝트에 있을 수 있으므로 "없음"으로 단정하지 않는다.
            raise failure
        raise NotFoundError(f"Workspace를 찾을 수 없다: {workspace_id}")

    async def add_worktree(
        self,
        project_id: str,
        branch: str,
        new_branch: bool,
        base: str | None = None,
        path: str | None = None,
    ) -> Workspace:
        stored = self._stored(project_id)
        self._require_git()
        branch = branch.strip()
        base = base.strip() if base else None
        if not branch or branch.startswith("-"):
            raise InvalidRequestError("브랜치 이름이 올바르지 않다.")
        if base is not None and not new_branch:
            raise InvalidRequestError("base는 새 브랜치를 만들 때만 쓸 수 있다.")
        if base is not None and base.startswith("-"):
            raise InvalidRequestError("base가 올바르지 않다.")
        if not self._project(stored).is_git:
            raise ConflictError("Git 저장소가 아니다.", code="not_git")
        check = await self._run_git(
            stored.path, "check-ref-format", "--branch", branch, review_limit=_REVIEW_GIT_OUTPUT
        )
        if check.returncode != 0:
            raise InvalidRequestError(f"브랜치 이름이 올바르지 않다: {branch}")
        worktrees, _ = await self._git_layout(stored.path, review=True)
        target = _worktree_target(worktrees[0].path, branch, path)
        target_str = str(target)
        if new_branch:
            args = ["worktree", "add", "-b", branch, "--", target_str, *([base] if base else [])]
        else:
            args = ["worktree", "add", "--", target_str, branch]
        async with self.git_write, AsyncExitStack() as locks:
            common = Path(await self._worktree_common_dir(stored))
            locks.enter_context(git_index.exclusive_lock(common / "ssd-worktree-add.lock"))
            await self.lock_containing_worktrees(locks, target, common, locked_common=common)
            result = await defer_git_cancellation(
                self._run_git(
                    stored.path, *args, review_limit=_REVIEW_GIT_OUTPUT, action=True, network=True
                )
            )
            if result.returncode:
                raise GitError(_git_message(result, "worktree"))
        self._publish(project_id)
        for workspace, worktree in await self._workspace_pairs(stored, review=True):
            if worktree is not None and normalize_path(worktree.path) == normalize_path(target):
                return workspace
        raise StudioError("worktree를 만들었지만 목록에서 찾지 못했다.", code="git_error")

    async def check_worktree_removal(
        self, project_id: str, workspace_id: str, *, force: bool = False
    ) -> Workspace | None:
        """제거 전에 되돌릴 수 없는 일(터미널 닫기 등)을 하기 전의 사전 검사.

        이 프로젝트의 제거 가능한 worktree면 그 Workspace, 이번 실행 중 이미 제거한 것이면 None.
        없거나 main이거나 잠겼거나 `force` 없이 변경 사항이 있으면 `remove_worktree`와 같은 오류를
        낸다. git이 실제 제거에서 다른 이유로 거부할 수는 있다.
        """
        async with self.git_write:
            workspace, *_ = await self._removal_target(
                self._stored(project_id), workspace_id, force
            )
            return workspace

    async def lock_containing_worktrees(
        self,
        locks: AsyncExitStack,
        *paths: Path,
        held: tuple[Path, ...] = (),
        locked_common: Path | None = None,
    ) -> None:
        seen = set(held)
        outer_locks: set[Path] = set()
        if locked_common:
            outer_locks.add(
                await asyncio.to_thread(locked_common.resolve) / "ssd-worktree-add.lock"
            )
        for path in paths:
            root = await asyncio.to_thread(path.resolve)
            # A different checkout can keep its metadata inside the admin
            # directory that Git removes together with a linked worktree.
            for ancestor in root.parents:
                if ancestor.parent.name.lower() != "worktrees":
                    continue
                lock = ancestor.parent.parent / "ssd-worktree-add.lock"
                if lock not in outer_locks and (
                    lock.exists() or (ancestor / "commondir").is_file()
                ):
                    locks.enter_context(git_index.exclusive_lock(lock))
                    outer_locks.add(lock)
            while parent := await self._checkout_io("containing", str(root)):
                if parent == "removing" or Path(parent) not in root.parents:
                    raise ConflictError("상위 Worktree의 제거 작업과 잠금을 확인하세요.")
                root = Path(parent)
                raw = await self.run_review_git(root, "rev-parse", "--absolute-git-dir")
                directory = Path(os.fsdecode(raw.removesuffix(b"\n")))
                if directory in seen:
                    break
                locks.enter_context(git_index.exclusive_lock(directory / "ssd-studio-write.lock"))
                seen.add(directory)

    async def _removal_target(
        self,
        stored: StoredProject,
        workspace_id: str,
        force: bool,
        locks: AsyncExitStack | None = None,
    ) -> tuple[Workspace | None, str, str, str]:
        self._require_git()
        for workspace, worktree in await self._workspace_pairs(
            stored, review=True, only_id=workspace_id, verify_id=workspace_id, identify_aliases=True
        ):
            if workspace.id != workspace_id:
                continue
            if workspace.is_main or worktree is None:
                raise ConflictError("main worktree는 제거할 수 없다.", code="main_worktree")
            if worktree.locked:
                # git은 잠긴 worktree를 --force 한 번으로는 지우지 않는다.
                raise GitError(
                    f"잠긴 worktree다. `git worktree unlock` 후 다시 시도한다: {worktree.path}"
                )
            registration = worktree.registration
            admin = Path(json.loads(registration)[0])
            common = str(admin.parent.parent)
            present = await self._checkout_io("directory", worktree.path) != "missing"
            if locks is not None:
                locks.enter_context(
                    git_index.exclusive_lock(Path(common) / "ssd-worktree-add.lock")
                )
                await self.lock_containing_worktrees(
                    locks, Path(worktree.path), Path(common), locked_common=Path(common)
                )
                for name in ("ssd-studio-write.lock", "index.lock"):
                    locks.enter_context(git_index.exclusive_lock(admin / name))
                if present:
                    locks.enter_context(git_index.exclusive_lock(removal_lock(Path(worktree.path))))
                current, _ = await self._git_layout(stored.path, review=True)
                if replace(worktree, registration="") not in current:
                    raise ConflictError("Worktree 등록 정보가 변경됐습니다.")
            await self._check_recovery_files(common, worktree.path, registration)
            if not force and present:
                status = await self._run_git(
                    worktree.path,
                    "status",
                    "--porcelain",
                    "--ignore-submodules=none",
                    review_limit=_REVIEW_GIT_OUTPUT,
                    truncate_output=True,
                )
                if status.returncode:
                    raise GitError(_git_message(status, "status"))
                if status.stdout.strip():
                    raise GitError(
                        "worktree에 커밋하지 않은 변경 사항이나 추적하지 않는 파일이 있다. "
                        "force로 제거하면 함께 삭제된다."
                    )
            return workspace, worktree.path, common, registration
        remembered = self._removed.get(workspace_id)
        if remembered is not None and remembered[0] == stored.id:
            return None, remembered[1], "", ""
        raise NotFoundError(f"Workspace를 찾을 수 없다(이미 제거되었을 수 있다): {workspace_id}")

    async def remove_worktree(
        self,
        project_id: str,
        workspace_id: str,
        force: bool = False,
        *,
        before_remove: Callable[[Path | None], Awaitable[None]] | None = None,
    ) -> WorktreeRemoval:
        async with self.git_write, AsyncExitStack() as locks:
            stored = self._stored(project_id)
            workspace, path, common, registration = await self._removal_target(
                stored, workspace_id, force, locks
            )
            if before_remove is not None:
                await before_remove(Path(path) if workspace is not None else None)
            if workspace is None:
                leftover = await asyncio.to_thread(_remove_empty_dir, path)
                return WorktreeRemoval(already_removed=True, leftover_path=leftover)
            if before_remove is not None or not force:
                await self._check_recovery_files(common, path, registration)
            return await defer_git_cancellation(
                self._remove_worktree(stored, workspace_id, path, force)
            )

    # --- 내부 ---

    def _stored(self, project_id: str) -> StoredProject:
        project = self._state.project(project_id)
        if project is not None:
            return project
        raise NotFoundError(f"프로젝트를 찾을 수 없다: {project_id}")

    def _project(self, stored: StoredProject, kind: str | None = None) -> Project:
        kind = kind or project_kind(Path(stored.path), check_git=self._git is not None)
        return Project(
            id=stored.id,
            name=stored.name,
            path=stored.path,
            is_git=self._git is not None and kind == "git",
            exists=kind != "missing",
        )

    def _publish(self, project_id: str) -> None:
        self._events.publish({"type": "projects_changed", "project_id": project_id})

    def _require_git(self) -> str:
        if self._git is None:
            raise UnavailableError("git을 찾을 수 없다.")
        return self._git

    async def _workspaces(
        self, stored: StoredProject, *, only_id: str | None = None
    ) -> list[Workspace]:
        return [workspace for workspace, _ in await self._workspace_pairs(stored, only_id=only_id)]

    async def _workspace_pairs(
        self,
        stored: StoredProject,
        *,
        review: bool = False,
        verify_id: str | None = None,
        discovery: bool = False,
        only_root: Path | None = None,
        only_id: str | None = None,
        require_project_directory: bool = False,
        identify_aliases: bool = False,
    ) -> list[tuple[Workspace, _Worktree | None]]:
        verifying = bool(verify_id)
        seconds = _CHECKOUT_GIT_TIMEOUT if verifying else _REVIEW_GIT_TIMEOUT
        project = (
            self._project(
                stored,
                await self._checkout_io("project" if self._git else "directory", stored.path),
            )
            if verifying
            else await asyncio.to_thread(self._project, stored)
        )
        if not project.exists:
            return []
        root = Workspace(
            id=workspace_id_for(stored.path), project_id=stored.id, path=stored.path, kind="root"
        )
        if not project.is_git:
            return [(root, None)] if only_id is None or root.id == only_id else []
        # Git 저장소인데 목록을 못 얻으면 루트만 돌려주지 않고 오류를 낸다(_git_layout).
        common = await self._worktree_common_dir(stored) if identify_aliases else ""
        worktrees, prefix = await self._git_layout(stored.path, review=review, seconds=seconds)
        pairs: list[tuple[Workspace, _Worktree | None]] = []
        # Only list endpoints may reuse a previously observed subdirectory mapping.
        # Action paths and the verification target always probe the actual directory.
        known = self._listed_paths.setdefault(stored.id, OrderedDict())
        for index, worktree in enumerate(worktrees):
            if worktree.bare or (only_root is not None and Path(worktree.path) != only_root):
                continue
            path = worktree.path
            revision = 0
            if identify_aliases and index != 0:
                if only_id not in (workspace_id_for(path), workspace_id_for(Path(path) / prefix)):
                    continue
                try:
                    registration = await self._checkout_io("admin", common, path)
                except UnavailableError as exc:
                    raise ConflictError("Worktree 등록 정보를 확인할 수 없습니다.") from exc
                worktree = replace(worktree, registration=registration)
            if prefix:
                key = (path, prefix)
                cached = known.get(key) if verifying or discovery else None
                candidate = Path(path) / prefix
                candidates = (workspace_id_for(path), workspace_id_for(candidate))
                if only_id is not None and only_id not in candidates:
                    continue
                target = verify_id in candidates
                if not target and (verifying or cached):
                    # Unknown sibling paths stay provisional until a regular listing.
                    # A stalled sibling must never occupy a verification slot.
                    path, revision = cached or (path, 0)
                else:
                    if verifying:
                        path, revision = await self._run_checkout_probe("path", path, prefix)
                    else:
                        path, revision = await asyncio.to_thread(probe_workspace_path, path, prefix)
                    if key not in known or known[key][1] < revision:
                        known[key] = (path, revision)
                        known.move_to_end(key)
                        if len(known) > 4096:
                            known.popitem(last=False)
            if require_project_directory and Path(path) != Path(worktree.path) / prefix:
                continue
            workspace_id = workspace_id_for(path)
            if prefix and path != worktree.path:
                self._checkout_keys[workspace_id] = workspace_id_for(worktree.path)
            if only_id is not None and workspace_id != only_id:
                continue
            if identify_aliases and index != 0:
                # A caller can reuse a subdirectory ID after server restart,
                # before that project's workspace list has been requested.
                projects = self._state.projects()
                resolved = json.loads(
                    await self._checkout_io("aliases", *(p.path for p in projects))
                )
                root_id = workspace_id_for(worktree.path)
                for registered, real in zip(projects, resolved, strict=True):
                    if Path(real).is_relative_to(worktree.path):
                        self._checkout_keys[workspace_id_for(registered.path)] = root_id
                    for name in (registered.path, real):
                        for tree in worktrees:
                            if not tree.bare and Path(name).is_relative_to(tree.path):
                                relative = Path(name).relative_to(tree.path)
                                alias = workspace_id_for(Path(worktree.path) / relative)
                                self._checkout_keys[alias] = root_id
            is_main = index == 0
            pairs.append(
                (
                    Workspace(
                        id=workspace_id,
                        checkout_root_id=workspace_id_for(worktree.path) if prefix else None,
                        path_revision=revision,
                        project_id=stored.id,
                        path=path,
                        kind="root" if is_main else "worktree",
                        branch=worktree.branch,
                        head=worktree.head,
                        is_main=is_main,
                        locked=worktree.locked,
                        prunable=worktree.prunable,
                    ),
                    worktree,
                )
            )
        return pairs

    async def _git_layout(
        self, cwd: str, *, review: bool = False, seconds: int = _REVIEW_GIT_TIMEOUT
    ) -> tuple[list[_Worktree], str]:
        """(worktree 목록, 등록 경로의 저장소 내 하위 경로). Git 저장소에서만 부른다.

        목록을 얻지 못하면 git stderr를 담아 `UnavailableError`를 낸다. 루트만 돌려주면 클라이언트가
        일시적 실패를 "worktree가 제거됨"으로 읽고 그 Workspace의 에이전트 Run을 정리하기 때문이다.
        """
        limit = _REVIEW_GIT_OUTPUT if review else None
        prefix_result = await self._run_git(
            cwd, "rev-parse", "--show-prefix", review_limit=limit, seconds=seconds
        )
        prefix = ""
        if prefix_result.returncode == 0:
            prefix = decode_output(prefix_result.stdout).rstrip("\n")
        elif review:
            raise UnavailableError(_git_message(prefix_result, "rev-parse"))
        return await self._list_worktrees(cwd, limit, seconds), prefix

    async def _list_worktrees(self, cwd: str, limit: int | None, seconds: int) -> list[_Worktree]:
        result = await self._run_git(
            cwd, "worktree", "list", "--porcelain", "-z", review_limit=limit, seconds=seconds
        )
        nul = True
        if result.returncode != 0 and b"-z" in result.stderr:
            # git 2.36 미만은 -z가 없다.
            result = await self._run_git(
                cwd, "worktree", "list", "--porcelain", review_limit=limit, seconds=seconds
            )
            nul = False
        if result.returncode != 0:
            message = decode_output(result.stderr).strip() or f"종료 코드 {result.returncode}"
            _LOG.warning("git worktree list 실패 (%s): %s", cwd, message)
            raise UnavailableError(f"git worktree 목록을 읽지 못했다: {message}")
        worktrees = parse_worktree_porcelain(result.stdout.decode("utf-8", "replace"), nul=nul)
        if not worktrees:
            raise UnavailableError("git worktree 목록이 비어 있다.")
        return worktrees

    async def _run_git(
        self,
        cwd: str,
        *args: str,
        review_limit: int | None = None,
        seconds: int = _REVIEW_GIT_TIMEOUT,
        data: bytes | None = None,
        action: bool = False,
        network: bool = False,
        truncate_output: bool = False,
        digest_output: bool = False,
        index_file: Path | None = None,
        reflog_action: str | None = None,
        before_ref_commit: Callable[[], Awaitable[None]] | None = None,
        ref_receipt: GitRefReceipt | None = None,
        merge_guard: GitMergeGuard | None = None,
    ) -> subprocess.CompletedProcess[bytes]:
        git = self._require_git()
        extra = {"GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0"}
        unset = self._protected.names
        if review_limit is not None:
            # Use the registered checkout even if the server inherited another Git environment.
            unset += tuple(name for name in os.environ if name.upper().startswith("GIT_"))
            extra.update(
                GIT_LITERAL_PATHSPECS="1",
                GIT_NO_REPLACE_OBJECTS="1",
                GIT_NO_LAZY_FETCH="1",
                GIT_ALLOW_PROTOCOL="",
            )
            if index_file is not None:
                extra["GIT_INDEX_FILE"] = str(index_file)
            if reflog_action is not None:
                extra["GIT_REFLOG_ACTION"] = reflog_action
            if merge_guard is not None:
                extra.update(
                    GIT_CONFIG_COUNT="1",
                    GIT_CONFIG_KEY_0="core.hooksPath",
                    GIT_CONFIG_VALUE_0=merge_guard.hooks.as_posix(),
                    SSD_STUDIO_MERGE_HOOKS=merge_guard.hooks.as_posix(),
                    SSD_STUDIO_ORIGINAL_HOOKS=merge_guard.original_hooks.as_posix(),
                    SSD_STUDIO_MERGE_HEAD=merge_guard.head,
                    SSD_STUDIO_MERGE_BRANCH=merge_guard.branch_ref,
                    SSD_STUDIO_HOOK_SUFFIX=".exe" if os.name == "nt" else "",
                )
            if action:
                # Stash invokes clean with its own magic pathspec. Only file commands
                # and submodule paths accept a user-selected path.
                if args[0] not in ("add", "reset", "restore", "rm", "submodule"):
                    del extra["GIT_LITERAL_PATHSPECS"]
                extra.update(GIT_EDITOR="true", GIT_MERGE_AUTOEDIT="no", GCM_INTERACTIVE="Never")
                if network:
                    del extra["GIT_ALLOW_PROTOCOL"]
                    if args[:2] == ("worktree", "add"):
                        del extra["GIT_NO_LAZY_FETCH"]
        env = child_env(extra, unset)
        try:
            if review_limit is not None:
                return await _run_bounded_git(
                    [
                        git,
                        "--no-pager",
                        "-c",
                        "core.fsmonitor=false",
                        "-c",
                        "submodule.recurse=false",
                        "-c",
                        "fetch.recurseSubmodules=false",
                        *(["-c", "core.splitIndex=false"] if index_file is not None else []),
                        *(
                            ["-c", "core.logAllRefUpdates=always"]
                            if reflog_action is not None
                            else []
                        ),
                        *args,
                    ],
                    cwd,
                    env,
                    review_limit,
                    data,
                    seconds=120 if action else seconds,
                    before_ref_commit=before_ref_commit,
                    ref_receipt=ref_receipt,
                    truncate_output=truncate_output or (action and args[0] == "merge"),
                    digest_output=digest_output,
                )
            return await asyncio.to_thread(
                subprocess.run,
                [git, *args],
                cwd=cwd,
                env=env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=120,
                creationflags=NO_WINDOW,
                check=False,
            )
        except TimeoutError as exc:
            raise UnavailableError("Git 명령의 실행 시간 제한을 넘었다.") from exc
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise UnavailableError(f"git을 실행하지 못했다: {exc}") from exc

    async def _worktree_common_dir(self, stored: StoredProject) -> str:
        raw = await self.run_review_git(
            Path(stored.path), "rev-parse", "--path-format=absolute", "--git-common-dir"
        )
        return os.fsdecode(raw.removesuffix(b"\n"))

    async def _check_recovery_files(self, common: str, path: str, registration: str) -> None:
        try:
            backup, stores = json.loads(
                await self._checkout_io("backups", common, path, registration, "refs")
            )
            if not backup:
                for store in stores:
                    refs = await self.run_review_git(
                        Path(store),
                        f"--git-dir={store}",
                        "for-each-ref",
                        "--count=1",
                        "--format=%(refname)",
                        "refs/ssd-studio/reset-recovery/",
                    )
                    if refs:
                        backup = f"{store} ({os.fsdecode(refs).strip()})"
                        break
                if (
                    stores
                    and registration
                    and not backup
                    and await self._checkout_io("admin", common, path) != registration
                ):
                    raise ConflictError("Worktree 등록 정보가 변경됐습니다.")
        except UnavailableError as exc:
            raise ConflictError("Worktree 복구 자료를 확인할 수 없습니다.") from exc
        if backup:
            raise ConflictError(f"Worktree 제거 전에 복구 자료를 확인하고 보관하세요: {backup}")

    async def _remove_worktree(
        self, stored: StoredProject, workspace_id: str, path: str, force: bool
    ) -> WorktreeRemoval:
        args = ["worktree", "remove", *(["--force"] if force else []), "--", path]
        result = await self._run_git(
            stored.path, *args, review_limit=_REVIEW_GIT_OUTPUT, action=True
        )
        if result.returncode != 0:
            registered = await self._is_registered(stored.path, path)
            if registered is not False:
                # 검사 단계(변경 사항, 잠금)에서 거부됐다. 확인하지 못했으면 바뀌었을 수 있다.
                if registered is None:
                    self._publish(stored.id)
                raise GitError(_git_message(result, "worktree"))
            # git은 파일과 등록을 지운 뒤 폴더 삭제에서 실패할 수 있다(Windows에서 그 폴더를
            # 작업 디렉터리로 쓰는 프로세스가 있을 때). 등록이 없어졌으면 제거된 것이다.
            _LOG.info("worktree 등록은 제거됐지만 git이 실패했다: %s", _git_message(result, ""))
        self._removed[workspace_id] = (stored.id, path)
        while len(self._removed) > _MAX_REMEMBERED_REMOVALS:
            self._removed.popitem(last=False)
        self._publish(stored.id)
        leftover = await asyncio.to_thread(_remove_empty_dir, path)
        return WorktreeRemoval(leftover_path=leftover)

    async def _is_registered(self, cwd: str, path: str) -> bool | None:
        """worktree가 아직 등록돼 있는지. git 목록을 얻지 못하면 None."""
        try:
            worktrees, _ = await self._git_layout(cwd, review=True)
        except UnavailableError:
            return None
        key = normalize_path(path)
        return any(normalize_path(w.path) == key for w in worktrees)


async def defer_git_cancellation[T](work: Coroutine[object, object, T]) -> T:
    """Keep locks and temporary files alive until a critical Git step has settled."""
    task = asyncio.create_task(work)
    cancelled = None
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError as exc:
            cancelled = exc
    result = task.result()
    if cancelled is not None:
        raise cancelled
    return result


async def _wait_for_git_exit(
    process: asyncio.subprocess.Process, *readers: Awaitable[object]
) -> None:
    try:
        await asyncio.wait_for(asyncio.gather(*readers, process.wait(), return_exceptions=True), 2)
    except TimeoutError:
        # asyncio.Process has no public close method for its read pipes.
        if process.returncode is None:
            git_index.note_unconfirmed_exit(process.pid)
        transport = getattr(process, "_transport", None)
        if transport is not None:
            transport.close()


async def _run_bounded_git(
    args: list[str],
    cwd: str,
    env: dict[str, str],
    limit: int,
    data: bytes | None,
    *,
    seconds: int = _REVIEW_GIT_TIMEOUT,
    before_ref_commit: Callable[[], Awaitable[None]] | None = None,
    ref_receipt: GitRefReceipt | None = None,
    truncate_output: bool = False,
    digest_output: bool = False,
) -> subprocess.CompletedProcess[bytes]:
    process = await asyncio.create_subprocess_exec(
        *args,
        cwd=cwd,
        env=env,
        stdin=subprocess.DEVNULL if data is None else subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        creationflags=TREE_SPAWN_FLAGS,
        start_new_session=os.name != "nt",
    )
    try:
        tree = ProcessTree(process.pid, require_job=True)
    except OSError:
        with suppress(ProcessLookupError):
            process.kill()
        await defer_git_cancellation(_wait_for_git_exit(process))
        raise
    assert process.stdout is not None and process.stderr is not None
    if before_ref_commit is not None:
        stdout_reader = _read_git_ref_transaction(
            process, limit + 1, before_ref_commit, ref_receipt
        )
    elif digest_output:
        stdout_reader = _digest_git_output(process.stdout)
    else:
        stdout_reader = _read_git_output(process.stdout, limit + 1)
    output = asyncio.create_task(stdout_reader)
    errors = asyncio.create_task(_read_git_output(process.stderr, 4096))
    capture = asyncio.gather(output, errors)

    async def stop_process() -> None:
        try:
            if process.returncode is None:
                await asyncio.to_thread(tree.kill)
        finally:
            # Git may have exited while an SSH helper still owns the pipes.
            tree.close()
            await _wait_for_git_exit(process, capture, output, errors)

    async def cleanup(submitted: bool) -> None:
        try:
            # stderr may fail before the commit acknowledgement reaches stdout.
            if submitted and not output.done():
                with suppress(TimeoutError):
                    await asyncio.wait_for(asyncio.shield(output), 2)
            elif before_ref_commit is not None and not submitted:
                # A failed stderr reader can finish capture before the checkout unwinds.
                # Start Git's exit grace only after the callback has had a chance to abort.
                await asyncio.gather(output, return_exceptions=True)
                if process.returncode is None:
                    with suppress(TimeoutError):
                        await asyncio.wait_for(process.wait(), 2)
        finally:
            if submitted and not output.done():
                output.cancel()
            await stop_process()

    try:
        async with asyncio.timeout(seconds):
            if data is not None:
                assert process.stdin is not None
                process.stdin.write(data)
                if before_ref_commit is None:
                    process.stdin.close()
                else:
                    await process.stdin.drain()
            stdout, stderr = await asyncio.shield(capture)
            returncode = await process.wait()
    except BaseException:
        submitted = ref_receipt is not None and ref_receipt.submitted
        # Stop an unsubmitted callback before yielding to any other task.
        if before_ref_commit is not None and not submitted and not output.done():
            output.cancel()
        await defer_git_cancellation(cleanup(submitted))
        raise
    else:
        # Both readers and the process have already finished.
        tree.close()
    if not digest_output and len(stdout) > limit:
        if not truncate_output:
            raise UnavailableError("Git 검토 출력의 크기 제한을 넘었다.", code="review_limit")
        stdout = stdout[:limit]
    return subprocess.CompletedProcess(args, returncode, stdout, stderr)


async def _read_git_ref_transaction(
    process: asyncio.subprocess.Process,
    limit: int,
    before_commit: Callable[[], Awaitable[None]],
    receipt: GitRefReceipt | None,
) -> bytes:
    assert process.stdout is not None and process.stdin is not None
    try:
        started = await process.stdout.readline()
        if started.rstrip() == b"start: ok":
            prepared = await process.stdout.readline()
            if prepared.rstrip() == b"prepare: ok":
                # Git holds the reference locks until it receives commit or EOF.
                try:
                    await before_commit()
                except BaseException:
                    with suppress(OSError, TimeoutError):
                        async with asyncio.timeout(2):
                            process.stdin.write(b"abort\n")
                            await process.stdin.drain()
                            await process.stdout.readline()
                    raise
                process.stdin.write(b"commit\n")
                if receipt is not None:
                    receipt.submitted = True
                await process.stdin.drain()
                committed = await process.stdout.readline()
                if committed.rstrip() == b"commit: ok":
                    if receipt is not None:
                        receipt.committed = True
                elif committed:
                    raise GitError("Git 참조 갱신 응답을 확인할 수 없습니다.")
            elif prepared:
                raise GitError("Git 참조 갱신 준비 응답을 확인할 수 없습니다.")
        elif started:
            raise GitError("Git 참조 갱신 시작 응답을 확인할 수 없습니다.")
    finally:
        process.stdin.close()
    return await _read_git_output(process.stdout, limit)


async def _digest_git_output(stream: asyncio.StreamReader) -> bytes:
    digest = hashlib.sha256()
    while chunk := await stream.read(65_536):
        digest.update(chunk)
    return digest.digest()


async def _read_git_output(stream: asyncio.StreamReader, limit: int) -> bytes:
    data = bytearray()
    while chunk := await stream.read(65_536):
        data.extend(chunk[: limit - len(data)])
    return bytes(data)


def parse_worktree_porcelain(text: str, *, nul: bool) -> list[_Worktree]:
    """`git worktree list --porcelain [-z]` 출력. 첫 항목이 main worktree(또는 bare 저장소)다."""
    lines = text.split("\0") if nul else text.splitlines()
    records: list[dict[str, str]] = []
    current: dict[str, str] = {}
    for line in lines:
        if not line:
            if current:
                records.append(current)
                current = {}
            continue
        key, _, value = line.partition(" ")
        current[key] = value
    if current:
        records.append(current)
    worktrees: list[_Worktree] = []
    for record in records:
        if "worktree" not in record:
            continue
        branch = record.get("branch")
        worktrees.append(
            _Worktree(
                path=os.path.normpath(record["worktree"]),
                head=record.get("HEAD") or None,
                branch=branch.removeprefix("refs/heads/") if branch else None,
                bare="bare" in record,
                locked="locked" in record,
                prunable="prunable" in record,
            )
        )
    return worktrees


def _worktree_target(main: str, branch: str, path: str | None) -> Path:
    """새 worktree 경로. 기본값은 main worktree 옆의 `<저장소>-worktrees/<브랜치>`."""
    if path:
        target = Path(path).expanduser()
        if not target.is_absolute():
            raise InvalidRequestError("worktree 경로는 절대 경로여야 한다.")
    else:
        main_path = Path(main)
        target = main_path.parent / f"{main_path.name}-worktrees" / _dir_name(branch)
    if target.exists():
        raise ConflictError(f"이미 존재하는 경로다: {target}", code="path_exists")
    return Path(os.path.normpath(target))


def mask_git_urls(text: str) -> str:
    def mask(match: re.Match[str]) -> str:
        url = match.group().split("?", 1)[0].split("#", 1)[0]
        return re.sub(r"(?<=://)[^/]*@", "***@", url)

    return re.sub(r"(?<![\w+.-])(?:[a-zA-Z][\w+.-]*://|[\w.-]+@[\w.-]+:)\S+", mask, text)


def _git_message(result: subprocess.CompletedProcess[bytes], command: str) -> str:
    return mask_git_urls(decode_output(result.stderr).strip()) or f"git {command} 실패"


def _remove_empty_dir(path: str) -> str | None:
    """빈 폴더만 지운다(재귀 삭제는 하지 않는다). 남으면 그 경로, 없어졌으면 None.

    방금 닫은 터미널의 프로세스가 폴더 핸들을 놓을 때까지 잠깐 다시 시도한다.
    """
    for attempt in range(_RMDIR_ATTEMPTS):
        if not os.path.lexists(path):
            return None
        try:
            os.rmdir(path)
            return None
        except FileNotFoundError:
            return None
        except OSError:
            if attempt + 1 == _RMDIR_ATTEMPTS or not _is_empty_dir(path):
                return path
            time.sleep(_RMDIR_RETRY_DELAY)
    return path


def _is_empty_dir(path: str) -> bool:
    try:
        with os.scandir(path) as entries:
            return next(entries, None) is None
    except OSError:
        return False


def _validate_name(name: str) -> str:
    label = name.strip()
    if not label or len(label) > 200 or _CONTROL.search(label):
        raise InvalidRequestError("이름은 1~200자이며 제어 문자를 포함할 수 없다.")
    return label


def _dir_name(branch: str) -> str:
    name = re.sub(r"[^\w.-]+", "-", branch).strip(".-") or "worktree"
    if name.upper() in _WINDOWS_RESERVED:
        name = f"_{name}"
    return name[:100]
