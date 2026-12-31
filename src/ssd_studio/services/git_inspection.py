"""Repository discovery, submodule boundaries and versioned status."""

from __future__ import annotations

import asyncio
import hashlib
import os
from pathlib import Path

from ssd_studio.errors import ConflictError, InvalidRequestError, UnavailableError
from ssd_studio.services import git_index, git_parsing, git_worktree
from ssd_studio.services.git_models import (
    GitFile,
    GitModule,
    GitRepository,
    GitScope,
    GitStatus,
)
from ssd_studio.services.projects import ProjectService
from ssd_studio.services.reviews import checked_git_path

_OPERATIONS = {
    "rebase-merge": "rebase",
    "rebase-apply": "rebase",
    "MERGE_HEAD": "merge",
    "CHERRY_PICK_HEAD": "cherry-pick",
    "REVERT_HEAD": "revert",
}


class GitInspection:
    def __init__(self, projects: ProjectService):
        self.projects = projects
        self._probes = asyncio.Semaphore(6)

    async def index(self, root: Path) -> bytes:
        return await self.projects.run_review_git(
            root, "ls-files", "--stage", "-z", limit=32_000_000
        )

    async def child(
        self, root: Path, path: str, parent_git: Path | None = None
    ) -> tuple[Path, Path] | None:
        child = checked_git_path(root, path)
        if parent_git is None:
            base = await self.projects.run_review_git(root, "rev-parse", "--absolute-git-dir")
            parent_git = Path(base.decode().rstrip("\n"))
        modules = checked_git_path(parent_git, "modules")
        marker = child / ".git"
        if marker.is_symlink() or marker.is_junction():
            raise ConflictError("서브모듈의 .git 링크를 사용할 수 없습니다.")
        if not marker.exists():
            return None
        expected = marker
        if marker.is_file():
            with marker.open("rb") as stream:
                line = stream.read(8192)
            if not line.startswith(b"gitdir: ") or len(line) >= 8192:
                raise ConflictError("서브모듈 Git 경로가 올바르지 않습니다.")
            # Normalize .. lexically, without resolving links or accessing the filesystem.
            expected = Path(os.path.normpath(child / line[8:].decode().rstrip("\r\n")))  # noqa: ASYNC240
            if not expected.is_relative_to(modules) or expected == modules:
                raise ConflictError("서브모듈 Git 경로가 저장소 밖입니다.")
            checked_git_path(parent_git, expected.relative_to(parent_git).as_posix())
        if not expected.is_dir() or (expected / "commondir").exists():
            raise ConflictError("서브모듈 Git 디렉터리 경계를 확인할 수 없습니다.")
        layout = await self.projects.run_review_git(
            child,
            "rev-parse",
            "--path-format=absolute",
            "--show-toplevel",
            "--absolute-git-dir",
            "--git-common-dir",
        )
        if [Path(line) for line in layout.decode().splitlines()] != [child, expected, expected]:
            raise ConflictError("서브모듈의 작업 폴더 또는 Git 디렉터리가 일치하지 않습니다.")
        return child, expected

    async def scan(self, root: Path, directory: Path, row: GitRepository) -> list[GitRepository]:
        # Each checkout reports its own files. Letting Git walk nested modules
        # here would repeat that work at every depth and count the same edit twice.
        async with self._probes:
            try:
                if row.repo:
                    child = await self.child(root, row.repo[-1], directory)
                    if child is None:
                        return [row]
                    root, directory = child
                row.initialized = True
                raw, index, staged = await asyncio.gather(
                    self.projects.run_review_git(
                        root,
                        "status",
                        "--porcelain=v2",
                        "--branch",
                        "-z",
                        "--no-renames",
                        "--untracked-files=all",
                        "--ignore-submodules=all",
                        limit=8_000_000,
                    ),
                    self.index(root),
                    self.projects.run_review_git(
                        root,
                        "diff",
                        "--cached",
                        "--raw",
                        "-z",
                        "--no-renames",
                        "--no-ext-diff",
                        "--no-textconv",
                        "--ignore-submodules=none",
                        "--diff-filter=ADMT",
                        "--",
                        limit=8_000_000,
                    ),
                )
                git_parsing.summarize(row, raw, staged)
                links = git_parsing.parse_index(index).links
            except (ConflictError, UnavailableError, OSError, ValueError, RuntimeError) as exc:
                row.error = str(exc)
                return [row]
        if links and len(row.repo) >= 24:
            row.error = "24단계 아래의 서브모듈은 표시할 수 없습니다."
            return [row]
        # Release the probe slot before waiting for child tasks.
        children = await asyncio.gather(
            *(
                self.scan(root, directory, GitRepository(repo=[*row.repo, path], index=oid))
                for path, oid in links.items()
            )
        )
        return [row, *(item for group in children for item in group)]

    async def root(self, project: str, workspace: str, scope: GitScope) -> Path:
        _, root, _ = await self.projects.review_workspace(project, workspace)
        for path in scope.repo:
            if path not in git_parsing.parse_index(await self.index(root)).links:
                raise InvalidRequestError("등록된 서브모듈이 아닙니다.")
            child = await self.child(root, path)
            if child is None:
                raise ConflictError("서브모듈 초기화가 필요합니다.")
            root, _ = child
        return root

    async def verify_links(
        self, root: Path, index: git_parsing.GitIndex, depth: int = 0
    ) -> dict[str, Path]:
        # Validate even unmerged entries before Git may recurse via status,
        # diff, sync or update. Never hold a probe slot during recursion.
        paths = index.module_paths()
        if not paths:
            return {}
        if depth >= 24:
            raise ConflictError("서브모듈 깊이 제한을 초과했습니다.")
        base = await self.projects.run_review_git(root, "rev-parse", "--absolute-git-dir")
        directory = Path(base.decode().rstrip("\n"))
        children: dict[str, Path] = {}

        async def check(path: str) -> None:
            async with self._probes:
                child = await self.child(root, path, directory)
                if child is None:
                    return
                children[path] = child[0]
                nested_index = await self.index(child[0])
            await self.verify_links(child[0], git_parsing.parse_index(nested_index), depth + 1)

        try:
            await asyncio.gather(*(check(path) for path in paths))
        except (OSError, ValueError, RuntimeError) as exc:
            raise ConflictError("서브모듈 경로를 확인할 수 없습니다.") from exc
        return children

    async def _module(self, child: Path | None, path: str, oid: str, dirty: bool) -> GitModule:
        result = GitModule(path=path, index=oid, dirty=dirty)
        async with self._probes:
            try:
                if child:
                    data = await self.projects.run_review_git(
                        child, "log", "-1", "--format=%H%x00%D", "HEAD", "--"
                    )
                    result.head, _, refs = data.decode(errors="replace").strip().partition("\0")
                    result.branch = next(
                        (r[8:] for r in refs.split(", ") if r.startswith("HEAD -> ")), ""
                    )
            except (UnavailableError, ConflictError, OSError, ValueError) as exc:
                result.error = str(exc)
        return result

    async def snapshot(self, root: Path) -> GitStatus:
        git = self.projects.run_review_git
        flagged = await git(root, "ls-files", "--stage", "-v", "-z", limit=32_000_000)
        index = git_parsing.parse_index(flagged, flagged=True)
        children = await self.verify_links(root, index)

        raw, refs, remotes, stashes, git_dir = await self._status_data(root)
        try:
            info, files = git_parsing.parse_status(raw.decode())
            hidden = [GitFile(path=path.decode(), working="M") for path in index.hidden]
        except UnicodeError as exc:
            raise ConflictError("UTF-8로 읽을 수 없는 파일 이름이 있습니다.") from exc
        tracking = git_parsing.branch_info(info)
        directory = Path(git_dir.decode().rstrip("\n"))
        operation = next(
            (op for marker, op in _OPERATIONS.items() if (directory / marker).exists()), ""
        )
        if git_index.merge_requires_recovery(directory):
            operation = "merge-recovery"
        if not operation and await asyncio.to_thread((directory / "sequencer").exists):
            operation = "sequencer"
        version = hashlib.sha256()
        for item in (raw, flagged, refs, remotes, stashes, operation.encode()):
            version.update(item)
        ref_list, upstream_remote, upstream_branch = git_parsing.parse_refs(refs, tracking.branch)
        dirty = {f.path for f in files if f.sub and f.sub[2:] != ".."}
        modules = await asyncio.gather(
            *(
                self._module(children.get(path), path, oid, path in dirty)
                for path, oid in index.links.items()
            )
        )
        for module in modules:
            version.update(module.head.encode())
        urls = git_parsing.remote_urls(remotes)
        version.update(await git_worktree.version(root, files + hidden))
        return GitStatus(
            root=str(root),
            version=version.hexdigest(),
            head=tracking.head,
            branch=tracking.branch,
            upstream=tracking.upstream,
            upstream_remote=upstream_remote,
            upstream_branch=upstream_branch,
            ahead=tracking.ahead,
            behind=tracking.behind,
            operation=operation,
            files=files,
            modules=modules,
            refs=ref_list,
            remotes=list(urls),
            remote_urls=urls,
            stashes=git_parsing.parse_stashes(stashes),
        )

    async def _status_data(self, root: Path) -> tuple[bytes, bytes, bytes, bytes, bytes]:
        git = self.projects.run_review_git
        return await asyncio.gather(
            git(
                root,
                "status",
                "--porcelain=v2",
                "--branch",
                "-z",
                "--no-renames",
                "--untracked-files=all",
                "--ignore-submodules=none",
                limit=8_000_000,
            ),
            git(
                root,
                "for-each-ref",
                "--format=%(refname)%00%(objectname)%00%(*objectname)%00%(symref)"
                "%00%(upstream:remotename)%00%(upstream:remoteref)",
                "refs/heads",
                "refs/remotes",
                "refs/tags",
            ),
            git(root, "remote", "-v"),
            git(root, "stash", "list", "--format=%H%x00%gs"),
            git(root, "rev-parse", "--absolute-git-dir"),
        )

    async def confirmed_state(self, root: Path, version: str) -> GitStatus:
        state = await self.snapshot(root)
        if state.operation == "merge-recovery":
            raise ConflictError("병합 인덱스를 확인하고 터미널에서 Git으로 복구를 완료하세요.")
        if state.version != version:
            raise ConflictError(
                "저장소 상태가 변경됐습니다. 최신 내용을 확인한 뒤 다시 시도하세요."
            )
        return state

    async def confirm_untracked(self, root: Path, state: GitStatus) -> None:
        # Detect new arrivals while submodules and file contents were inspected.
        latest = await self.projects.run_review_git(
            root,
            "status",
            "--porcelain=v2",
            "--no-renames",
            "-z",
            "--untracked-files=all",
            "--ignore-submodules=all",
            limit=8_000_000,
        )
        try:
            _, current = git_parsing.parse_status(latest.decode())
        except UnicodeError as exc:
            raise ConflictError("UTF-8로 읽을 수 없는 파일 이름이 있습니다.") from exc
        paths = {f.path for f in current if f.working == "?"}
        if paths != {f.path for f in state.files if f.working == "?"}:
            raise ConflictError("미추적 파일 목록이 변경됐습니다. 다시 확인하세요.")
        if any(path.endswith("/") for path in paths):
            raise ConflictError("미등록 중첩 저장소를 먼저 별도로 처리하세요.")

    async def confirm_head(self, root: Path, state: GitStatus) -> None:
        git = self.projects.run_review_git
        expected = "refs/heads/" + state.branch if state.branch else "HEAD"
        if state.head:
            raw = await git(root, "rev-parse", "--symbolic-full-name", "HEAD")
            head = await git(root, "rev-parse", "--verify", "HEAD")
        else:
            raw = await git(root, "symbolic-ref", "HEAD")
            refs = await git(root, "for-each-ref", "--format=%(refname)", "--", expected)
            head = b"created" if expected.encode() in refs.splitlines() else b""
        if raw.decode().strip() != expected or head.decode().strip() != state.head:
            raise ConflictError("현재 브랜치 또는 HEAD가 변경됐습니다. 최신 내용을 확인하세요.")
