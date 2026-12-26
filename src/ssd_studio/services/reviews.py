"""Read-only worktree snapshots and persisted line review comments (architecture 9.7)."""

from __future__ import annotations

import asyncio
import io
import os
import re
import secrets
import stat
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path, PureWindowsPath

from ssd_studio.errors import ConflictError, NotFoundError, UnavailableError
from ssd_studio.models import (
    REVIEW_LINE_LENGTH,
    ChangeFile,
    DiffLine,
    ReviewComment,
    ReviewCommentCreate,
    ReviewCommentEdit,
    WorkspaceChanges,
)
from ssd_studio.services.projects import ProjectService
from ssd_studio.services.state import StateStore, StoredReviewComment, StudioState

_MAX_FILE_BYTES = 262_144
_MAX_INPUT_LINES = 5000
_MAX_FILE_LINES = 1500
_MAX_FILES = 400
_MAX_LINES = 6000
_MAX_TEXT_BYTES = 1_000_000
_MAX_COMMENTS = 200
_SIGN = {"add": "+", "delete": "-", "context": " "}
_OID = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?\Z")


@dataclass(frozen=True)
class _Candidate:
    old_mode: str = "000000"
    new_mode: str = "000000"
    oid: str = ""
    untracked: bool = False

    @property
    def in_head(self) -> bool:
        return self.old_mode != "000000"


class _FileWithoutLines(Exception):
    def __init__(self, reason: str, *, linked_parent: bool = False) -> None:
        self.reason = reason
        self.linked_parent = linked_parent
        super().__init__(reason)


class WorktreeReviewService:
    def __init__(self, projects: ProjectService, state: StateStore) -> None:
        self._projects = projects
        self._state = state

    async def changes(self, project_id: str, workspace_id: str) -> WorkspaceChanges:
        head, files = await self._diff(project_id, workspace_id)
        by_path = {file.path: file for file in files}
        comments = [
            _review_comment(comment, stale=not _matches(by_path.get(comment.path), comment))
            for comment in self._state.snapshot().review_comments
            if (comment.project_id, comment.workspace_id) == (project_id, workspace_id)
        ]
        return WorkspaceChanges(head=head, files=files, comments=comments)

    async def create(
        self, project_id: str, workspace_id: str, body: ReviewCommentCreate
    ) -> ReviewComment:
        _, files = await self._diff(project_id, workspace_id)
        if not _matches(next((file for file in files if file.path == body.path), None), body):
            raise ConflictError("검토 대상 줄이 바뀌었다.", code="stale_review_comment")
        comment = StoredReviewComment(
            **body.model_dump(),
            id=secrets.token_hex(12),
            project_id=project_id,
            workspace_id=workspace_id,
        )

        def add(state: StudioState) -> None:
            if not any(project.id == project_id for project in state.projects):
                raise NotFoundError(f"프로젝트를 찾을 수 없다: {project_id}")
            count = sum(
                (item.project_id, item.workspace_id) == (project_id, workspace_id)
                for item in state.review_comments
            )
            if count >= _MAX_COMMENTS:
                raise ConflictError("검토 코멘트 개수 제한을 넘었다.", code="review_limit")
            state.review_comments.append(comment)

        self._state.update(add)
        return _review_comment(comment, stale=False)

    async def update(
        self, project_id: str, workspace_id: str, comment_id: str, body: ReviewCommentEdit
    ) -> ReviewComment:
        _, files = await self._diff(project_id, workspace_id)

        def edit(state: StudioState) -> StoredReviewComment:
            index = _comment_index(state, project_id, workspace_id, comment_id)
            comment = state.review_comments[index]
            comment.body = body.body
            return comment

        comment = self._state.update(edit)
        file = next((file for file in files if file.path == comment.path), None)
        return _review_comment(comment, stale=not _matches(file, comment))

    async def delete(self, project_id: str, workspace_id: str, comment_id: str) -> None:
        await self._scope(project_id, workspace_id)

        def remove(state: StudioState) -> None:
            index = _comment_index(state, project_id, workspace_id, comment_id)
            del state.review_comments[index]

        self._state.update(remove)

    async def _scope(self, project_id: str, workspace_id: str) -> tuple[Path, str, str | None]:
        workspace, root, head = await self._projects.review_workspace(project_id, workspace_id)
        try:
            relative = Path(workspace.path).relative_to(root)
            if await asyncio.to_thread(_probe, root, relative) is None:
                raise NotFoundError(f"Workspace를 찾을 수 없다: {workspace_id}")
        except (OSError, ValueError, _FileWithoutLines) as exc:
            raise UnavailableError("Workspace 경로를 안전하게 읽을 수 없다.") from exc
        if head is not None and _OID.fullmatch(head) is None:
            raise UnavailableError("Git HEAD를 읽을 수 없다.")
        return root, relative.as_posix(), head

    async def _diff(
        self, project_id: str, workspace_id: str
    ) -> tuple[str | None, list[ChangeFile]]:
        root, scope, head = await self._scope(project_id, workspace_id)
        candidates = await self._candidates(root, scope, head)
        if len(candidates) > _MAX_FILES:
            raise UnavailableError("검토할 변경 파일의 개수 제한을 넘었다.", code="review_limit")
        binary = await self._binary_paths(root, candidates)
        prefix = b"" if scope == "." else f"{scope}/".encode()
        files: list[ChangeFile] = []
        remaining_lines, remaining_bytes = _MAX_LINES, _MAX_TEXT_BYTES
        for full_path, candidate in sorted(candidates.items()):
            if not full_path.startswith(prefix):
                raise UnavailableError("Git 변경 목록의 경로가 Workspace 범위를 벗어났다.")
            file = await self._file(
                root, full_path, full_path[len(prefix) :], candidate, full_path in binary
            )
            if file is None:
                continue
            line_bytes = sum(len(line.text.encode("utf-8")) for line in file.lines)
            if len(file.lines) > remaining_lines or line_bytes > remaining_bytes:
                file.reason = "diff_limit"
                file.lines = []
            else:
                remaining_lines -= len(file.lines)
                remaining_bytes -= line_bytes
            files.append(file)
        return head, files

    async def _candidates(
        self, root: Path, scope: str, head: str | None
    ) -> dict[bytes, _Candidate]:
        listed = await self._projects.run_review_git(
            root,
            "ls-files",
            "--others",
            "--exclude-standard",
            "-z",
            "--",
            scope,
        )
        untracked = set(listed.split(b"\0")[:-1])
        candidates = dict.fromkeys(untracked, _Candidate(untracked=True))
        if head is None:
            staged = await self._projects.run_review_git(
                root, "ls-files", "--stage", "-z", "--", scope
            )
            for record in staged.split(b"\0")[:-1]:
                header, _, path = record.partition(b"\t")
                mode = header.split(b" ", 1)[0].decode("ascii", "replace")
                candidates[path] = _Candidate(new_mode=mode)
            return candidates
        raw = await self._projects.run_review_git(
            root,
            "diff-index",
            "--raw",
            "-z",
            "--no-abbrev",
            "--no-renames",
            "--no-ext-diff",
            "--no-textconv",
            "--ignore-submodules=dirty",
            head,
            "--",
            scope,
        )
        records = raw.split(b"\0")[:-1]
        if len(records) % 2:
            raise UnavailableError("Git 변경 목록을 읽을 수 없다.")
        for header, path in zip(records[::2], records[1::2], strict=True):
            modes = header.decode("ascii", "replace").removeprefix(":").split()
            if len(modes) != 5 or _OID.fullmatch(modes[2]) is None:
                raise UnavailableError("Git 변경 목록을 읽을 수 없다.")
            candidates[path] = _Candidate(
                old_mode=modes[0], new_mode=modes[1], oid=modes[2], untracked=path in untracked
            )
        return candidates

    async def _binary_paths(self, root: Path, candidates: dict[bytes, _Candidate]) -> set[bytes]:
        paths: list[bytes] = []
        for path in candidates:
            try:
                _relative_path(path.removesuffix(b"/"))
            except _FileWithoutLines:
                continue
            paths.append(path)
        if not paths:
            return set()
        result = await self._projects.run_review_git(
            root,
            "check-attr",
            "--cached",
            "-z",
            "diff",
            "--stdin",
            data=b"\0".join(paths) + b"\0",
        )
        records = result.split(b"\0")[:-1]
        if len(records) != len(paths) * 3:
            raise UnavailableError("Git diff 속성을 읽을 수 없다.")
        return {
            path
            for path, _, value in zip(records[::3], records[1::3], records[2::3], strict=True)
            if value == b"unset"
        }

    async def _file(
        self, root: Path, full_path: bytes, path: bytes, candidate: _Candidate, binary: bool
    ) -> ChangeFile | None:
        file = ChangeFile(
            path=path.decode("utf-8", "replace").removesuffix("/"),
            status="modified" if candidate.in_head else "added",
        )
        try:
            relative = _relative_path(full_path.removesuffix(b"/"))
            # A staged removal can leave an ignored file on disk. Only review a replacement
            # if Git included it in the nonignored untracked paths.
            removed = (
                candidate.in_head and candidate.new_mode == "000000" and not candidate.untracked
            )
            metadata = None if removed else await asyncio.to_thread(_probe, root, relative)
            modes = (candidate.old_mode, candidate.new_mode)
            directory = metadata is not None and stat.S_ISDIR(metadata.st_mode)
            if metadata is None or (
                directory and not full_path.endswith(b"/") and "160000" not in modes
            ):
                if not candidate.in_head:
                    return None
                file.status = "deleted"
            if "160000" in modes:
                raise _FileWithoutLines("submodule")
            if "120000" in modes:
                raise _FileWithoutLines("symlink")
            if directory and file.status != "deleted":
                raise _FileWithoutLines("nested_repository")

            before = await self._blob(root, candidate.oid) if candidate.in_head else b""
            after = (
                await asyncio.to_thread(_read_file, root, relative, metadata)
                if file.status != "deleted" and metadata is not None
                else b""
            )
            if binary and before != after:
                raise _FileWithoutLines("binary")
            file.lines = await asyncio.to_thread(_diff_lines, before, after)
            if not file.lines:
                if file.status != "modified":
                    file.reason = "empty_file"
                elif candidate.new_mode not in ("000000", candidate.old_mode):
                    file.reason = "mode_change"
                else:
                    return None
        except _FileWithoutLines as exc:
            if exc.linked_parent and not candidate.in_head:
                return None
            file.reason = exc.reason
        except OSError:
            file.reason = "read_error"
        return file

    async def _blob(self, root: Path, oid: str) -> bytes:
        size = await self._projects.run_review_git(root, "cat-file", "-s", oid, limit=100)
        if not size.strip().isdigit():
            raise UnavailableError("Git blob의 크기를 읽을 수 없다.")
        if int(size) > _MAX_FILE_BYTES:
            raise _FileWithoutLines("file_limit")
        return await self._projects.run_review_git(
            root, "cat-file", "blob", oid, limit=_MAX_FILE_BYTES
        )


def checked_git_path(root: Path, name: str) -> Path:
    """Validate a worktree path, including existing ancestors of a new file."""
    try:
        relative = _relative_path(name.encode())
        _probe(root, relative)
        return root / relative
    except (OSError, _FileWithoutLines, ValueError) as exc:
        raise ConflictError("안전하게 접근할 수 없는 Git 경로입니다.") from exc


def untracked_patch(root: Path, name: str) -> str:
    try:
        relative = _relative_path(name.encode())
        metadata = _probe(root, relative)
        if metadata is None:
            raise _FileWithoutLines("deleted")
        data = _read_file(root, relative, metadata)
        if b"\0" in data:
            return "바이너리 파일"
        return "\n".join("+" + line for line in data.decode().splitlines())
    except (OSError, _FileWithoutLines, ValueError):
        return "파일이 변경됐거나 미리 볼 수 없는 형식 또는 크기입니다."


def _relative_path(raw: bytes) -> Path:
    try:
        name = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise _FileWithoutLines("path_encoding") from exc
    parts = name.split("/")
    if any(part in ("", ".", "..") or part.casefold() == ".git" for part in parts):
        raise _FileWithoutLines("unsafe_path")
    if os.name == "nt" and any(
        "\\" in part
        or ":" in part
        or part.casefold() == "git~1"
        or part.endswith((" ", "."))
        or PureWindowsPath(part).is_reserved()
        for part in parts
    ):
        raise _FileWithoutLines("unsafe_path")
    return Path(*parts)


def _probe(root: Path, relative: Path) -> os.stat_result | None:
    current = root
    target = root / relative
    result: os.stat_result | None = None
    try:
        if root.resolve(strict=True) != root:
            raise _FileWithoutLines("symlink", linked_parent=True)
        for part in (".", *relative.parts):
            current /= part
            result = current.lstat()
            if stat.S_ISLNK(result.st_mode) or (
                getattr(result, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            ):
                raise _FileWithoutLines("symlink", linked_parent=current != target)
    except (FileNotFoundError, NotADirectoryError):
        return None
    except RuntimeError as exc:  # pathlib on Python 3.12 raises this for link loops.
        raise _FileWithoutLines("symlink", linked_parent=True) from exc
    return result


def _read_file(root: Path, path: Path, expected: os.stat_result) -> bytes:
    if not stat.S_ISREG(expected.st_mode):
        raise _FileWithoutLines("unsupported_file")
    if expected.st_size > _MAX_FILE_BYTES:
        raise _FileWithoutLines("file_limit")
    flags = getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    descriptor = os.open(root / path, os.O_RDONLY | flags)
    with os.fdopen(descriptor, "rb") as handle:
        opened = os.fstat(handle.fileno())
        current = _probe(root, path)
        if (
            current is None
            or not stat.S_ISREG(opened.st_mode)
            or not os.path.samestat(expected, opened)
            or not os.path.samestat(current, opened)
        ):
            raise _FileWithoutLines("file_changed")
        data = handle.read(_MAX_FILE_BYTES + 1)
        if len(data) > _MAX_FILE_BYTES:
            raise _FileWithoutLines("file_limit")
        if os.fstat(handle.fileno()).st_mtime_ns != opened.st_mtime_ns:
            raise _FileWithoutLines("file_changed")
        return data


def _diff_lines(before: bytes, after: bytes) -> list[DiffLine]:
    if before == after:
        return []
    if b"\0" in before or b"\0" in after:
        raise _FileWithoutLines("binary")
    try:
        old, new = [
            io.StringIO(data.decode().replace("\r\n", "\n")).readlines() for data in (before, after)
        ]
    except UnicodeDecodeError as exc:
        raise _FileWithoutLines("binary_or_encoding") from exc
    if len(old) + len(new) > _MAX_INPUT_LINES or any(
        len(line.rstrip("\n")) > REVIEW_LINE_LENGTH for line in (*old, *new)
    ):
        raise _FileWithoutLines("file_limit")
    lines: list[DiffLine] = []
    for group in SequenceMatcher(None, old, new).get_grouped_opcodes(3):
        _, i, _, j, _ = group[0]
        _, _, end_i, _, end_j = group[-1]
        lines.append(
            DiffLine(kind="hunk", text=f"@@ -{_hunk_range(i, end_i)} +{_hunk_range(j, end_j)} @@")
        )
        for tag, i, end_i, j, end_j in group:
            if tag == "equal":
                lines.extend(
                    DiffLine(
                        kind="context",
                        old_line=x + 1,
                        new_line=y + 1,
                        text=old[x].removesuffix("\n"),
                    )
                    for x, y in zip(range(i, end_i), range(j, end_j), strict=True)
                )
                continue
            lines.extend(
                DiffLine(kind="delete", old_line=x + 1, text=old[x].removesuffix("\n"))
                for x in range(i, end_i)
            )
            lines.extend(
                DiffLine(kind="add", new_line=y + 1, text=new[y].removesuffix("\n"))
                for y in range(j, end_j)
            )
        if len(lines) > _MAX_FILE_LINES:
            raise _FileWithoutLines("diff_limit")
    return lines


def _hunk_range(start: int, end: int) -> str:
    length = end - start
    if length == 1:
        return str(start + 1)
    return f"{start + bool(length)},{length}"


def _matches(file: ChangeFile | None, anchor: ReviewCommentCreate) -> bool:
    if file is None:
        return False
    for index, line in enumerate(file.lines):
        number = line.new_line if anchor.side == "add" else line.old_line
        if (line.kind, number, line.text) != (anchor.side, anchor.line, anchor.text):
            continue
        start, end = index, index + 1
        while start > max(0, index - 2) and file.lines[start - 1].kind != "hunk":
            start -= 1
        while end < min(len(file.lines), index + 3) and file.lines[end].kind != "hunk":
            end += 1
        context = "\n".join(_SIGN[item.kind] + item.text for item in file.lines[start:end])
        return context == anchor.context
    return False


def _comment_index(state: StudioState, project_id: str, workspace_id: str, comment_id: str) -> int:
    for index, comment in enumerate(state.review_comments):
        if (comment.project_id, comment.workspace_id, comment.id) == (
            project_id,
            workspace_id,
            comment_id,
        ):
            return index
    raise NotFoundError(f"검토 코멘트를 찾을 수 없다: {comment_id}")


def _review_comment(comment: StoredReviewComment, *, stale: bool) -> ReviewComment:
    return ReviewComment(**comment.model_dump(exclude={"project_id", "workspace_id"}), stale=stale)
