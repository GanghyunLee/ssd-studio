"""프로젝트 등록과 Workspace(루트 + Git Worktree) 관리.

Workspace는 저장하지 않고 매번 `git worktree list --porcelain`에서 유도한다. git 실행 파일이 없거나
Git 저장소가 아니면 루트 하나만 보여 준다(프로젝트 자체는 계속 쓸 수 있어야 한다). Git 저장소인데
목록을 얻지 못하면 루트만 돌려주지 않고 `UnavailableError`(503)를 낸다(`_git_layout` 참고).
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import re
import secrets
import shutil
import subprocess
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path

from pydantic import BaseModel

from ssd_studio.errors import (
    ConflictError,
    InvalidRequestError,
    NotFoundError,
    StudioError,
    UnavailableError,
)
from ssd_studio.models import Project, Workspace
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


def find_git() -> str | None:
    return shutil.which("git")


def normalize_path(path: str | os.PathLike[str]) -> str:
    """비교·해시용 정규형. Windows에서는 대소문자와 구분자를 통일한다."""
    return os.path.normcase(os.path.normpath(os.path.abspath(path)))


def workspace_id_for(path: str | os.PathLike[str]) -> str:
    return hashlib.sha1(normalize_path(path).encode("utf-8")).hexdigest()[:12]


class GitError(ConflictError):
    code = "git_error"


@dataclass
class GitRefReceipt:
    message: str
    submitted: bool = False
    committed: bool = False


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
        # 제거한 worktree: workspace_id → (project_id, 폴더). 재요청에 답하기 위해 메모리에만 둔다.
        self._removed: OrderedDict[str, tuple[str, str]] = OrderedDict()

    # --- 프로젝트 ---

    def list(self) -> list[Project]:
        return [self._project(p) for p in self._state.snapshot().projects]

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
        self._publish(project_id)
        self._events.publish({"type": "artifacts_changed", "project_id": project_id})

    # --- Workspace ---

    async def workspaces(self, project_id: str) -> list[Workspace]:
        stored = self._stored(project_id)
        return await self._workspaces(stored)

    async def worktree_by_root(self, project_id: str, checkout: Path) -> Workspace | None:
        """Match the checkout itself even for a project registered below its root."""
        pairs = await self._workspace_pairs(
            self._stored(project_id), review=True, require_project_directory=True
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
            stored, review=True, require_project_directory=require_project_directory
        ):
            if workspace.id != workspace_id:
                continue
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
        data: bytes | None = None,
        index_file: Path | None = None,
        truncate_output: bool = False,
    ) -> bytes:
        result = await self._run_git(
            str(root),
            *args,
            review_limit=limit,
            data=data,
            index_file=index_file,
            truncate_output=truncate_output,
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

    async def _review_common_dir(self, cwd: Path) -> str:
        output = await self.run_review_git(cwd, "rev-parse", "--git-common-dir")
        folder = cwd / os.fsdecode(output.removesuffix(b"\n"))
        return normalize_path(await asyncio.to_thread(os.path.realpath, folder))

    async def resolve_workspace(self, workspace_id: str) -> tuple[Project, Workspace]:
        projects = self._state.snapshot().projects
        results = await asyncio.gather(
            *(self._workspaces(p) for p in projects), return_exceptions=True
        )
        failure: StudioError | None = None
        for stored, workspaces in zip(projects, results, strict=True):
            if isinstance(workspaces, StudioError):
                # 다른 프로젝트의 git 실패가 이 조회를 막지 않게 한다.
                failure = failure or workspaces
                continue
            if isinstance(workspaces, BaseException):
                raise workspaces
            for workspace in workspaces:
                if workspace.id == workspace_id:
                    return self._project(stored), workspace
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
        check = await self._run_git(stored.path, "check-ref-format", "--branch", branch)
        if check.returncode != 0:
            raise InvalidRequestError(f"브랜치 이름이 올바르지 않다: {branch}")
        worktrees, _ = await self._git_layout(stored.path)
        target = _worktree_target(worktrees[0].path, branch, path)
        target_str = str(target)
        if new_branch:
            args = ["worktree", "add", "-b", branch, "--", target_str, *([base] if base else [])]
        else:
            args = ["worktree", "add", "--", target_str, branch]
        await self._git_checked(stored.path, *args)
        self._publish(project_id)
        for workspace, worktree in await self._workspace_pairs(stored):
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
        stored = self._stored(project_id)
        self._require_git()
        for workspace, worktree in await self._workspace_pairs(stored):
            if workspace.id != workspace_id:
                continue
            if workspace.is_main or worktree is None:
                raise ConflictError("main worktree는 제거할 수 없다.", code="main_worktree")
            if worktree.locked:
                # git은 잠긴 worktree를 --force 한 번으로는 지우지 않는다.
                raise GitError(
                    f"잠긴 worktree다. `git worktree unlock` 후 다시 시도한다: {worktree.path}"
                )
            if not force and await asyncio.to_thread(os.path.isdir, worktree.path):
                status = await self._run_git(
                    worktree.path, "status", "--porcelain", "--ignore-submodules=none"
                )
                if status.returncode == 0 and status.stdout.strip():
                    raise GitError(
                        "worktree에 커밋하지 않은 변경 사항이나 추적하지 않는 파일이 있다. "
                        "force로 제거하면 함께 삭제된다."
                    )
            return workspace
        remembered = self._removed.get(workspace_id)
        if remembered is not None and remembered[0] == project_id:
            return None
        raise NotFoundError(f"Workspace를 찾을 수 없다(이미 제거되었을 수 있다): {workspace_id}")

    async def remove_worktree(
        self, project_id: str, workspace_id: str, force: bool = False
    ) -> WorktreeRemoval:
        """`git worktree remove`. 같은 서버 실행 중 이미 제거한 Workspace를 다시 요청하면
        오류 대신 `already_removed`로 답하고 남은 빈 폴더 정리만 다시 시도한다.
        """
        stored = self._stored(project_id)
        self._require_git()
        for workspace, worktree in await self._workspace_pairs(stored):
            if workspace.id != workspace_id:
                continue
            if workspace.is_main or worktree is None:
                raise ConflictError("main worktree는 제거할 수 없다.", code="main_worktree")
            return await self._remove_worktree(stored, workspace_id, worktree.path, force)
        remembered = self._removed.get(workspace_id)
        if remembered is not None and remembered[0] == project_id:
            leftover = await asyncio.to_thread(_remove_empty_dir, remembered[1])
            return WorktreeRemoval(already_removed=True, leftover_path=leftover)
        raise NotFoundError(f"Workspace를 찾을 수 없다(이미 제거되었을 수 있다): {workspace_id}")

    # --- 내부 ---

    def _stored(self, project_id: str) -> StoredProject:
        for project in self._state.snapshot().projects:
            if project.id == project_id:
                return project
        raise NotFoundError(f"프로젝트를 찾을 수 없다: {project_id}")

    def _project(self, stored: StoredProject) -> Project:
        path = Path(stored.path)
        exists = path.is_dir()
        is_git = self._git is not None and exists and _has_git_marker(path)
        return Project(
            id=stored.id, name=stored.name, path=stored.path, is_git=is_git, exists=exists
        )

    def _publish(self, project_id: str) -> None:
        self._events.publish({"type": "projects_changed", "project_id": project_id})

    def _require_git(self) -> str:
        if self._git is None:
            raise UnavailableError("git을 찾을 수 없다.")
        return self._git

    async def _workspaces(self, stored: StoredProject) -> list[Workspace]:
        return [workspace for workspace, _ in await self._workspace_pairs(stored)]

    async def _workspace_pairs(
        self,
        stored: StoredProject,
        *,
        review: bool = False,
        require_project_directory: bool = False,
    ) -> list[tuple[Workspace, _Worktree | None]]:
        project = self._project(stored)
        if not project.exists:
            return []
        root = Workspace(
            id=workspace_id_for(stored.path), project_id=stored.id, path=stored.path, kind="root"
        )
        if not project.is_git:
            return [(root, None)]
        # Git 저장소인데 목록을 못 얻으면 루트만 돌려주지 않고 오류를 낸다(_git_layout).
        worktrees, prefix = await self._git_layout(stored.path, review=review)
        pairs: list[tuple[Workspace, _Worktree | None]] = []
        for index, worktree in enumerate(worktrees):
            if worktree.bare:
                continue
            path = _workspace_path(worktree.path, prefix)
            if require_project_directory and Path(path) != Path(worktree.path) / prefix:
                continue
            is_main = index == 0
            pairs.append(
                (
                    Workspace(
                        id=workspace_id_for(path),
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

    async def _git_layout(self, cwd: str, *, review: bool = False) -> tuple[list[_Worktree], str]:
        """(worktree 목록, 등록 경로의 저장소 내 하위 경로). Git 저장소에서만 부른다.

        목록을 얻지 못하면 git stderr를 담아 `UnavailableError`를 낸다. 루트만 돌려주면 클라이언트가
        일시적 실패를 "worktree가 제거됨"으로 읽고 그 Workspace의 에이전트 Run을 정리하기 때문이다.
        """
        limit = _REVIEW_GIT_OUTPUT if review else None
        prefix_result = await self._run_git(cwd, "rev-parse", "--show-prefix", review_limit=limit)
        prefix = ""
        if prefix_result.returncode == 0:
            prefix = decode_output(prefix_result.stdout).rstrip("\n")
        elif review:
            raise UnavailableError(_git_message(prefix_result, "rev-parse"))
        result = await self._run_git(
            cwd, "worktree", "list", "--porcelain", "-z", review_limit=limit
        )
        nul = True
        if result.returncode != 0 and b"-z" in result.stderr:
            # git 2.36 미만은 -z가 없다.
            result = await self._run_git(cwd, "worktree", "list", "--porcelain", review_limit=limit)
            nul = False
        if result.returncode != 0:
            message = decode_output(result.stderr).strip() or f"종료 코드 {result.returncode}"
            _LOG.warning("git worktree list 실패 (%s): %s", cwd, message)
            raise UnavailableError(f"git worktree 목록을 읽지 못했다: {message}")
        worktrees = parse_worktree_porcelain(result.stdout.decode("utf-8", "replace"), nul=nul)
        if not worktrees:
            raise UnavailableError("git worktree 목록이 비어 있다.")
        return worktrees, prefix

    async def _run_git(
        self,
        cwd: str,
        *args: str,
        review_limit: int | None = None,
        data: bytes | None = None,
        action: bool = False,
        network: bool = False,
        truncate_output: bool = False,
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
                    seconds=120 if action else _REVIEW_GIT_TIMEOUT,
                    before_ref_commit=before_ref_commit,
                    ref_receipt=ref_receipt,
                    truncate_output=truncate_output or (action and args[0] == "merge"),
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

    async def _git_checked(self, cwd: str, *args: str) -> None:
        result = await self._run_git(cwd, *args)
        if result.returncode != 0:
            raise GitError(_git_message(result, args[0]))

    async def _remove_worktree(
        self, stored: StoredProject, workspace_id: str, path: str, force: bool
    ) -> WorktreeRemoval:
        args = ["worktree", "remove", *(["--force"] if force else []), "--", path]
        result = await self._run_git(stored.path, *args)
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
            worktrees, _ = await self._git_layout(cwd)
        except UnavailableError:
            return None
        key = normalize_path(path)
        return any(normalize_path(w.path) == key for w in worktrees)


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
        with suppress(ProcessLookupError, TimeoutError):
            process.kill()
            await asyncio.wait_for(process.wait(), 2)
        raise
    assert process.stdout is not None and process.stderr is not None
    stdout_reader = (
        _read_git_ref_transaction(process, limit + 1, before_ref_commit, ref_receipt)
        if before_ref_commit is not None
        else _read_git_output(process.stdout, limit + 1)
    )
    capture = asyncio.gather(stdout_reader, _read_git_output(process.stderr, 4096))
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
    finally:
        if ref_receipt is not None and ref_receipt.submitted and not capture.done():
            with suppress(TimeoutError):
                await asyncio.wait_for(asyncio.shield(capture), 2)
        if before_ref_commit is not None and not capture.done():
            capture.cancel()
        try:
            if process.returncode is None:
                await asyncio.to_thread(tree.kill)
        finally:
            # Git may have exited while an SSH helper still owns the pipes.
            tree.close()
            if before_ref_commit is not None:
                # The checkout callback can have its own Git process to stop before rollback.
                await asyncio.gather(capture, return_exceptions=True)
            try:
                await asyncio.wait_for(
                    asyncio.gather(capture, process.wait(), return_exceptions=True), 2
                )
            except TimeoutError:
                # asyncio.Process has no public close method for its read pipes.
                transport = getattr(process, "_transport", None)
                if transport is not None:
                    transport.close()
    if len(stdout) > limit:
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
                    with suppress(OSError):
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


def _workspace_path(worktree_path: str, prefix: str) -> str:
    """하위 디렉터리를 프로젝트로 등록했으면 각 worktree에서도 같은 하위 디렉터리를 쓴다."""
    if prefix:
        candidate = os.path.normpath(os.path.join(worktree_path, prefix))
        if os.path.isdir(candidate):
            return candidate
    return worktree_path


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


def _has_git_marker(path: Path) -> bool:
    return any((directory / ".git").exists() for directory in (path, *path.parents))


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
