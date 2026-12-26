"""Git Studio: scoped checkout inspection and explicit Git operations."""

from __future__ import annotations

import asyncio
import filecmp
import hashlib
import io
import logging
import os
import re
import shutil
import stat
import sys
import time
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator

from ssd_studio.errors import ConflictError, InvalidRequestError, StudioError, UnavailableError
from ssd_studio.services.projects import (
    GitMergeGuard,
    GitRefReceipt,
    ProjectService,
    mask_git_urls,
    workspace_id_for,
)
from ssd_studio.services.reviews import checked_git_path, untracked_patch

_PATCH = ("--no-ext-diff", "--no-textconv", "--no-color", "--no-renames", "--submodule=short")
_OID = re.compile(r"(?:[a-f0-9]{40}|[a-f0-9]{64})")
_OPERATIONS = {
    "rebase-merge": "rebase",
    "rebase-apply": "rebase",
    "MERGE_HEAD": "merge",
    "CHERRY_PICK_HEAD": "cherry-pick",
    "REVERT_HEAD": "revert",
}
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


class GitScope(BaseModel):
    model_config = ConfigDict(extra="forbid")
    repo: list[str] = Field(default_factory=list, max_length=24)

    @field_validator("repo")
    @classmethod
    def valid_repo(cls, repo: list[str]) -> list[str]:
        if any(not part or len(part) > 4096 or "\0" in part for part in repo):
            raise ValueError("잘못된 서브모듈 경로")
        return repo


class GitQuery(GitScope):
    limit: int = Field(default=150, ge=1, le=2000)


class GitDiffQuery(GitScope):
    kind: Literal["staged", "working", "commit", "stash", "merge"]
    path: str = Field(default="", max_length=4096)
    oid: str = Field(default="", max_length=64)
    base: str = Field(default="", max_length=64)


class GitAction(GitScope):
    version: str = Field(max_length=64)
    action: Literal[
        "init",
        "clone",
        "stage",
        "unstage",
        "stage-hunk",
        "unstage-hunk",
        "stage-all",
        "stage-modules",
        "unstage-all",
        "discard",
        "ours",
        "theirs",
        "commit",
        "amend",
        "switch",
        "branch",
        "track",
        "delete-branch",
        "merge",
        "rebase",
        "abort",
        "continue",
        "cherry-pick",
        "revert",
        "reset",
        "tag",
        "delete-tag",
        "stash",
        "apply",
        "pop",
        "drop",
        "fetch",
        "pull",
        "push",
        "add-remote",
        "set-remote",
        "remove-remote",
        "add-module",
        "sync",
        "update",
        "update-remote",
    ]
    target: str = Field(default="", max_length=4096)
    value: str = Field(default="", max_length=16384)


class GitFile(BaseModel):
    path: str
    staged: str = ""
    working: str = ""
    conflict: bool = False
    deleted_side: str = ""
    sub: str = ""


class GitModule(BaseModel):
    path: str
    index: str
    head: str = ""
    branch: str = ""
    dirty: bool = False
    error: str = ""


class GitRepository(GitScope):
    index: str = ""
    initialized: bool = False
    error: str = ""
    head: str = ""
    branch: str = ""
    upstream: str = ""
    ahead: int = 0
    behind: int = 0
    staged: int = 0
    working: int = 0
    untracked: int = 0
    conflicts: int = 0
    changed: int = 0


class GitCommit(BaseModel):
    oid: str
    parents: list[str]
    author: str
    date: str
    subject: str


class GitRef(BaseModel):
    name: str
    oid: str
    object_oid: str = Field(default="", exclude=True)


class GitStatus(BaseModel):
    root: str
    version: str
    head: str
    branch: str
    upstream: str
    upstream_remote: str
    upstream_branch: str
    ahead: int
    behind: int
    operation: str
    files: list[GitFile]
    modules: list[GitModule]
    refs: list[GitRef]
    remotes: list[str]
    remote_urls: dict[str, list[str]]
    stashes: list[GitRef]
    commits: list[GitCommit] = []
    more: bool = False


class GitDiff(BaseModel):
    files: list[str] = []
    hunks: list[str] = []
    patch: str
    message: str = ""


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
            _check_same_file(info, os.fstat(source.fileno()))
            shutil.copyfileobj(source, out)
            _check_same_file(info, os.fstat(source.fileno()))
        os.chmod(destination, stat.S_IMODE(info.st_mode))
        os.utime(destination, ns=(info.st_atime_ns, info.st_mtime_ns))
        saved.append(name)
    return saved


def _hunks(patch: bytes) -> dict[str, bytes]:
    # Only plain text modifications. Creation, deletion, symlink and mode
    # changes need whole-file staging. Hash the full diff to detect stale clicks.
    chunks = re.split(rb"(?m)(?=^@@ -)", patch)
    header = chunks[0]
    if not re.search(rb"(?m)^index [0-9a-f]+\.\.[0-9a-f]+ 100(?:644|755)$", header):
        return {}
    digest = hashlib.sha256(patch).hexdigest()
    return {f"{digest}-{i}": header + chunk for i, chunk in enumerate(chunks[1:])}


def _parse_status(raw: str) -> tuple[dict[str, str], list[GitFile]]:
    headers: dict[str, str] = {}
    changes: dict[str, GitFile] = {}
    for row in raw.split("\0"):
        if not row:
            continue
        if row.startswith("# "):
            key, _, headers_value = row[2:].partition(" ")
            headers[key] = headers_value
        elif row.startswith("? "):
            path = row[2:]
            changes.setdefault(path, GitFile(path=path)).working = "?"
        elif row[0] in ("1", "u"):
            conflict = row[0] == "u"
            _, xy, sub, *fields, path = row.split(" ", 10 if conflict else 8)
            deleted_side = ""
            if conflict:
                if fields[1] == fields[2] == "000000":
                    deleted_side = "both"
                elif fields[1] == "000000":
                    deleted_side = "ours"
                elif fields[2] == "000000":
                    deleted_side = "theirs"
            changes[path] = GitFile(
                path=path,
                staged="" if conflict else xy[0].strip("."),
                working="U" if conflict else xy[1].strip("."),
                conflict=conflict,
                deleted_side=deleted_side,
                sub=sub if sub.startswith("S") else "",
            )
    return headers, list(changes.values())


def _summarize(row: GitRepository, raw: bytes, staged: bytes) -> None:
    info, files = _parse_status(raw.decode())
    head = info.get("branch.oid", "")
    branch = info.get("branch.head", "")
    row.head = "" if head == "(initial)" else head
    row.branch = "" if branch == "(detached)" else branch
    row.upstream = info.get("branch.upstream", "")
    ahead, behind = info.get("branch.ab", "+0 -0").split()
    row.ahead, row.behind = int(ahead), abs(int(behind))
    # --ignore-submodules=all also hides staged gitlinks. Read those changes
    # from HEAD vs. index only, without opening a child's working directory.
    records = staged.removesuffix(b"\0").split(b"\0")
    pointers = {
        path.decode()
        for meta, path in zip(records[::2], records[1::2], strict=False)
        if b"160000" in meta.split()[:2] or meta.startswith(b":160000 ")
    }
    for file in files:
        if file.sub and not file.conflict:
            continue
        pointers.discard(file.path)
        row.changed += 1
        if file.conflict:
            row.conflicts += 1
            continue
        if file.staged:
            row.staged += 1
        if file.working == "?":
            row.untracked += 1
        elif file.working:
            row.working += 1
    row.staged += len(pointers)
    row.changed += len(pointers)


def _links(data: bytes) -> dict[str, str]:
    result: dict[str, str] = {}
    for row in data.split(b"\0"):
        if row.startswith(b"160000 "):
            meta, path = row.split(b"\t", 1)
            _, oid, stage = meta.split()
            if stage == b"0":
                result[path.decode()] = oid.decode()
    return result


def _url(url: str) -> str:
    if not re.fullmatch(
        r"(?:https://|ssh://(?:[\w.-]+@)?)[\w.-]+(?::\d+)?/\S+|[\w.-]+@[\w.-]+:\S+", url
    ):
        raise InvalidRequestError(
            "HTTPS 또는 SSH 저장소 주소를 입력하세요. 비밀번호를 포함할 수 없습니다."
        )
    return url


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


def _check_same_file(before: os.stat_result, after: os.stat_result) -> None:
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
            _check_same_file(info, os.fstat(stream.fileno()))
            digest.update(_hash_file(stream, info.st_size, deadline))
            _check_deadline(deadline)
            if stamp != _change_time(stream.fileno()):
                raise ConflictError("작업 파일이 바뀌었습니다. 다시 확인하세요.")
            _check_deadline(deadline)
            _check_same_file(info, os.fstat(stream.fileno()))
            observed.append((file.path, info, stamp))
    # Revisit earlier paths after hashing the last file. This is an optimistic
    # snapshot, not a lock against external writers during a later Git command.
    for name, info, stamp in observed:
        _check_deadline(deadline)
        path = checked_git_path(root, name)
        _check_deadline(deadline)
        _check_same_file(info, path.lstat())
        _check_deadline(deadline)
        with os.fdopen(os.open(path, flags), "rb") as stream:
            _check_deadline(deadline)
            _check_same_file(info, os.fstat(stream.fileno()))
            _check_deadline(deadline)
            if _change_time(stream.fileno()) != stamp:
                raise ConflictError("작업 파일이 바뀌었습니다. 다시 확인하세요.")
    _check_deadline(deadline)
    return digest.digest()


def _remote_urls(data: bytes) -> dict[str, list[str]]:
    result: dict[str, list[str]] = {}
    for line in data.decode(errors="replace").splitlines():
        name, tab, detail = line.partition("\t")
        if not tab:
            continue
        url, _, mode = detail.rpartition(" ")
        masked = mask_git_urls(url.split("?", 1)[0].split("#", 1)[0])
        result.setdefault(name, []).append(f"{mode} {masked}")
    return result


def _name(name: str) -> str:
    if not name or name.startswith("-") or re.search(r"[\s\x00-\x1f:~^?*\\\[]|@\{|\.\.", name):
        raise InvalidRequestError("이름이 올바르지 않습니다.")
    return name


class GitStudioService:
    def __init__(self, projects: ProjectService):
        self.projects = projects
        self._write = asyncio.Lock()
        self._probes = asyncio.Semaphore(6)

    async def _index(self, root: Path) -> bytes:
        return await self.projects.run_review_git(
            root, "ls-files", "--stage", "-z", limit=32_000_000
        )

    async def _child(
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

    async def repositories(self, project: str, workspace: str) -> list[GitRepository]:
        _, root, _ = await self.projects.review_workspace(project, workspace)
        base = await self.projects.run_review_git(root, "rev-parse", "--absolute-git-dir")
        return await self._scan(root, Path(base.decode().rstrip("\n")), GitRepository())

    async def _scan(self, root: Path, directory: Path, row: GitRepository) -> list[GitRepository]:
        # Each checkout reports its own files. Letting Git walk nested modules
        # here would repeat that work at every depth and count the same edit twice.
        async with self._probes:
            try:
                if row.repo:
                    child = await self._child(root, row.repo[-1], directory)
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
                    self._index(root),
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
                _summarize(row, raw, staged)
                links = _links(index)
            except (ConflictError, UnavailableError, OSError, ValueError, RuntimeError) as exc:
                row.error = str(exc)
                return [row]
        if links and len(row.repo) >= 24:
            row.error = "24단계 아래의 서브모듈은 표시할 수 없습니다."
            return [row]
        # Release the probe slot before waiting for child tasks.
        children = await asyncio.gather(
            *(
                self._scan(root, directory, GitRepository(repo=[*row.repo, path], index=oid))
                for path, oid in links.items()
            )
        )
        return [row, *(item for group in children for item in group)]

    async def _root(self, project: str, workspace: str, scope: GitScope) -> Path:
        _, root, _ = await self.projects.review_workspace(project, workspace)
        for path in scope.repo:
            if path not in _links(await self._index(root)):
                raise InvalidRequestError("등록된 서브모듈이 아닙니다.")
            child = await self._child(root, path)
            if child is None:
                raise ConflictError("서브모듈 초기화가 필요합니다.")
            root, _ = child
        return root

    async def _verify_links(self, root: Path, index: bytes, depth: int = 0) -> dict[str, Path]:
        # Validate even unmerged entries before Git may recurse via status,
        # diff, sync or update. Never hold a probe slot during recursion.
        paths = {
            line.split(b"\t", 1)[1].decode()
            for line in index.split(b"\0")
            if line.startswith(b"160000 ")
        }
        if not paths:
            return {}
        if depth >= 24:
            raise ConflictError("서브모듈 깊이 제한을 초과했습니다.")
        base = await self.projects.run_review_git(root, "rev-parse", "--absolute-git-dir")
        directory = Path(base.decode().rstrip("\n"))
        children: dict[str, Path] = {}

        async def check(path: str) -> None:
            async with self._probes:
                child = await self._child(root, path, directory)
                if child is None:
                    return
                children[path] = child[0]
                nested_index = await self._index(child[0])
            await self._verify_links(child[0], nested_index, depth + 1)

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

    async def _snapshot(self, root: Path) -> GitStatus:
        git = self.projects.run_review_git
        flagged = await git(root, "ls-files", "--stage", "-v", "-z", limit=32_000_000)
        entries = flagged.split(b"\0")[:-1]
        index = b"".join(entry[2:] + b"\0" for entry in entries)
        children = await self._verify_links(root, index)
        raw, refs, remotes, stashes, git_dir = await asyncio.gather(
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
        try:
            info, files = _parse_status(raw.decode())
            links = _links(index)
            hidden = [
                GitFile(path=entry.split(b"\t", 1)[1].decode(), working="M")
                for entry in entries
                if entry[:1].islower()
            ]
        except UnicodeError as exc:
            raise ConflictError("UTF-8로 읽을 수 없는 파일 이름이 있습니다.") from exc
        head = info.get("branch.oid", "")
        branch = info.get("branch.head", "")
        if head == "(initial)":
            head = ""
        if branch == "(detached)":
            branch = ""
        ahead, behind = info.get("branch.ab", "+0 -0").split()
        directory = Path(git_dir.decode().rstrip("\n"))
        operation = next(
            (op for marker, op in _OPERATIONS.items() if (directory / marker).exists()), ""
        )
        if not operation and await asyncio.to_thread((directory / "sequencer").exists):
            operation = "sequencer"
        version = hashlib.sha256()
        for item in (raw, flagged, refs, remotes, stashes, operation.encode()):
            version.update(item)
        ref_list: list[GitRef] = []
        upstream_remote = upstream_branch = ""
        for line in refs.decode(errors="replace").split("\n"):
            if line:
                name, oid, peeled, sym, remote, source = line.split("\0")
                if name == "refs/heads/" + branch and source.startswith("refs/heads/"):
                    upstream_remote = remote
                    upstream_branch = source.removeprefix("refs/heads/")
                if not sym:
                    ref_list.append(GitRef(name=name, oid=peeled or oid, object_oid=oid))
        dirty = {f.path for f in files if f.sub and f.sub[2:] != ".."}
        modules = await asyncio.gather(
            *(
                self._module(children.get(path), path, oid, path in dirty)
                for path, oid in links.items()
            )
        )
        for module in modules:
            version.update(module.head.encode())
        urls = _remote_urls(remotes)
        try:
            deadline = time.monotonic() + 15
            async with asyncio.timeout(deadline - time.monotonic()):
                version.update(
                    await asyncio.to_thread(_worktree_version, root, files + hidden, deadline)
                )
        except TimeoutError as exc:
            raise UnavailableError("작업 파일 확인 시간이 초과됐습니다.") from exc
        except OSError as exc:
            raise ConflictError("작업 폴더의 변경을 확인할 수 없습니다.") from exc
        return GitStatus(
            root=str(root),
            version=version.hexdigest(),
            head=head,
            branch=branch,
            upstream=info.get("branch.upstream", ""),
            upstream_remote=upstream_remote,
            upstream_branch=upstream_branch,
            ahead=int(ahead),
            behind=abs(int(behind)),
            operation=operation,
            files=files,
            modules=modules,
            refs=ref_list,
            remotes=list(urls),
            remote_urls=urls,
            stashes=[
                GitRef(oid=line.partition("\0")[0], name=line.partition("\0")[2])
                for line in stashes.decode(errors="replace").split("\n")
                if line
            ],
        )

    async def status(self, project: str, workspace: str, query: GitQuery) -> GitStatus:
        root = await self._root(project, workspace, query)
        status = await self._snapshot(root)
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
            parts = iter(raw.decode(errors="replace").removesuffix("\0").split("\0"))
            for oid, parents, author, date, subject in zip(
                parts, parts, parts, parts, parts, strict=False
            ):
                if len(status.commits) == query.limit:
                    status.more = True
                    break
                status.commits.append(
                    GitCommit(
                        oid=oid, parents=parents.split(), author=author, date=date, subject=subject
                    )
                )
        return status

    async def diff(self, project: str, workspace: str, query: GitDiffQuery) -> GitDiff:
        root = await self._root(project, workspace, query)
        git = self.projects.run_review_git
        path = query.path
        if "\0" in path:
            raise InvalidRequestError("경로가 올바르지 않습니다.")
        if query.kind == "merge":
            if not _OID.fullmatch(query.base) or not _OID.fullmatch(query.oid):
                raise InvalidRequestError("병합할 커밋을 다시 선택하세요.")
            args = ["diff", *_PATCH, "--ignore-submodules=none", f"{query.base}...{query.oid}"]
            if path:
                patch = await git(root, *args, "--", path)
                return GitDiff(patch=patch.decode(errors="replace"))
            names, subjects = await asyncio.gather(
                git(root, *args, "--name-only", "-z", "--"),
                git(
                    root,
                    "log",
                    "-31",
                    "--no-show-signature",
                    "--format=%h%x09%s",
                    f"{query.base}..{query.oid}",
                    "--",
                ),
            )
            return GitDiff(
                files=[p.decode(errors="replace") for p in names.split(b"\0") if p],
                message=subjects.decode(errors="replace").removesuffix("\n"),
                patch="",
            )
        if query.kind in ("commit", "stash"):
            oid = query.oid
            if not _OID.fullmatch(oid):
                raise InvalidRequestError("커밋 ID가 올바르지 않습니다.")
            message = await git(root, "show", "-s", "--no-show-signature", "--format=%B", oid, "--")
            args = [
                "diff-tree",
                "-r",
                "--root",
                "--diff-merges=first-parent",
                "--no-commit-id",
                *_PATCH,
                oid,
            ]
            if query.kind == "stash":
                args = ["stash", "show", "--include-untracked", *_PATCH, oid]
            names = await git(root, *args, "--name-only", "-z")
            files = [p.decode(errors="replace") for p in names.split(b"\0") if p]
            if not path or path not in files:
                path = files[0] if files else ""
            if query.kind == "stash":
                patch = await git(root, *args, "-p")
            else:
                patch = await git(root, *args, "-p", "--", path) if path else b""
            return GitDiff(
                files=[] if query.kind == "stash" else files,
                patch=patch.decode(errors="replace"),
                message=message.decode(errors="replace").strip(),
            )
        await self._verify_links(root, await self._index(root))
        raw = await git(
            root,
            "status",
            "--porcelain=v2",
            "--no-renames",
            "-z",
            "-uall",
            "--ignore-submodules=none",
            "--",
            path,
        )
        _, files_changed = _parse_status(raw.decode(errors="replace"))
        file = next((f for f in files_changed if f.path == path), None)
        if file is None:
            raise ConflictError("변경 파일을 다시 선택하세요.")
        if query.kind == "working" and file.working == "?":
            return GitDiff(patch=await asyncio.to_thread(untracked_patch, root, path))
        patch = await self._file_patch(root, path, query.kind == "staged")
        return GitDiff(patch=patch.decode(errors="replace"), hunks=list(_hunks(patch)))

    async def _file_patch(self, root: Path, path: str, staged: bool) -> bytes:
        return await self.projects.run_review_git(
            root,
            "diff",
            *_PATCH,
            "--src-prefix=a/",
            "--dst-prefix=b/",
            "--output-indicator-new=+",
            "--output-indicator-old=-",
            "--output-indicator-context= ",
            "--submodule=log",
            "--ignore-submodules=none",
            *(["--cached"] if staged else []),
            "--",
            path,
        )

    async def _pull(self, project: str, root: Path, state: GitStatus, args: list[str]) -> str:
        run = self.projects.run_git_action
        git = self.projects.run_review_git
        ref = f"refs/ssd-studio/pull/{uuid4().hex}"
        try:
            await run(project, root, *args[:-1], f"{args[-1]}:{ref}", network=True)
            fetched = (await git(root, "rev-parse", "--verify", ref)).decode().strip()
            current = await self._snapshot(root)
            branch = (await git(root, "symbolic-ref", "HEAD")).decode().strip()
            if (
                not _OID.fullmatch(fetched)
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
        paths = _links(await self._index(root))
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
            await self._child(root, path, base)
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
            child = await self._child(root, path, base)
            if child is not None:
                outputs.append(await self._update_modules(project, child[0], op, "", depth + 1))
        return "\n".join(filter(None, outputs))[:100000]

    async def action(self, project: str, workspace: str, request: GitAction) -> dict[str, str]:
        async with self._write:
            data = request.value.encode() if request.action in ("commit", "amend") else None
            if "\0" in request.target + request.value:
                raise InvalidRequestError("잘못된 인자입니다.")
            if request.action in ("init", "clone"):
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
                    else ["clone", "--", _url(request.target), "."]
                )
            else:
                root = await self._root(project, workspace, request)
                if request.action in ("merge", "reset"):
                    return await self._locked_checkout(project, root, request)
                state = await self._confirmed_state(root, request.version)
                if request.action in ("update", "update-remote", "sync"):
                    modules = [
                        m for m in state.modules if not request.target or m.path == request.target
                    ]
                    if not modules or any(m.error for m in modules):
                        raise InvalidRequestError("서브모듈을 확인하세요.")
                    if request.action != "sync" and any(m.dirty for m in modules):
                        raise ConflictError(
                            "서브모듈 내부 변경을 먼저 커밋하거나 stash에 보관하세요."
                        )
                    output = await self._update_modules(
                        project, root, request.action, request.target, len(request.repo)
                    )
                    return {"output": output}
                if request.action in ("stage-all", "stash"):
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
                        _, current = _parse_status(latest.decode())
                    except UnicodeError as exc:
                        raise ConflictError("UTF-8로 읽을 수 없는 파일 이름이 있습니다.") from exc
                    if {f.path for f in current if f.working == "?"} != {
                        f.path for f in state.files if f.working == "?"
                    }:
                        raise ConflictError("미추적 파일 목록이 변경됐습니다. 다시 확인하세요.")
                    if any(f.path.endswith("/") for f in current if f.working == "?"):
                        raise ConflictError("미등록 중첩 저장소를 먼저 별도로 처리하세요.")
                if request.action in ("stage-modules", "stage-all"):
                    if request.action == "stage-all":
                        if any(f.conflict for f in state.files):
                            raise ConflictError("충돌 파일은 개별적으로 해결하세요.")
                        paths = [f.path for f in state.files if f.working]
                    else:
                        paths = [m.path for m in state.modules if m.head and m.head != m.index]
                    if not paths:
                        raise ConflictError("스테이징할 변경이 없습니다.")
                    args = ["add", "--pathspec-from-file=-", "--pathspec-file-nul"]
                    data = b"".join(path.encode() + b"\0" for path in paths)
                elif request.action in ("stage-hunk", "unstage-hunk"):
                    staged = request.action == "unstage-hunk"
                    if not any(
                        f.path == request.target and not f.conflict and not f.sub
                        for f in state.files
                    ):
                        raise InvalidRequestError("부분 스테이징할 파일을 다시 선택하세요.")
                    patch = await self._file_patch(root, request.target, staged)
                    data = _hunks(patch).get(request.value)
                    if not data:
                        raise ConflictError("변경 구간이 달라졌습니다. 다시 확인하세요.")
                    args = [
                        "apply",
                        "--cached",
                        "--whitespace=nowarn",
                        *(["--reverse"] if staged else []),
                        "-",
                    ]
                else:
                    args = _command(root, state, request)
                    if request.action == "pull":
                        return {"output": await self._pull(project, root, state, args)}
                    if args[0] in ("rebase", "cherry-pick", "switch") and (
                        request.action not in ("abort", "continue")
                        and (request.action != "branch" or request.value)
                    ):
                        target = (
                            "refs/heads/" + request.target
                            if request.action == "switch"
                            else args[-1]
                        )
                        await self._protect_checkout(root, target)
                    if request.action == "add-module":
                        base = await self.projects.run_review_git(
                            root, "rev-parse", "--absolute-git-dir"
                        )
                        directory = Path(base.decode().rstrip("\n"))
                        checked_git_path(root, ".gitmodules")
                        if checked_git_path(directory, "modules/" + request.target).exists():
                            raise ConflictError(
                                "기존 서브모듈 Git 디렉터리를 재사용할 수 없습니다."
                            )
            network = request.action in (
                "fetch",
                "push",
                "clone",
                "add-module",
            )
            output = await self.projects.run_git_action(
                project, root, *args, data=data, network=network
            )
            return {"output": output}

    async def _confirmed_state(self, root: Path, version: str) -> GitStatus:
        state = await self._snapshot(root)
        if state.version != version:
            raise ConflictError(
                "저장소 상태가 변경됐습니다. 최신 내용을 확인한 뒤 다시 시도하세요."
            )
        return state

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
            state = await self._confirmed_state(root, request.version)
            args = _command(root, state, request)
            await self._check_sequencer(root)
            if _OID.fullmatch(request.target):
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
            *_PATCH,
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
            await self._confirmed_state(root, state.version)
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


def _command(root: Path, state: GitStatus, request: GitAction) -> list[str]:
    op, target, value = request.action, request.target, request.value
    file = next((f for f in state.files if f.path == target), None)
    refs = {r.name for r in state.refs}
    conflict = any(f.conflict for f in state.files)
    invalid = InvalidRequestError("현재 상태 또는 선택한 대상에는 이 작업을 수행할 수 없습니다.")
    if op in ("stage", "unstage", "ours", "theirs", "discard"):
        if file is None or target.endswith("/"):
            raise invalid
        if op == "stage" and file.working:
            return ["add", "--", target]
        if op == "unstage" and file.staged:
            return ["reset", "-q", "--", target]
        if op in ("ours", "theirs") and file.conflict and not file.sub:
            if file.deleted_side in (op, "both"):
                return ["rm", "--", target]
            return ["restore", "--worktree", f"--{op}", "--", target]
        if op == "discard" and file.working in ("M", "D") and not file.sub:
            return ["restore", "--worktree", "--", target]
        raise invalid
    if op == "unstage-all" and not conflict:
        return ["reset", "-q", "--", "."]
    if op in ("commit", "amend") and value.strip() and not conflict:
        if op == "amend" and (not state.head or state.operation):
            raise invalid
        return ["commit", *(["--amend"] if op == "amend" else []), "-F", "-"]
    if op in ("switch", "delete-branch"):
        if "refs/heads/" + _name(target) not in refs or target == state.branch:
            raise invalid
        return (
            ["switch", "--no-overwrite-ignore", "--no-guess", "--", target]
            if op == "switch"
            else ["branch", "-d", "--", target]
        )
    if op == "merge" and (
        target in refs
        or (_OID.fullmatch(target) and state.head and not state.operation and not conflict)
    ):
        return ["merge", "--no-overwrite-ignore", "--no-edit", "--no-autostash", "--", target]
    if (
        op == "rebase"
        and target in refs
        and state.branch
        and not state.files
        and not state.operation
    ):
        return ["rebase", "--no-autostash", "--no-update-refs", target]
    if op == "track" and target.startswith("refs/remotes/") and target in refs:
        return ["switch", "--no-overwrite-ignore", "--track", "-c", _name(value), target]
    if op in ("branch", "tag"):
        if value and not _OID.fullmatch(value):
            raise invalid
        args = ["switch", "--no-overwrite-ignore", "-c"] if op == "branch" else ["tag"]
        return [*args, _name(target), *([value] if value else [])]
    if op == "delete-tag" and "refs/tags/" + _name(target) in refs:
        return ["tag", "-d", "--", target]
    if op in ("revert", "cherry-pick") and _OID.fullmatch(target) and not state.files:
        return [op, "--no-edit", target]
    if op == "reset":
        if not state.head or not _OID.fullmatch(target) or value not in ("soft", "mixed", "hard"):
            raise invalid
        if state.operation or conflict:
            raise ConflictError("진행 중인 Git 작업이나 충돌을 먼저 처리하세요.")
        return ["reset", f"--{value}", "--no-recurse-submodules", target, "--"]
    if op in ("continue", "abort") and state.operation in (
        "merge",
        "revert",
        "cherry-pick",
        "rebase",
    ):
        return [state.operation, "--" + op]
    if op == "stash" and not conflict:
        return ["stash", "push", "--include-untracked", *(["-m", value] if value else [])]
    if op in ("apply", "pop", "drop"):
        positions = [
            i
            for i, stash in enumerate(state.stashes)
            if stash.oid == target and (not value or value == str(i))
        ]
        if len(positions) == 1:
            return ["stash", op, f"stash@{{{positions[0]}}}"]
    if op == "add-remote":
        return ["remote", "add", _name(target), _url(value)]
    if op == "set-remote" and target in state.remotes:
        return ["remote", "set-url", _name(target), _url(value)]
    if op == "remove-remote" and target in state.remotes:
        return ["remote", "remove", _name(target)]
    if op in ("fetch", "pull", "push") and target in state.remotes:
        _name(target)
        if op == "fetch":
            return ["fetch", "--no-recurse-submodules", "--", target]
        if not state.branch:
            raise invalid
        branch = "refs/heads/" + _name(value)
        if op == "pull":
            return [
                "fetch",
                "--no-write-fetch-head",
                "--no-recurse-submodules",
                "--",
                target,
                branch,
            ]
        return [
            "push",
            "--recurse-submodules=no",
            "--no-force",
            "--no-follow-tags",
            "--set-upstream",
            "--",
            target,
            "HEAD:" + branch,
        ]
    if op == "add-module":
        if not target or target.startswith("-") or checked_git_path(root, target).exists():
            raise invalid
        return ["submodule", "add", "--", _url(value), target]
    raise invalid
