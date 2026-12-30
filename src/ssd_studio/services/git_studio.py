"""Git Studio: scoped checkout inspection and explicit Git operations."""

from __future__ import annotations

import asyncio
import filecmp
import logging
import os
import shutil
import stat
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal
from uuid import uuid4

from ssd_studio.errors import ConflictError, InvalidRequestError, StudioError
from ssd_studio.services import git_commands, git_diff, git_parsing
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
from ssd_studio.services.git_worktree import check_same_file
from ssd_studio.services.projects import (
    GitMergeGuard,
    GitRefReceipt,
    ProjectService,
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


class _MergeIndexError(ConflictError):
    pass


@contextmanager
def _locked_index(index: Path) -> Iterator[Path]:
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


def _install_index(alternate: Path, index: Path) -> None:
    if alternate.exists():
        os.replace(alternate, index)


def _index_changed(alternate: Path, index: Path) -> bool:
    return alternate.is_file() and (
        not index.is_file() or not filecmp.cmp(alternate, index, shallow=False)
    )


def _install_reset_index(alternate: Path, index: Path) -> None:
    try:
        _install_index(alternate, index)
    except OSError as exc:
        raise ConflictError("리셋 인덱스를 교체할 수 없습니다.") from exc


def _save_index(alternate: Path) -> Path:
    original = alternate.with_name("original-index")
    if alternate.exists():
        shutil.copyfile(alternate, original)
    return original


def _persist_index_backup(original: Path, index: Path) -> Path:
    saved = index.with_name(f"ssd-reset-index-{uuid4().hex}")
    if original.exists():
        os.replace(original, saved)
    return saved


def _restore_index(original: Path, index: Path) -> None:
    if original.exists():
        try:
            os.replace(original, index)
        except OSError as exc:
            raise ConflictError(
                f"인덱스를 원복할 수 없습니다. 이전 인덱스는 {original}에 있습니다."
            ) from exc
    else:
        try:
            index.unlink(missing_ok=True)
        except OSError as exc:
            raise ConflictError("리셋 중 생성된 인덱스를 제거할 수 없습니다.") from exc


def _reset_outcome(receipt: GitRefReceipt) -> Literal["committed", "aborted", "unknown"]:
    if receipt.committed:
        return "committed"
    # Neither the current ref nor its reflog proves the outcome after lost acknowledgement.
    return "unknown" if receipt.submitted else "aborted"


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


def _back_up_raw_files(root: Path, names: bytes, backup: Path) -> list[str]:
    saved: list[str] = []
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
        saved.append(name)
    return saved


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
        protected = {Path(os.fsdecode(p)) for p in untracked.split(b"\0") if p}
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
        elif reset_modules is None:
            tree = await git(
                root, "ls-tree", "-r", "-z", "--name-only", target, "--", limit=32_000_000
            )
        else:
            tree = await git(root, "ls-tree", "-r", "-z", target, "--", limit=32_000_000)
            entries = [entry.split(b"\t", 1) for entry in tree.split(b"\0") if entry]
            gitlinks = {
                Path(os.fsdecode(path)) for meta, path in entries if meta.startswith(b"160000 ")
            }
            # Git can replace a populated submodule with a file even without recursion.
            protected.update(Path(m.path) for m in reset_modules if Path(m.path) not in gitlinks)
            tree = b"\0".join(path for _, path in entries)
        incoming = {Path(os.fsdecode(p)) for p in tree.split(b"\0") if p}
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

    async def _confirm_head(self, root: Path, state: GitStatus) -> None:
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

    async def _locked_checkout(
        self, project: str, root: Path, request: GitAction
    ) -> dict[str, str]:
        index = await self._git_path(root, "index")
        with _locked_index(index) as alternate:
            state = await self._repos.confirmed_state(root, request.version)
            args = git_commands.command(root, state, request)
            await self._check_sequencer(root)
            if git_commands.OID.fullmatch(request.target):
                await self._require_commit(root, request.target)
            if request.action == "reset":
                if request.value == "hard":
                    await self._protect_checkout(root, request.target, reset_modules=state.modules)
                    await self._hard_reset(project, root, state, request.target, index, alternate)
                else:
                    await self._reset_head(project, root, state, request, index, alternate)
                return {"output": ""}
            if state.operation or any(file.conflict for file in state.files):
                raise ConflictError("진행 중인 Git 작업이나 충돌을 먼저 처리하세요.")
            source = next((ref for ref in state.refs if ref.name == request.target), None)
            pinned = source.object_oid if source else request.target
            await self._protect_checkout(root, pinned, merge=bool(state.head))
            await self._confirm_head(root, state)
            if not state.head:
                if source is None or any(file.staged for file in state.files):
                    raise ConflictError("첫 병합 전에 스테이징한 파일을 정리하세요.")
                await self._require_commit(root, source.oid)
                await self._hard_reset(project, root, state, source.oid, index, alternate)
                return {"output": ""}

            original_hooks = await self._git_path(root, "hooks")
            hooks = alternate.with_name("merge-hooks")
            await asyncio.to_thread(_prepare_merge_hooks, hooks, original_hooks)
            receiver = "refs/heads/" + state.branch if state.branch else "HEAD"
            reflog = f"SSD Studio merge {uuid4().hex}"
            completed = False
            try:
                output = await self.projects.run_git_action(
                    project,
                    root,
                    *args[:-1],
                    pinned,
                    index_file=alternate,
                    reflog_action=reflog,
                    merge_guard=GitMergeGuard(hooks, original_hooks, state.head, receiver),
                )

                completed = True
            finally:
                try:
                    if state.head:
                        conflicts = not completed and await self.projects.run_review_git(
                            root,
                            "ls-files",
                            "--unmerged",
                            "-z",
                            index_file=alternate,
                            limit=1,
                            truncate_output=True,
                        )
                        published_ref = (
                            not completed
                            and not conflicts
                            and await self._merge_result_oid(root, receiver, reflog)
                        )
                        if completed or conflicts or published_ref:
                            await self._publish_merge_index(
                                project, root, state, reflog, index, alternate
                            )
                        elif await asyncio.to_thread(_index_changed, alternate, index):
                            saved = await self._keep_rejected_merge(project, root, index, alternate)
                            raise ConflictError(
                                f"병합이 거부됐습니다. 결과 인덱스는 {saved}에 보존했습니다."
                            )
                except _MergeIndexError as exc:
                    saved_index = index.with_name(f"ssd-merge-index-{uuid4().hex}")
                    os.replace(alternate, saved_index)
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
            return {"output": output}

    async def _keep_rejected_merge(
        self, project: str, root: Path, index: Path, alternate: Path
    ) -> Path:
        saved = index.with_name(f"ssd-merge-index-{uuid4().hex}")
        os.replace(alternate, saved)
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
        name = "refs/heads/" + state.branch if state.branch else "HEAD"
        expected = await self._merge_result_oid(root, name, reflog) or state.head

        async def publish() -> None:
            await self._confirm_head(root, state.model_copy(update={"head": expected}))
            try:
                _install_index(alternate, index)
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
        name = "refs/heads/" + state.branch if state.branch else "HEAD"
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
                    await self._confirm_head(root, state.model_copy(update={"head": merged}))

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

    async def _reset_ref(
        self,
        project: str,
        root: Path,
        state: GitStatus,
        target: str,
        before_commit: Callable[[], Awaitable[None]],
        receipt: GitRefReceipt,
    ) -> None:
        async def verified() -> None:
            await self._confirm_head(root, state)
            await before_commit()

        update = (
            f"update HEAD {target} {state.head}\nupdate ORIG_HEAD {state.head}\n"
            if state.head
            else f"update HEAD {target} {'0' * len(target)}\n"
        )
        transaction = f"start\n{update}prepare\n"
        await self.projects.run_git_action(
            project,
            root,
            "update-ref",
            "-m",
            receipt.message,
            "--stdin",
            data=transaction.encode(),
            reflog_action=receipt.message,
            before_ref_commit=verified,
            ref_receipt=receipt,
        )

    async def _reset_head(
        self,
        project: str,
        root: Path,
        state: GitStatus,
        request: GitAction,
        index: Path,
        alternate: Path,
    ) -> None:
        original = await asyncio.to_thread(_save_index, alternate)
        mixed = request.value == "mixed"
        if mixed:
            await self.projects.run_review_git(
                root, "read-tree", "--reset", request.target, index_file=alternate
            )
        published = False
        receipt = GitRefReceipt(f"SSD Studio reset {uuid4().hex}")

        async def apply_index() -> None:
            nonlocal original, published
            if mixed:
                original = _persist_index_backup(original, index)
                _install_reset_index(alternate, index)
                published = True

        try:
            await self._reset_ref(project, root, state, request.target, apply_index, receipt)
        except BaseException as error:
            if published:
                outcome = _reset_outcome(receipt)
                if outcome == "aborted":
                    _restore_index(original, index)
                elif outcome == "unknown" and await asyncio.to_thread(original.exists):
                    raise ConflictError(
                        f"리셋 참조 결과를 확인할 수 없습니다. 이전 인덱스는 {original}에 있습니다."
                    ) from error
            await asyncio.to_thread(original.unlink, missing_ok=True)
            raise
        await asyncio.to_thread(original.unlink, missing_ok=True)

    async def _reset_snapshot(self, root: Path, head: str, index: Path) -> str:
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

    async def _hard_reset(
        self, project: str, root: Path, state: GitStatus, target: str, index: Path, alternate: Path
    ) -> None:
        git = self.projects.run_review_git
        original = await asyncio.to_thread(_save_index, alternate)
        if not await asyncio.to_thread(original.exists):
            await git(root, "read-tree", "--empty", index_file=alternate)
        snapshot = await self._reset_snapshot(root, state.head, alternate)
        raw_backup = alternate.with_name("raw-preimage")
        affected = await git(
            root,
            "diff",
            *git_diff.PATCH,
            "--diff-filter=a",
            "--name-only",
            "-z",
            snapshot,
            target,
            "--",
            limit=32_000_000,
        )
        saved = await asyncio.to_thread(_back_up_raw_files, root, affected, raw_backup)
        common = Path(
            os.fsdecode(
                (
                    await git(root, "rev-parse", "--path-format=absolute", "--git-common-dir")
                ).removesuffix(b"\n")
            )
        )
        shadow = alternate.parent / "checkout"
        await asyncio.to_thread(_prepare_reset_checkout, shadow, common, index.parent, snapshot)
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
        recovery_id = uuid4().hex
        recovery = f"refs/ssd-studio/reset-recovery/{recovery_id}"
        saved_files = index.parent / f"ssd-reset-recovery-{recovery_id}"
        started = False
        published = False
        receipt = GitRefReceipt(f"SSD Studio reset {uuid4().hex}")
        await self.projects.run_git_action(project, root, "update-ref", recovery, snapshot)

        async def apply_checkout() -> None:
            nonlocal original, started, published
            await self._repos.confirmed_state(root, state.version)
            if saved:
                os.replace(raw_backup, saved_files)
            original = _persist_index_backup(original, index)
            started = True
            await self.projects.run_git_action(
                project, root, *checkout, target, "--", index_file=alternate
            )
            _install_reset_index(alternate, index)
            published = True

        async def discard_backup() -> None:
            await asyncio.to_thread(original.unlink, missing_ok=True)
            if saved:
                await asyncio.to_thread(shutil.rmtree, saved_files, True)
            try:
                await self.projects.run_git_action(
                    project, root, "update-ref", "-d", recovery, snapshot
                )
            except StudioError:
                logging.getLogger(__name__).warning(
                    "Hard reset recovery ref cleanup failed: %s", recovery, exc_info=True
                )

        try:
            await self._reset_ref(project, root, state, target, apply_checkout, receipt)
        except BaseException as exc:
            if not started:
                await discard_backup()
                raise
            outcome = _reset_outcome(receipt)
            if outcome == "committed":
                await discard_backup()
                raise
            detail = f" 현재 작업 파일을 보존했습니다. 리셋 전 스냅샷은 {recovery}에 있습니다."
            if saved:
                detail += f" 원본 파일은 {saved_files}에 있습니다."
            if published and outcome == "aborted":
                try:
                    _restore_index(original, index)
                except (StudioError, OSError) as failure:
                    raise ConflictError(f"{failure}{detail}") from exc
            if await asyncio.to_thread(original.exists):
                detail += f" 원래 인덱스는 {original}에 있습니다."
            raise ConflictError(f"리셋을 완료하지 못했습니다.{detail}") from exc
        await discard_backup()

    async def _require_commit(self, root: Path, target: str) -> None:
        oid = target.encode()
        kind = await self.projects.run_review_git(
            root, "cat-file", "--batch-check", data=oid + b"\n"
        )
        if kind.split()[:2] != [oid, b"commit"]:
            raise InvalidRequestError("작업 대상 커밋을 다시 선택하세요.")
