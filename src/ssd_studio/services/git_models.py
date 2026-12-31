"""Git Studio request validation and response models."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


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
    reachable_from_head: bool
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
