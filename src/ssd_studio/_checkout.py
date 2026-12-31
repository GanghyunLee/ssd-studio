"""Small, interruptible filesystem probes for worktree discovery and verification."""

from __future__ import annotations

import json
import os
import re
import stat
import sys
import time
from pathlib import Path

PROBE_ARG = "--studio-checkout-probe"


def normalize_path(path: str | os.PathLike[str]) -> str:
    """비교·해시용 정규형. Windows에서는 대소문자와 구분자를 통일한다."""
    return os.path.normcase(os.path.normpath(os.path.abspath(path)))


def project_kind(path: Path, check_git: bool = True) -> str:
    if not path.is_dir():
        return "missing"
    if check_git and any((p / ".git").exists() for p in (path, *path.parents)):
        return "git"
    return "plain"


def read_git_marker(file: Path, *, limit: int = 65_536) -> tuple[os.stat_result, bytes] | None:
    before = file.lstat()
    if not stat.S_ISREG(before.st_mode):
        return None
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    fd = os.open(file, flags)
    try:
        opened = os.fstat(fd)
        if not stat.S_ISREG(opened.st_mode) or not os.path.samestat(before, opened):
            return None
        return opened, os.read(fd, limit + 1)
    finally:
        os.close(fd)


def _checkout_available(path: str, root: str, common: Path) -> bool:
    """Check both Git links without invoking Git inside a potentially replaced checkout."""

    observed: dict[Path, os.stat_result] = {}

    def linked_path(file: Path, expected: Path, *, admin_link: bool = False) -> Path | None:
        prefix = b"gitdir: " if admin_link else b""
        marker = read_git_marker(file)
        if marker is None:
            return None
        observed[file], raw = marker
        if len(raw) > 65_536 or not raw.startswith(prefix):
            return None
        link = os.fsdecode(raw[len(prefix) :].rstrip(b"\r\n"))
        if not link:
            return None
        candidate = file.parent / link
        normalized = Path(normalize_path(candidate))
        if (normalized.parent if admin_link else normalized) != expected:
            return None
        # Resolve the original components to catch ".." crossing a symlink.
        return normalized if candidate.resolve(strict=True) == normalized else None

    try:
        common = common.resolve(strict=True)
        marker = Path(root) / ".git"
        admin = linked_path(marker, common / "worktrees", admin_link=True)
        if admin is None or linked_path(admin / "commondir", common) is None:
            return False
        # The backlink must name the registered root, even if that root was replaced
        # with a symlink or junction to a different, valid worktree.
        if linked_path(admin / "gitdir", Path(normalize_path(marker))) is None:
            return False
        checkout = Path(path)
        if not checkout.is_dir():
            return False
        if not checkout.is_relative_to(root) or checkout.resolve(strict=True) != checkout:
            return False
        # Git discovers the nearest repository, which may now be nested inside the checkout.
        directory = checkout
        while directory != Path(root):
            try:
                (directory / ".git").lstat()
            except FileNotFoundError:
                pass
            else:
                return False
            if (
                (directory / "HEAD").is_file()
                and (directory / "objects").is_dir()
                and (directory / "refs").is_dir()
            ):
                return False
            directory = directory.parent
        # Check the marker last so a replacement during the backlink reads is detected.
        for file, opened in reversed(observed.items()):
            current = file.lstat()
            if (
                not os.path.samestat(opened, current)
                or current.st_size != opened.st_size
                or current.st_mtime_ns != opened.st_mtime_ns
            ):
                return False
        return True
    except (OSError, ValueError, RuntimeError):
        return False


def probe_workspace_path(worktree_path: str, prefix: str) -> tuple[str, int]:
    """하위 디렉터리를 프로젝트로 등록했으면 각 worktree에서도 같은 하위 디렉터리를 쓴다."""
    candidate = os.path.normpath(os.path.join(worktree_path, prefix))
    # The performance counter is system-wide, including on Windows (Python 3.12+).
    # Stamp at the probe, after subprocess startup and executor queueing.
    revision = time.perf_counter_ns() // 1000
    return (candidate if os.path.isdir(candidate) else worktree_path), revision


def removal_lock(root: Path) -> Path:
    return root.with_name(f".{root.name}.ssd-studio-removing")


def _containing_worktree(root: Path) -> str:
    # A removed gitlink hides the superproject from rev-parse, but removing
    # its linked checkout would still delete this directory.
    containing = ""
    for parent in root.parents:
        try:
            marker = read_git_marker(parent / ".git")
        except FileNotFoundError:
            continue
        if marker is None or not marker[1].startswith(b"gitdir: "):
            continue
        admin = parent / os.fsdecode(marker[1][8:].rstrip(b"\r\n"))
        if not (admin / "commondir").is_file():
            continue
        path = normalize_path(parent)
        if not _checkout_available(path, path, Path(normalize_path(admin)).parent.parent):
            raise ValueError("Invalid containing worktree")
        containing = str(parent)
        break
    # Removal takes this lock before deleting .git. Check it after the probe
    # so a missing marker cannot conceal a removal that just started.
    if any(p.name and removal_lock(p).exists() for p in (root, *root.parents)):
        return "removing"
    return containing


def _git_head(path: Path) -> bool:
    if path.is_symlink():
        return os.fsencode(os.readlink(path)).startswith(b"refs/")
    marker = read_git_marker(path)
    if marker is None:
        raise ValueError("HEAD changed during inspection")
    return bool(
        re.fullmatch(
            rb"(?:ref:\s*refs/[^\r\n]+|[0-9a-fA-F]{40}(?:[0-9a-fA-F]{24})?)",
            marker[1].rstrip(),
        )
    )


def _canonical_marker(path: Path) -> Path | None:
    # Ask the filesystem whether Git's exact spelling works on this volume.
    try:
        mode = path.lstat().st_mode
    except FileNotFoundError:
        return None
    return path if stat.S_ISREG(mode) or stat.S_ISLNK(mode) else None


def _packed_recovery(path: Path, known_store: bool) -> bool:
    # Standalone packed-refs files can be ordinary fixtures. Scan records
    # with bounded reads, including those past the marker size limit.
    before = path.lstat()
    if stat.S_ISLNK(before.st_mode):
        # A legacy loose symref is relative to the Git directory. If the
        # same spelling could reach local storage, preserve the ambiguous link.
        return known_store or not (
            any(parent.name.lower() == "refs" for parent in path.parents)
            and re.fullmatch(r"refs/(?:heads|remotes|tags)/(?:[\w-]+/)*[\w-]+", os.readlink(path))
            and not (path.parent / "refs").exists()
        )
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(path, flags), "rb") as stream:
        opened = os.fstat(stream.fileno())
        if not stat.S_ISREG(opened.st_mode) or not os.path.samestat(before, opened):
            raise ValueError("packed-refs changed during inspection")
        start = True
        while line := stream.readline(65_536):
            first, start = start, line.endswith(b"\n")
            if not first:
                continue
            if known_store and line.startswith(b"# pack-refs with:"):
                return True
            record = re.match(rb"[0-9a-fA-F]{40}(?:[0-9a-fA-F]{24})? (refs/\S+)", line)
            if record and (known_store or record[1].startswith(b"refs/ssd-studio/reset-recovery/")):
                return True
    return False


def _stored_refs(directory: Path, *, known_store: bool = True) -> bool:
    # The names packed-refs and reftable are legal loose ref components.
    # Recognize storage even when HEAD and the loose refs directory are gone.
    packed = _canonical_marker(directory / "packed-refs")
    if packed and _packed_recovery(packed, known_store):
        return True
    tables = directory / "reftable"
    if tables.is_symlink() or tables.is_junction():
        return True
    if not tables.is_dir():
        return False
    listing = _canonical_marker(tables / "tables.list")
    return listing is not None and not _git_head(listing)


def _common_ref(path: Path) -> bool:
    # Only loose refs are ambiguous. A hex value can also name an actual
    # relative common directory, even for a separate gitdir under refs/.
    marker = read_git_marker(path)
    if not marker:
        return False
    value = marker[1].rstrip(b"\r\n")
    if not re.fullmatch(rb"(?:ref:\s*refs/[^\r\n]+|[0-9a-fA-F]{40}(?:[0-9a-fA-F]{24})?)", value):
        return False
    # <OID>/objects/topic and <OID>/refs/topic can both be branch names.
    # Check for storage and recovery data even if objects was moved aside.
    store = path.parent / os.fsdecode(value)
    return not store.is_dir() or not (
        (store / "objects/pack").is_dir()
        or (store / "objects/info").is_dir()
        or _stored_refs(store)
        or (store / "refs/ssd-studio/reset-recovery").exists()
    )


def _ref_candidate(path: Path) -> bool:
    if path.is_dir():
        # Merge backups are files. Index scratch directories and hard reset
        # recovery directories must survive even when their gitdir is damaged.
        return not re.fullmatch(
            r"ssd-git-[a-z0-9_]{8}|ssd-reset-recovery-[0-9a-f]{32}", path.name.lower()
        )
    return path.is_file() and _git_head(path)


def _nested_backup(
    root: Path,
    *,
    metadata: bool,
    stores: list[str] | None = None,
    boundaries: tuple[Path, ...] = (),
) -> str:
    pending = [root]
    while pending:
        directory = pending.pop()
        if directory.is_symlink() or directory.is_junction():
            continue
        # Identify separate gitdirs inside the removal boundary without following
        # arbitrary gitfile pointers outside it. Refs and module names aren't backups.
        candidates: list[str] = []
        head: Path | None = None
        common: Path | None = None
        backlink: Path | None = None
        objects = refs = linked_objects = packed = False
        with os.scandir(directory) as entries:
            for entry in entries:
                name = entry.name.lower()
                if name == "head":
                    head = _canonical_marker(directory / "HEAD")
                elif name == "objects":
                    linked_objects |= entry.is_symlink()
                    objects |= entry.is_dir(follow_symlinks=False) or linked_objects
                elif name == "refs":
                    refs |= entry.is_dir(follow_symlinks=False) or entry.is_symlink()
                elif name in ("packed-refs", "reftable"):
                    packed = True
                elif name == "commondir":
                    common = _canonical_marker(directory / "commondir")
                elif name == "gitdir":
                    backlink = _canonical_marker(directory / "gitdir")
                elif name.startswith(("ssd-merge-", "ssd-reset-", "ssd-git-")):
                    candidates.append(entry.path)
                if entry.is_dir(follow_symlinks=False):
                    pending.append(Path(entry.path))
        # A damaged common store can still have a real backup in its gitdir.
        # Only discard the marker when the other candidates are loose refs too.
        if (
            (common or candidates)
            and any(parent.name.lower() == "refs" for parent in directory.parents)
            and (not common or _common_ref(common))
            and (not backlink or _git_head(backlink))
            and all(_ref_candidate(Path(p)) for p in candidates)
        ):
            common = None
            candidates.clear()
        backup = candidates[0] if candidates else None
        # Even refs, logs and object storage can contain a separate repository.
        # HEAD and objects alone also occur in ordinary data or as ref names.
        if backup and (
            (metadata and directory == root)
            or directory.name.lower() == ".git"
            or (objects and refs)
            or common
        ):
            return backup
        # A damaged common store may have neither HEAD nor objects. The
        # recovery namespace still needs protection even if Git can't open it.
        store = common or linked_objects or (objects and refs)
        if not store or not head or not _git_head(head):
            # Without a usable HEAD we cannot safely query packed refs.
            if (refs and (directory / "refs/ssd-studio/reset-recovery").exists()) or (
                packed and _stored_refs(directory, known_store=bool(store))
            ):
                return f"{directory} (refs/ssd-studio/reset-recovery/)"
            continue
        if backup:
            return backup
        if common:
            # A shared store need not have a HEAD of its own. Query it through
            # this worktree only when the store is also slated for removal.
            link = read_git_marker(common)
            if not link or not link[1].strip() or len(link[1]) > 65_536:
                raise ValueError("Invalid commondir")
            shared = (directory / os.fsdecode(link[1].rstrip(b"\r\n"))).resolve(strict=True)
            if not any(shared.is_relative_to(boundary) for boundary in boundaries):
                continue
        if stores is not None:
            stores.append(str(directory))
    return ""


def _worktree_admin(common: Path, root: Path) -> tuple[Path, os.stat_result]:
    # Even a missing checkout can have recovery data in its admin directory.
    expected = normalize_path(root / ".git")
    matched = None
    for admin in (common / "worktrees").iterdir():
        if admin.is_symlink() or admin.is_junction() or not admin.is_dir():
            continue
        try:
            marker = read_git_marker(admin / "gitdir")
        except FileNotFoundError:
            continue
        if marker is None or len(marker[1]) > 65_536:
            continue
        target = os.fsdecode(marker[1].rstrip(b"\r\n"))
        if not target or normalize_path(admin / target) != expected:
            continue
        if matched is not None:
            raise ValueError("Duplicate worktree registration")
        matched = (admin, marker[0])
    if matched is None:
        raise ValueError("Missing worktree registration")
    return matched


def _registration(admin: Path, backlink: os.stat_result, root: Path) -> str:
    identity = [str(admin), backlink.st_dev, backlink.st_ino, backlink.st_mtime_ns]
    for path in (root, root / ".git"):
        try:
            info = path.lstat()
        except FileNotFoundError:
            continue
        identity.extend((info.st_dev, info.st_ino))
    return json.dumps(identity)


def _worktree_backup(
    common: Path, root: Path, expected: str = "", stores: list[str] | None = None
) -> str:
    admin, before = _worktree_admin(common, root)
    registration = _registration(admin, before, root)
    if expected and registration != expected:
        raise ValueError("Worktree registration changed")
    boundaries = (admin.resolve(), root.resolve())
    backup = _nested_backup(admin, metadata=True, stores=stores, boundaries=boundaries)
    if not backup and root.is_dir():
        backup = _nested_backup(root, metadata=False, stores=stores, boundaries=boundaries)
    current, after = _worktree_admin(common, root)
    if _registration(current, after, root) != registration:
        raise ValueError("Worktree registration changed")
    return backup


def main() -> None:
    action, *args = json.loads(sys.stdin.buffer.readline())
    revision = 0
    if action in ("project", "directory"):
        result = project_kind(Path(args[0]), check_git=action == "project")
    elif action == "path":
        result, revision = probe_workspace_path(*args)
    elif action == "containing":
        result = _containing_worktree(Path(args[0]))
    elif action == "aliases":
        result = json.dumps([os.path.realpath(path) for path in args])
    elif action == "admin":
        root = Path(args[1])
        result = _registration(*_worktree_admin(Path(args[0]), root), root)
    elif action == "backups":
        stores: list[str] = []
        result = _worktree_backup(Path(args[0]), Path(args[1]), args[2], stores)
        if len(args) > 3:
            result = json.dumps([result, stores])
    elif action == "links":
        result = "ok" if _checkout_available(args[0], args[1], Path(args[2])) else "missing"
    else:
        raise ValueError(action)
    sys.stdout.buffer.write(json.dumps([result, revision]).encode("ascii"))


if __name__ == "__main__":
    main()
