"""Validate Git Studio actions against the confirmed status and build argv."""

import re
from pathlib import Path

from ssd_studio.errors import ConflictError, InvalidRequestError
from ssd_studio.services.git_models import GitAction, GitStatus
from ssd_studio.services.reviews import checked_git_path

PATCH = ("--no-ext-diff", "--no-textconv", "--no-color", "--no-renames", "--submodule=short")
OID = re.compile(r"(?:[a-f0-9]{40}|[a-f0-9]{64})")


def checked_url(url: str) -> str:
    if not re.fullmatch(
        r"(?:https://|ssh://(?:[\w.-]+@)?)[\w.-]+(?::\d+)?/\S+|[\w.-]+@[\w.-]+:\S+", url
    ):
        raise InvalidRequestError(
            "HTTPS 또는 SSH 저장소 주소를 입력하세요. 비밀번호를 포함할 수 없습니다."
        )
    return url


def _name(name: str) -> str:
    if not name or name.startswith("-") or re.search(r"[\s\x00-\x1f:~^?*\\\[]|@\{|\.\.", name):
        raise InvalidRequestError("이름이 올바르지 않습니다.")
    return name


_INVALID = "현재 상태 또는 선택한 대상에는 이 작업을 수행할 수 없습니다."


def _has_conflict(state: GitStatus) -> bool:
    return any(file.conflict for file in state.files)


def command(root: Path, state: GitStatus, request: GitAction) -> list[str]:
    op, target, value = request.action, request.target, request.value
    if op in ("stage", "unstage", "ours", "theirs", "discard"):
        return _file_command(state, request)
    if op in ("switch", "delete-branch", "merge", "rebase", "track", "branch", "tag", "delete-tag"):
        return _ref_command(state, request)
    if op in ("add-remote", "set-remote", "remove-remote", "fetch", "pull", "push"):
        return _remote_command(state, request)
    if op == "unstage-all" and not _has_conflict(state):
        return ["reset", "-q", "--", "."]
    if op in ("commit", "amend") and value.strip() and not _has_conflict(state):
        if op == "amend" and (not state.head or state.operation):
            raise InvalidRequestError(_INVALID)
        return ["commit", *(["--amend"] if op == "amend" else []), "-F", "-"]
    if op in ("revert", "cherry-pick") and OID.fullmatch(target) and not state.files:
        return [op, "--no-edit", target]
    if op == "reset":
        if not state.head or not OID.fullmatch(target) or value not in ("soft", "mixed", "hard"):
            raise InvalidRequestError(_INVALID)
        if state.operation or _has_conflict(state):
            raise ConflictError("진행 중인 Git 작업이나 충돌을 먼저 처리하세요.")
        return ["reset", f"--{value}", "--no-recurse-submodules", target, "--"]
    if op in ("continue", "abort") and state.operation in (
        "merge",
        "revert",
        "cherry-pick",
        "rebase",
    ):
        return [state.operation, "--" + op]
    if op == "stash" and not _has_conflict(state):
        return ["stash", "push", "--include-untracked", *(["-m", value] if value else [])]
    if op in ("apply", "pop", "drop"):
        positions = [
            i
            for i, stash in enumerate(state.stashes)
            if stash.oid == target and (not value or value == str(i))
        ]
        if len(positions) == 1:
            return ["stash", op, f"stash@{{{positions[0]}}}"]
    if op == "add-module":
        if not target or target.startswith("-") or checked_git_path(root, target).exists():
            raise InvalidRequestError(_INVALID)
        return ["submodule", "add", "--", checked_url(value), target]
    raise InvalidRequestError(_INVALID)


def _file_command(state: GitStatus, request: GitAction) -> list[str]:
    op, target = request.action, request.target
    file = next((f for f in state.files if f.path == target), None)
    if file is None or target.endswith("/"):
        raise InvalidRequestError(_INVALID)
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
    raise InvalidRequestError(_INVALID)


def _ref_command(state: GitStatus, request: GitAction) -> list[str]:
    op, target, value = request.action, request.target, request.value

    def has_ref(name: str) -> bool:
        return any(ref.name == name for ref in state.refs)

    if op in ("switch", "delete-branch"):
        if not has_ref("refs/heads/" + _name(target)) or target == state.branch:
            raise InvalidRequestError(_INVALID)
        return (
            ["switch", "--no-overwrite-ignore", "--no-guess", "--", target]
            if op == "switch"
            else ["branch", "-d", "--", target]
        )
    if op == "merge" and (
        has_ref(target)
        or (
            OID.fullmatch(target)
            and state.head
            and not state.operation
            and not _has_conflict(state)
        )
    ):
        return ["merge", "--no-overwrite-ignore", "--no-edit", "--no-autostash", "--", target]
    if (
        op == "rebase"
        and has_ref(target)
        and state.branch
        and not state.files
        and not state.operation
    ):
        return ["rebase", "--no-autostash", "--no-update-refs", target]
    if op == "track" and target.startswith("refs/remotes/") and has_ref(target):
        return ["switch", "--no-overwrite-ignore", "--track", "-c", _name(value), target]
    if op in ("branch", "tag"):
        if value and not OID.fullmatch(value):
            raise InvalidRequestError(_INVALID)
        args = ["switch", "--no-overwrite-ignore", "-c"] if op == "branch" else ["tag"]
        return [*args, _name(target), *([value] if value else [])]
    if op == "delete-tag" and has_ref("refs/tags/" + _name(target)):
        return ["tag", "-d", "--", target]
    raise InvalidRequestError(_INVALID)


def _remote_command(state: GitStatus, request: GitAction) -> list[str]:
    op, target, value = request.action, request.target, request.value
    if op == "add-remote":
        return ["remote", "add", _name(target), checked_url(value)]
    if op == "set-remote" and target in state.remotes:
        return ["remote", "set-url", _name(target), checked_url(value)]
    if op == "remove-remote" and target in state.remotes:
        return ["remote", "remove", _name(target)]
    if op in ("fetch", "pull", "push") and target in state.remotes:
        _name(target)
        if op == "fetch":
            return ["fetch", "--no-recurse-submodules", "--", target]
        if not state.branch:
            raise InvalidRequestError(_INVALID)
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
    raise InvalidRequestError(_INVALID)


def stage_changes(state: GitStatus, request: GitAction) -> tuple[list[str], bytes]:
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
    return args, data


def check_modules(state: GitStatus, request: GitAction) -> None:
    modules = [m for m in state.modules if not request.target or m.path == request.target]
    if not modules or any(m.error for m in modules):
        raise InvalidRequestError("서브모듈을 확인하세요.")
    if request.action != "sync" and any(m.dirty for m in modules):
        raise ConflictError("서브모듈 내부 변경을 먼저 커밋하거나 stash에 보관하세요.")
