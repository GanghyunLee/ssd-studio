"""Decode Git Studio's machine-readable Git output without running Git."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import NamedTuple

from ssd_studio.services.git_models import GitCommit, GitFile, GitRef, GitRepository
from ssd_studio.services.projects import mask_git_urls


@dataclass
class GitIndex:
    # Only stage zero has a single checkout target. Validate unmerged paths
    # too before allowing Git to recurse, but never list them as targets.
    links: dict[str, str] = field(default_factory=dict)
    unmerged: set[bytes] = field(default_factory=set)
    hidden: list[bytes] = field(default_factory=list)

    def module_paths(self) -> set[str]:
        return self.links.keys() | {path.decode() for path in self.unmerged}


def parse_index(data: bytes, *, flagged: bool = False) -> GitIndex:
    """Read ls-files --stage -z, optionally with the -v status prefix."""
    result = GitIndex()
    offset = 2 if flagged else 0
    for entry in data.split(b"\0"):
        if flagged and entry[:1].islower():
            result.hidden.append(entry.split(b"\t", 1)[1])
        if entry.startswith(b"160000 ", offset):
            meta, path = entry[offset:].split(b"\t", 1)
            _, oid, stage = meta.split()
            if stage == b"0":
                result.links[path.decode()] = oid.decode()
            else:
                result.unmerged.add(path)
    return result


class BranchInfo(NamedTuple):
    head: str
    branch: str
    upstream: str
    ahead: int
    behind: int


def branch_info(info: dict[str, str]) -> BranchInfo:
    head = info.get("branch.oid", "")
    branch = info.get("branch.head", "")
    ahead, behind = info.get("branch.ab", "+0 -0").split()
    return BranchInfo(
        "" if head == "(initial)" else head,
        "" if branch == "(detached)" else branch,
        info.get("branch.upstream", ""),
        int(ahead),
        abs(int(behind)),
    )


def parse_status(raw: str) -> tuple[dict[str, str], list[GitFile]]:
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


def summarize(row: GitRepository, raw: bytes, staged: bytes) -> None:
    info, files = parse_status(raw.decode())
    row.head, row.branch, row.upstream, row.ahead, row.behind = branch_info(info)
    # --ignore-submodules=all also hides staged gitlinks. Read those changes
    # from HEAD vs. index only, without opening a child's working directory.
    records = iter(staged.split(b"\0"))
    pointers = {
        path.decode()
        for meta, path in zip(records, records, strict=False)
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


def remote_urls(data: bytes) -> dict[str, list[str]]:
    result: dict[str, list[str]] = {}
    for line in data.decode(errors="replace").splitlines():
        name, tab, detail = line.partition("\t")
        if not tab:
            continue
        url, _, mode = detail.rpartition(" ")
        masked = mask_git_urls(url.split("?", 1)[0].split("#", 1)[0])
        result.setdefault(name, []).append(f"{mode} {masked}")
    return result


def parse_refs(refs: bytes, branch: str) -> tuple[list[GitRef], str, str]:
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
    return ref_list, upstream_remote, upstream_branch


def parse_stashes(stashes: bytes) -> list[GitRef]:
    result: list[GitRef] = []
    for line in stashes.decode(errors="replace").split("\n"):
        if line:
            oid, _, name = line.partition("\0")
            result.append(GitRef(oid=oid, name=name))
    return result


def parse_history(raw: bytes, limit: int, head: str) -> tuple[list[GitCommit], bool]:
    commits: list[GitCommit] = []
    # Topological order puts every child before its parents, even across merge lanes.
    reachable = {head} if head else set()
    parts = iter(raw.decode(errors="replace").removesuffix("\0").split("\0"))
    for oid, parents, author, date, subject in zip(parts, parts, parts, parts, parts, strict=False):
        if len(commits) == limit:
            return commits, True
        parent_oids = parents.split()
        from_head = oid in reachable
        if from_head:
            reachable.update(parent_oids)
        commits.append(
            GitCommit(
                oid=oid,
                parents=parent_oids,
                reachable_from_head=from_head,
                author=author,
                date=date,
                subject=subject,
            )
        )
    return commits, False


def checkout_tree(raw: bytes) -> tuple[set[Path], set[Path]]:
    """Return all incoming paths and the gitlinks in ls-tree -r -z output."""
    paths: set[Path] = set()
    links: set[Path] = set()
    for entry in raw.split(b"\0"):
        if entry:
            meta, name = entry.split(b"\t", 1)
            path = Path(os.fsdecode(name))
            paths.add(path)
            if meta.startswith(b"160000 "):
                links.add(path)
    return paths, links


def path_set(raw: bytes) -> set[Path]:
    return {Path(os.fsdecode(p)) for p in raw.split(b"\0") if p}
