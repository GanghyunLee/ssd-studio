"""Git previews and server-generated patches for partial staging."""

from __future__ import annotations

import asyncio
import hashlib
import re
from collections.abc import Iterator
from pathlib import Path

from ssd_studio.errors import ConflictError, InvalidRequestError
from ssd_studio.services import git_commands, git_parsing
from ssd_studio.services.git_models import (
    GitAction,
    GitDiff,
    GitDiffQuery,
    GitStatus,
)
from ssd_studio.services.projects import ProjectService
from ssd_studio.services.reviews import untracked_patch

PATCH = ("--no-ext-diff", "--no-textconv", "--no-color", "--no-renames", "--submodule=short")


def _hunks(patch: bytes) -> Iterator[tuple[str, bytes, bytes]]:
    # Only plain text modifications. Creation, deletion, symlink and mode
    # changes need whole-file staging. Hash the full diff to detect stale clicks.
    chunks = re.split(rb"(?m)(?=^@@ -)", patch)
    header = chunks[0]
    if not re.search(rb"(?m)^index [0-9a-f]+\.\.[0-9a-f]+ 100(?:644|755)$", header):
        return
    digest = hashlib.sha256(patch).hexdigest()

    for i, chunk in enumerate(chunks[1:]):
        yield f"{digest}-{i}", header, chunk


async def merge_preview(projects: ProjectService, root: Path, query: GitDiffQuery) -> GitDiff:
    git = projects.run_review_git
    path = query.path
    if not git_commands.OID.fullmatch(query.base) or not git_commands.OID.fullmatch(query.oid):
        raise InvalidRequestError("병합할 커밋을 다시 선택하세요.")
    args = ["diff", *PATCH, "--ignore-submodules=none", f"{query.base}...{query.oid}"]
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


async def revision(projects: ProjectService, root: Path, query: GitDiffQuery) -> GitDiff:
    git = projects.run_review_git
    path = query.path
    oid = query.oid
    if not git_commands.OID.fullmatch(oid):
        raise InvalidRequestError("커밋 ID가 올바르지 않습니다.")
    message = await git(root, "show", "-s", "--no-show-signature", "--format=%B", oid, "--")
    args = [
        "diff-tree",
        "-r",
        "--root",
        "--diff-merges=first-parent",
        "--no-commit-id",
        *PATCH,
        oid,
    ]
    if query.kind == "stash":
        args = ["stash", "show", "--include-untracked", *PATCH, oid]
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


async def file_diff(projects: ProjectService, root: Path, query: GitDiffQuery) -> GitDiff:
    git = projects.run_review_git
    path = query.path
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
    _, files_changed = git_parsing.parse_status(raw.decode(errors="replace"))
    file = next((f for f in files_changed if f.path == path), None)
    if file is None:
        raise ConflictError("변경 파일을 다시 선택하세요.")
    if query.kind == "working" and file.working == "?":
        return GitDiff(patch=await asyncio.to_thread(untracked_patch, root, path))
    patch = await _file_patch(projects, root, path, query.kind == "staged")
    return GitDiff(patch=patch.decode(errors="replace"), hunks=[key for key, _, _ in _hunks(patch)])


async def _file_patch(projects: ProjectService, root: Path, path: str, staged: bool) -> bytes:
    return await projects.run_review_git(
        root,
        "diff",
        *PATCH,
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


async def hunk_command(
    projects: ProjectService, root: Path, state: GitStatus, request: GitAction
) -> tuple[list[str], bytes]:
    staged = request.action == "unstage-hunk"
    if not any(f.path == request.target and not f.conflict and not f.sub for f in state.files):
        raise InvalidRequestError("부분 스테이징할 파일을 다시 선택하세요.")
    patch = await _file_patch(projects, root, request.target, staged)
    data = next(
        (header + chunk for key, header, chunk in _hunks(patch) if key == request.value), None
    )
    if not data:
        raise ConflictError("변경 구간이 달라졌습니다. 다시 확인하세요.")
    args = [
        "apply",
        "--cached",
        "--whitespace=nowarn",
        *(["--reverse"] if staged else []),
        "-",
    ]
    return args, data
