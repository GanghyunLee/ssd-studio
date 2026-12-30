"""Git Studio: scoped checkout inspection and explicit Git operations."""

from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path
from uuid import uuid4

from ssd_studio.errors import ConflictError, InvalidRequestError, StudioError
from ssd_studio.services import git_commands, git_diff, git_index, git_parsing
from ssd_studio.services.git_inspection import GitInspection
from ssd_studio.services.git_models import (
    GitAction,
    GitDiff,
    GitDiffQuery,
    GitModule,
    GitQuery,
    GitRepository,
    GitStatus,
)
from ssd_studio.services.git_models import GitCommit as GitCommit
from ssd_studio.services.git_models import GitFile as GitFile
from ssd_studio.services.git_models import GitRef as GitRef
from ssd_studio.services.git_models import GitScope as GitScope
from ssd_studio.services.git_reset import GitReset
from ssd_studio.services.projects import (
    GitMergeGuard,
    ProjectService,
    defer_git_cancellation,
    workspace_id_for,
)
from ssd_studio.services.reviews import checked_git_path

_MERGE_REF_HOOK = b"""#!/bin/sh
records=$(mktemp "$SSD_STUDIO_MERGE_HOOKS/refs.XXXXXXXX") || exit 1
trap 'rm -f -- "$records"' EXIT
cat > "$records" || exit 1
reject() {
    echo 'Git Studio: the confirmed merge receiver has changed.' >&2
    exit 1
}
if test "$1" = prepared; then
    receiver=$(git symbolic-ref -q HEAD) || receiver=HEAD
    test "$receiver" = "$SSD_STUDIO_MERGE_BRANCH" || reject
    while IFS=' ' read -r old new ref; do
        case "$ref" in
            ORIG_HEAD) test "$new" = "$SSD_STUDIO_MERGE_HEAD" || reject ;;
            HEAD|"$SSD_STUDIO_MERGE_BRANCH")
                test "$old" = "$SSD_STUDIO_MERGE_HEAD" || reject ;;
        esac
    done < "$records"
fi
original="$SSD_STUDIO_ORIGINAL_HOOKS/reference-transaction"
if ! test -x "$original" && test -n "$SSD_STUDIO_HOOK_SUFFIX"; then
    original="$original$SSD_STUDIO_HOOK_SUFFIX"
fi
if test -f "$original" && test -x "$original"; then
    unset GIT_CONFIG_COUNT GIT_CONFIG_KEY_0 GIT_CONFIG_VALUE_0
    "$original" "$@" < "$records"
fi
"""


def _receiver(state: GitStatus) -> str:
    return "refs/heads/" + state.branch if state.branch else "HEAD"


class _MergeIndexError(ConflictError):
    pass


def _prepare_merge_hooks(hooks: Path, original: Path) -> None:
    hooks.mkdir()
    if original.is_dir():
        for entry in original.iterdir():
            name = (
                entry.name[:-4]
                if os.name == "nt" and entry.suffix.lower() == ".exe"
                else entry.name
            )
            if name == "reference-transaction" or not os.access(entry, os.X_OK):
                continue
            if entry.is_file():
                wrapper = hooks / name
                wrapper.write_bytes(
                    b'#!/bin/sh\noriginal="$SSD_STUDIO_ORIGINAL_HOOKS/${0##*/}"\n'
                    b'if ! test -x "$original" && test -n "$SSD_STUDIO_HOOK_SUFFIX"; then\n'
                    b'    original="$original$SSD_STUDIO_HOOK_SUFFIX"\nfi\n'
                    b"unset GIT_CONFIG_COUNT GIT_CONFIG_KEY_0 GIT_CONFIG_VALUE_0\n"
                    b'exec "$original" "$@"\n'
                )
                wrapper.chmod(0o755)
    guard = hooks / "reference-transaction"
    guard.write_bytes(_MERGE_REF_HOOK)
    guard.chmod(0o755)


def _check_new_root(root: Path, clone: bool) -> None:
    marker = root / ".git"
    try:
        if any(p.is_symlink() or p.is_junction() for p in (marker, root, *root.parents)):
            raise ConflictError("링크 또는 정션을 경유하는 폴더입니다.")
        if root.resolve(strict=True) != root or marker.exists():
            raise ConflictError("저장소 초기화 경로가 변경됐습니다.")
        if clone and any(root.iterdir()):
            raise ConflictError("빈 폴더로만 복제할 수 있습니다.")
    except (OSError, RuntimeError) as exc:
        raise ConflictError("저장소 초기화 경로를 확인할 수 없습니다.") from exc


class GitStudioService:
    def __init__(self, projects: ProjectService):
        self.projects = projects
        self._write = asyncio.Lock()
        self._repos = GitInspection(projects)

    async def repositories(self, project: str, workspace: str) -> list[GitRepository]:
        _, root, _ = await self.projects.review_workspace(project, workspace)
        base = await self.projects.run_review_git(root, "rev-parse", "--absolute-git-dir")
        return await self._repos.scan(root, Path(base.decode().rstrip("\n")), GitRepository())

    async def status(self, project: str, workspace: str, query: GitQuery) -> GitStatus:
        root = await self._repos.root(project, workspace, query)
        status = await self._repos.snapshot(root)
        if status.head or status.refs:
            raw = await self.projects.run_review_git(
                root,
                "log",
                "--topo-order",
                "--no-show-signature",
                "--format=%H%x00%P%x00%an%x00%aI%x00%s",
                "-z",
                f"-{query.limit + 1}",
                "--branches",
                "--tags",
                "--remotes",
                *(["HEAD"] if status.head else []),
                "--",
                limit=5_000_000,
            )
            status.commits, status.more = git_parsing.parse_history(raw, query.limit)
        return status

    async def diff(self, project: str, workspace: str, query: GitDiffQuery) -> GitDiff:
        root = await self._repos.root(project, workspace, query)
        path = query.path
        if "\0" in path:
            raise InvalidRequestError("경로가 올바르지 않습니다.")
        if query.kind == "merge":
            return await git_diff.merge_preview(self.projects, root, query)
        if query.kind in ("commit", "stash"):
            return await git_diff.revision(self.projects, root, query)
        await self._repos.verify_links(root, git_parsing.parse_index(await self._repos.index(root)))
        return await git_diff.file_diff(self.projects, root, query)

    async def _pull(self, project: str, root: Path, state: GitStatus, args: list[str]) -> str:
        run = self.projects.run_git_action
        git = self.projects.run_review_git
        ref = f"refs/ssd-studio/pull/{uuid4().hex}"
        try:
            await run(project, root, *args[:-1], f"{args[-1]}:{ref}", network=True)
            fetched = (await git(root, "rev-parse", "--verify", ref)).decode().strip()
            current = await self._repos.snapshot(root)
            branch = (await git(root, "symbolic-ref", "HEAD")).decode().strip()
            if (
                not git_commands.OID.fullmatch(fetched)
                or branch != "refs/heads/" + state.branch
                or current.head != state.head
                or current.operation
            ):
                raise ConflictError("가져오는 동안 브랜치 또는 작업 상태가 변경됐습니다.")
            if not current.head and current.files:
                raise ConflictError("첫 Pull 전에 작업 폴더의 변경을 정리하세요.")
            await self._protect_checkout(root, fetched, merge=bool(current.head))
            return await run(
                project,
                root,
                "merge",
                "--ff-only",
                "--no-autostash",
                "--no-overwrite-ignore",
                "--",
                fetched,
            )
        finally:
            try:
                await run(project, root, "update-ref", "--no-deref", "-d", ref)
            except (StudioError, OSError):
                logging.getLogger(__name__).warning(
                    "Pull 임시 ref 정리 실패: %s", ref, exc_info=True
                )

    async def _protect_checkout(
        self,
        root: Path,
        target: str,
        *,
        merge: bool = False,
        reset_modules: list[GitModule] | None = None,
    ) -> None:
        git = self.projects.run_review_git
        untracked = await git(
            root,
            "ls-files",
            "-z",
            "--others",
            *(["--ignored", "--exclude-standard"] if reset_modules is None else []),
            limit=32_000_000,
        )
        if not untracked and not reset_modules:
            return
        protected = git_parsing.path_set(untracked)
        bases = []
        if merge:
            bases = (await git(root, "merge-base", "--all", "HEAD", target)).splitlines()
        # Criss-cross merges can have multiple best bases. Check the incoming
        # tree conservatively when there is no single base to diff against.
        if len(bases) == 1:
            tree = await git(
                root,
                "diff",
                "--name-only",
                "-z",
                "--no-renames",
                "--diff-filter=AMT",
                "--no-ext-diff",
                "--no-textconv",
                "--ignore-submodules=none",
                bases[0].decode(),
                target,
                "--",
                limit=32_000_000,
            )
            incoming = git_parsing.path_set(tree)
        elif reset_modules is None:
            tree = await git(
                root, "ls-tree", "-r", "-z", "--name-only", target, "--", limit=32_000_000
            )
            incoming = git_parsing.path_set(tree)
        else:
            tree = await git(root, "ls-tree", "-r", "-z", target, "--", limit=32_000_000)
            incoming, gitlinks = git_parsing.checkout_tree(tree)
            # Git can replace a populated submodule with a file even without recursion.
            protected.update({Path(m.path) for m in reset_modules} - gitlinks)
        folders = {parent for path in incoming for parent in path.parents}
        for path in protected:
            if path in incoming or path in folders or any(p in incoming for p in path.parents):
                label = (
                    "미추적 파일 또는 서브모듈" if reset_modules is not None else "무시된 로컬 파일"
                )
                raise ConflictError(f"{label}과 충돌합니다: {path}")

    async def _update_modules(
        self, project: str, root: Path, op: str, target: str, depth: int
    ) -> str:
        # A checkout can introduce a new .gitmodules. Let Git handle one
        # level at a time and re-discover the next level after the checkout.
        paths = git_parsing.parse_index(await self._repos.index(root)).links
        if not paths:
            return ""
        if depth >= 24:
            raise ConflictError("서브모듈 깊이 제한을 초과했습니다.")
        checked_git_path(root, ".gitmodules")
        git = self.projects.run_review_git
        base = Path((await git(root, "rev-parse", "--absolute-git-dir")).decode().rstrip("\n"))
        config = await git(root, "config", "--no-includes", "--file", ".gitmodules", "-z", "--list")
        names: dict[str, str] = {}
        for entry in config.decode().split("\0"):
            key, _, value = entry.partition("\n")
            if key.startswith("submodule.") and key.endswith(".path"):
                names[value] = key[10:-5]
        outputs: list[str] = []
        for path in paths:
            if target and path != target:
                continue
            if not names.get(path):
                raise ConflictError("서브모듈 설정을 확인하세요.")
            if checked_git_path(base, "modules/" + names[path] + "/commondir").exists():
                raise ConflictError("서브모듈의 공용 Git 디렉터리를 재사용할 수 없습니다.")
            await self._repos.child(root, path, base)
            args = (
                ["sync"]
                if op == "sync"
                else [
                    "update",
                    "--init",
                    "--checkout",
                    *(["--remote"] if op == "update-remote" else []),
                ]
            )
            outputs.append(
                await self.projects.run_git_action(
                    project, root, "submodule", *args, "--", path, network=op != "sync"
                )
            )
            child = await self._repos.child(root, path, base)
            if child is not None:
                outputs.append(await self._update_modules(project, child[0], op, "", depth + 1))
        return "\n".join(filter(None, outputs))[:100000]

    async def action(self, project: str, workspace: str, request: GitAction) -> dict[str, str]:
        async with self._write:
            if "\0" in request.target + request.value:
                raise InvalidRequestError("잘못된 인자입니다.")
            if request.action in ("init", "clone"):
                root, args = await self._new_repository(project, workspace, request)
                output = await self.projects.run_git_action(
                    project, root, *args, network=request.action == "clone"
                )
                return {"output": output}
            root = await self._repos.root(project, workspace, request)
            if request.action in ("merge", "reset"):
                return await self._locked_checkout(project, root, request)
            state = await self._repos.confirmed_state(root, request.version)
            if request.action in ("update", "update-remote", "sync"):
                git_commands.check_modules(state, request)
                output = await self._update_modules(
                    project, root, request.action, request.target, len(request.repo)
                )
                return {"output": output}
            if request.action in ("stage-all", "stash"):
                await self._repos.confirm_untracked(root, state)
            if request.action in ("stage-modules", "stage-all"):
                args, data = git_commands.stage_changes(state, request)
            elif request.action in ("stage-hunk", "unstage-hunk"):
                args, data = await git_diff.hunk_command(self.projects, root, state, request)
            else:
                args = git_commands.command(root, state, request)
                if request.action == "pull":
                    return {"output": await self._pull(project, root, state, args)}
                await self._preflight(root, request, args)
                data = request.value.encode() if request.action in ("commit", "amend") else None
            network = request.action in (
                "fetch",
                "push",
                "add-module",
            )
            output = await self.projects.run_git_action(
                project, root, *args, data=data, network=network
            )
            return {"output": output}

    async def _new_repository(
        self, project: str, workspace: str, request: GitAction
    ) -> tuple[Path, list[str]]:
        registered = self.projects.get(project)
        root = Path(registered.path)
        if (
            registered.is_git
            or request.repo
            or workspace_id_for(root) != workspace
            or not registered.exists
        ):
            raise ConflictError("Git 저장소가 아닌 프로젝트를 선택하세요.")
        await asyncio.to_thread(_check_new_root, root, request.action == "clone")
        args = (
            ["init"]
            if request.action == "init"
            else ["clone", "--", git_commands.checked_url(request.target), "."]
        )
        return root, args

    async def _preflight(self, root: Path, request: GitAction, args: list[str]) -> None:
        if args[0] in ("rebase", "cherry-pick", "switch") and (
            request.action not in ("abort", "continue")
            and (request.action != "branch" or request.value)
        ):
            target = "refs/heads/" + request.target if request.action == "switch" else args[-1]
            await self._protect_checkout(root, target)
        if request.action == "add-module":
            base = await self.projects.run_review_git(root, "rev-parse", "--absolute-git-dir")
            directory = Path(base.decode().rstrip("\n"))
            checked_git_path(root, ".gitmodules")
            if checked_git_path(directory, "modules/" + request.target).exists():
                raise ConflictError("기존 서브모듈 Git 디렉터리를 재사용할 수 없습니다.")

    async def _git_path(self, root: Path, name: str) -> Path:
        path = await self.projects.run_review_git(
            root, "rev-parse", "--path-format=absolute", "--git-path", name
        )
        return Path(os.fsdecode(path.removesuffix(b"\n")))

    async def _check_sequencer(self, root: Path) -> None:
        sequencer = await self._git_path(root, "sequencer")
        if await asyncio.to_thread(sequencer.exists):
            raise ConflictError("진행 중인 체리픽 또는 되돌리기 작업을 먼저 처리하세요.")

    async def _locked_checkout(
        self, project: str, root: Path, request: GitAction
    ) -> dict[str, str]:
        index = await self._git_path(root, "index")
        with git_index.locked_index(index) as alternate:
            state = await self._repos.confirmed_state(root, request.version)
            args = git_commands.command(root, state, request)
            await self._check_sequencer(root)
            if git_commands.OID.fullmatch(request.target):
                await self._require_commit(root, request.target)
            if request.action == "reset":
                if request.value == "hard":
                    await self._protect_checkout(root, request.target, reset_modules=state.modules)
                reset = GitReset(self._repos, project, root, state, index, alternate)
                await reset.run(request.target, request.value)
                return {"output": ""}
            if state.operation or any(file.conflict for file in state.files):
                raise ConflictError("진행 중인 Git 작업이나 충돌을 먼저 처리하세요.")
            source = next((ref for ref in state.refs if ref.name == request.target), None)
            pinned = source.object_oid if source else request.target
            await self._protect_checkout(root, pinned, merge=bool(state.head))
            await self._repos.confirm_head(root, state)
            if not state.head:
                if source is None or any(file.staged for file in state.files):
                    raise ConflictError("첫 병합 전에 스테이징한 파일을 정리하세요.")
                await self._require_commit(root, source.oid)
                reset = GitReset(self._repos, project, root, state, index, alternate)
                await reset.run(source.oid, "hard")
                return {"output": ""}
            args[-1] = pinned
            output = await self._merge(project, root, state, args, index, alternate)
            return {"output": output}

    async def _merge(
        self,
        project: str,
        root: Path,
        state: GitStatus,
        args: list[str],
        index: Path,
        alternate: Path,
    ) -> str:
        original_hooks = await self._git_path(root, "hooks")
        hooks = alternate.with_name("merge-hooks")
        await defer_git_cancellation(asyncio.to_thread(_prepare_merge_hooks, hooks, original_hooks))
        receiver = _receiver(state)
        reflog = f"SSD Studio merge {uuid4().hex}"
        completed = False
        try:
            output = await self.projects.run_git_action(
                project,
                root,
                *args,
                index_file=alternate,
                reflog_action=reflog,
                merge_guard=GitMergeGuard(hooks, original_hooks, state.head, receiver),
            )

            completed = True
        finally:
            # Git may already have advanced HEAD. Keep index.lock and the alternate
            # alive until publication or recovery finishes, even on repeated cancellation.
            await defer_git_cancellation(
                self._finish_merge(project, root, state, reflog, index, alternate, completed)
            )
        return output

    async def _finish_merge(
        self,
        project: str,
        root: Path,
        state: GitStatus,
        reflog: str,
        index: Path,
        alternate: Path,
        completed: bool,
    ) -> None:
        try:
            if completed or await self._merge_wrote_result(root, state, alternate, reflog):
                await self._publish_merge_index(project, root, state, reflog, index, alternate)
            elif await asyncio.to_thread(git_index.index_changed, alternate, index):
                saved = await self._keep_rejected_merge(project, root, index, alternate)
                raise ConflictError(f"병합이 거부됐습니다. 결과 인덱스는 {saved}에 보존했습니다.")
        except _MergeIndexError as exc:
            saved_index = git_index.save_merge_result(alternate, index)
            try:
                await self._recover_merge(project, root, state, saved_index, reflog)
            except StudioError as recovery_error:
                raise ConflictError(
                    f"{recovery_error} 병합 결과 인덱스는 {saved_index}에 보존했습니다."
                ) from exc
            raise ConflictError(
                "병합 인덱스를 교체할 수 없어 이전 HEAD와 인덱스를 복원했습니다. "
                f"작업 파일과 병합 결과 인덱스({saved_index})는 보존했습니다."
            ) from exc
        except StudioError as exc:
            if await asyncio.to_thread(alternate.exists):
                saved = await self._keep_rejected_merge(project, root, index, alternate)
                raise ConflictError(
                    f"병합 인덱스를 반영할 수 없습니다. 병합 결과는 {saved}에 보존했습니다."
                ) from exc
            raise

    async def _merge_wrote_result(
        self, root: Path, state: GitStatus, alternate: Path, reflog: str
    ) -> bool:
        conflicts = await self.projects.run_review_git(
            root,
            "ls-files",
            "--unmerged",
            "-z",
            index_file=alternate,
            limit=1,
            truncate_output=True,
        )
        return bool(conflicts or await self._merge_result_oid(root, _receiver(state), reflog))

    async def _keep_rejected_merge(
        self, project: str, root: Path, index: Path, alternate: Path
    ) -> Path:
        saved = git_index.save_merge_result(alternate, index)
        await self.projects.run_git_action(project, root, "merge", "--quit", index_file=saved)
        return saved

    async def _merge_result_oid(self, root: Path, name: str, reflog: str) -> str:
        log = await self.projects.run_review_git(
            root, "reflog", "show", "-32", "--format=%H%x09%gs", "-z", name, "--"
        )
        marker = b"\t" + reflog.encode() + b":"
        return next(
            (row.split(b"\t", 1)[0].decode() for row in log.split(b"\0") if marker in row), ""
        )

    async def _publish_merge_index(
        self, project: str, root: Path, state: GitStatus, reflog: str, index: Path, alternate: Path
    ) -> None:
        name = _receiver(state)
        expected = await self._merge_result_oid(root, name, reflog) or state.head

        async def publish() -> None:
            await self._repos.confirm_head(root, state.model_copy(update={"head": expected}))
            try:
                git_index.install_index(alternate, index)
            except OSError as exc:
                raise _MergeIndexError("병합 인덱스를 교체할 수 없습니다.") from exc

        await self.projects.run_git_action(
            project,
            root,
            "update-ref",
            "--stdin",
            # Verify symbolic HEAD itself: Git locks both HEAD and its current referent.
            data=f"start\nverify HEAD {expected}\nprepare\n".encode(),
            before_ref_commit=publish,
        )

    async def _recover_merge(
        self, project: str, root: Path, state: GitStatus, alternate: Path, reflog: str
    ) -> None:
        git = self.projects.run_review_git
        name = _receiver(state)
        current = (await git(root, "rev-parse", "--verify", name)).decode().strip()
        if current != state.head:
            merged = await self._merge_result_oid(root, name, reflog)
            if not merged or current != merged:
                raise ConflictError(
                    "병합 인덱스를 반영하지 못했습니다. 이후 브랜치 변경을 보존했습니다."
                )
            if state.branch:
                await self.projects.run_git_action(
                    project,
                    root,
                    "update-ref",
                    "-m",
                    "restore HEAD after merge index failure",
                    name,
                    state.head,
                    merged,
                )
            else:

                async def verify_detached() -> None:
                    await self._repos.confirm_head(root, state.model_copy(update={"head": merged}))

                transaction = f"start\noption no-deref\nupdate HEAD {state.head} {merged}\n"
                await self.projects.run_git_action(
                    project,
                    root,
                    "update-ref",
                    "-m",
                    "restore detached HEAD after merge index failure",
                    "--stdin",
                    before_ref_commit=verify_detached,
                    data=(transaction + "prepare\n").encode(),
                )
        await self.projects.run_git_action(project, root, "merge", "--quit", index_file=alternate)

    async def _require_commit(self, root: Path, target: str) -> None:
        oid = target.encode()
        kind = await self.projects.run_review_git(
            root, "cat-file", "--batch-check", data=oid + b"\n"
        )
        if kind.split()[:2] != [oid, b"commit"]:
            raise InvalidRequestError("작업 대상 커밋을 다시 선택하세요.")
