from __future__ import annotations

import asyncio
import hashlib
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from ssd_studio.errors import ConflictError, InvalidRequestError, NotFoundError, UnavailableError
from ssd_studio.models import Artifact
from ssd_studio.services import create_services
from ssd_studio.services import projects as projects_module
from ssd_studio.services._proc import ProtectedEnv
from ssd_studio.services.events import EventBus
from ssd_studio.services.projects import (
    GitError,
    ProjectService,
    WorktreeRemoval,
    _remove_empty_dir,
    normalize_path,
    parse_worktree_porcelain,
    workspace_id_for,
)
from ssd_studio.services.state import StateStore


async def test_stalled_probe_exit_does_not_hold_slots(
    projects: ProjectService, monkeypatch
) -> None:
    release = asyncio.Event()
    started = asyncio.Event()

    class Worker:
        returncode = None
        killed = False

        async def communicate(self, data):
            started.set()
            await release.wait()

        def kill(self):
            self.killed = True

        async def wait(self):
            await release.wait()
            return 1

    worker = Worker()

    async def spawn(*args, **kwargs):
        return worker

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    task = asyncio.create_task(projects._checkout_io("project", "."))
    try:
        await asyncio.wait_for(started.wait(), 2)
        task.cancel()
        done, _ = await asyncio.wait({task}, timeout=3)
        assert task in done and task.cancelled() and worker.killed
        assert len(projects._reaping) == 1
    finally:
        release.set()
        await asyncio.gather(task, *projects._reaping, return_exceptions=True)
    assert not projects._reaping


@pytest.fixture
def projects(state: StateStore, events: EventBus, git: str) -> ProjectService:
    return ProjectService(state, events, git=git)


def test_workspace_id_is_sha1_of_normalized_path(tmp_path: Path) -> None:
    expected = hashlib.sha1(normalize_path(tmp_path).encode("utf-8")).hexdigest()[:12]
    assert workspace_id_for(tmp_path) == expected
    assert workspace_id_for(str(tmp_path) + os.sep) == expected


async def test_register_plain_directory(projects: ProjectService, tmp_path: Path) -> None:
    folder = tmp_path / "plain"
    folder.mkdir()
    project = projects.register(str(folder))
    assert project.name == "plain"
    assert project.exists and not project.is_git
    workspaces = await projects.workspaces(project.id)
    assert len(workspaces) == 1
    root = workspaces[0]
    assert root.kind == "root" and root.is_main and root.branch is None
    assert root.id == workspace_id_for(folder)
    assert Path(root.path) == folder


def test_register_dedupes_and_validates(projects: ProjectService, tmp_path: Path) -> None:
    folder = tmp_path / "Plain"
    folder.mkdir()
    first = projects.register(str(folder), name="첫 이름")
    variant = str(folder) + os.sep
    if os.name == "nt":
        variant = variant.lower()
    assert projects.register(variant).id == first.id
    assert len(projects.list()) == 1
    with pytest.raises(InvalidRequestError):
        projects.register(str(tmp_path / "missing"))
    with pytest.raises(InvalidRequestError):
        projects.register("relative/path")
    with pytest.raises(InvalidRequestError):
        projects.register(str(folder.parent), name="bad\nname")


def test_rename_and_unregister_keep_files(
    projects: ProjectService, state: StateStore, tmp_path: Path
) -> None:
    folder = tmp_path / "keep"
    folder.mkdir()
    (folder / "file.txt").write_text("data", encoding="utf-8")
    project = projects.register(str(folder))
    assert projects.rename(project.id, "  새 이름 ").name == "새 이름"
    state.update(
        lambda s: s.artifacts.append(
            Artifact(id="a", project_id=project.id, name="a", path="x", environment_id="cmd")
        )
    )
    projects.unregister(project.id)
    assert projects.list() == []
    assert state.snapshot().artifacts == []
    assert (folder / "file.txt").read_text(encoding="utf-8") == "data"
    with pytest.raises(NotFoundError):
        projects.rename(project.id, "x")
    with pytest.raises(NotFoundError):
        projects.unregister(project.id)


def test_missing_directory_is_reported(projects: ProjectService, tmp_path: Path) -> None:
    folder = tmp_path / "gone"
    folder.mkdir()
    project = projects.register(str(folder))
    folder.rmdir()
    assert projects.get(project.id).exists is False


async def test_git_repository_workspaces(projects: ProjectService, repo: Path) -> None:
    project = projects.register(str(repo))
    assert project.is_git
    [root] = await projects.workspaces(project.id)
    assert root.kind == "root" and root.is_main
    assert root.branch == "main"
    assert root.head is not None and len(root.head) >= 40
    assert root.id == workspace_id_for(repo)


async def test_add_and_remove_worktree(
    projects: ProjectService, events: EventBus, repo: Path
) -> None:
    project = projects.register(str(repo))
    with events.subscribe() as sub:
        created = await projects.add_worktree(project.id, "feature/x", new_branch=True)
        assert (await anext(sub))["type"] == "projects_changed"
    expected = repo.parent / "repo-worktrees" / "feature-x"
    assert Path(created.path) == expected and expected.is_dir()
    assert created.kind == "worktree" and not created.is_main
    assert created.branch == "feature/x"
    assert created.id == workspace_id_for(expected)

    listed = await projects.workspaces(project.id)
    assert [w.kind for w in listed] == ["root", "worktree"]

    _, resolved = await projects.resolve_workspace(created.id)
    assert resolved == created

    removal = await projects.remove_worktree(project.id, created.id)
    assert removal == WorktreeRemoval(removed=True, already_removed=False, leftover_path=None)
    assert not expected.exists()
    assert len(await projects.workspaces(project.id)) == 1


async def test_cancelled_checkout_reads_release_slots(
    projects: ProjectService, repo: Path, monkeypatch
) -> None:
    spawn = asyncio.create_subprocess_exec
    workers: asyncio.Queue[asyncio.subprocess.Process] = asyncio.Queue()

    async def blocked(*args, **kwargs):
        child = await spawn(sys.executable, "-I", "-c", "import time; time.sleep(30)", **kwargs)
        workers.put_nowait(child)
        return child

    with monkeypatch.context() as patch:
        patch.setattr(asyncio, "create_subprocess_exec", blocked)
        probes = [
            asyncio.create_task(projects._checkout_io("project", str(repo))) for _ in range(2)
        ]
        try:
            processes = [await asyncio.wait_for(workers.get(), 5) for _ in probes]
            assert projects._checkout_slots.locked()
        finally:
            for task in probes:
                task.cancel()
            await asyncio.gather(*probes, return_exceptions=True)
        assert all(child.returncode is not None for child in processes)
    assert await asyncio.wait_for(projects._checkout_io("project", str(repo)), 5) == "git"


async def test_checkout_verification_with_reftable(
    projects: ProjectService, tmp_path: Path, git: str, run_git
) -> None:
    repo = tmp_path / "reftable"
    repo.mkdir()
    init = await asyncio.to_thread(
        subprocess.run,
        [git, "init", "-b", "main", "--ref-format=reftable"],
        cwd=repo,
        capture_output=True,
    )
    if init.returncode and b"unknown option" in init.stderr:
        pytest.skip("Git does not support reftable")
    assert init.returncode == 0, init.stderr
    run_git(repo, "-c", "commit.gpgsign=false", "commit", "--allow-empty", "-m", "init")
    project = projects.register(str(repo))
    created = await projects.add_worktree(project.id, "feature", True)
    _, current = await projects.workspaces(project.id, verify_checkout=created.id)
    assert current.branch == "feature" and current.checkout_available is True


@pytest.mark.parametrize("detached", [True, False])
async def test_checkout_verification_rejects_stale_branch_or_head(
    projects: ProjectService, repo: Path, run_git, monkeypatch, detached: bool
) -> None:
    project = projects.register(str(repo))
    created = await projects.add_worktree(project.id, "before", True)
    path = Path(created.path)
    if detached:
        run_git(path, "checkout", "--detach")
    check = projects._checkout_io

    async def change_checkout(*args):
        if args[0] != "links":
            return await check(*args)
        if detached:
            run_git(path, "-c", "commit.gpgsign=false", "commit", "--allow-empty", "-m", "move")
        else:
            run_git(path, "checkout", "-b", "after")
        return await check(*args)

    with monkeypatch.context() as patch:
        patch.setattr(projects, "_checkout_io", change_checkout)
        with pytest.raises(ConflictError, match="HEAD"):
            await projects.workspaces(project.id, verify_checkout=created.id)
    _, current = await projects.workspaces(project.id, verify_checkout=created.id)
    assert current.checkout_available is True
    if detached:
        assert current.branch is None and current.head and current.head != created.head
    else:
        assert current.branch == "after"


async def test_add_worktree_options_and_errors(
    projects: ProjectService, repo: Path, tmp_path: Path, run_git
) -> None:
    project = projects.register(str(repo))
    run_git(repo, "branch", "existing")
    target = tmp_path / "custom place"
    workspace = await projects.add_worktree(project.id, "existing", False, path=str(target))
    assert Path(workspace.path) == target and workspace.branch == "existing"

    based = await projects.add_worktree(project.id, "from-base", True, base="main")
    assert based.branch == "from-base"

    with pytest.raises(ConflictError):  # 이미 있는 경로
        await projects.add_worktree(project.id, "other", True, path=str(target))
    with pytest.raises(InvalidRequestError):
        await projects.add_worktree(project.id, "bad..name", True)
    with pytest.raises(InvalidRequestError):
        await projects.add_worktree(project.id, "-x", True)
    with pytest.raises(InvalidRequestError):
        await projects.add_worktree(project.id, "y", False, base="main")
    with pytest.raises(InvalidRequestError):
        await projects.add_worktree(project.id, "y", True, path="relative")
    with pytest.raises(GitError) as error:  # 이미 다른 worktree에 체크아웃된 브랜치
        await projects.add_worktree(project.id, "existing", False)
    assert "existing" in error.value.message


def _write_untracked(directory: str) -> None:
    Path(directory, "untracked.txt").write_text("x", encoding="utf-8")


def _exists(path: str) -> bool:
    return Path(path).exists()


def _hold_directory(path: str) -> subprocess.Popen[bytes]:
    """작업 디렉터리를 `path`로 둔 자식 프로세스. Windows에서는 그동안 폴더를 지울 수 없다."""
    return subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)"],
        cwd=path,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def _release(process: subprocess.Popen[bytes]) -> None:
    process.kill()
    process.wait(timeout=10)


def _is_empty_dir(path: str) -> bool:
    return Path(path).is_dir() and not any(Path(path).iterdir())


async def test_remove_worktree_while_a_process_uses_the_folder(
    projects: ProjectService, events: EventBus, repo: Path
) -> None:
    project = projects.register(str(repo))
    [root] = await projects.workspaces(project.id)
    busy = await projects.add_worktree(project.id, "busy", True)
    holder = _hold_directory(busy.path)
    try:
        with events.subscribe() as sub:
            removal = await projects.remove_worktree(project.id, busy.id)
            assert await anext(sub) == {"type": "projects_changed", "project_id": project.id}
        assert removal.removed and not removal.already_removed
        assert [w.id for w in await projects.workspaces(project.id)] == [root.id]
        if sys.platform == "win32":
            # git은 파일과 등록을 지우고 폴더 삭제에서 실패한다. 빈 폴더가 남았다고 알린다.
            assert removal.leftover_path is not None
            assert normalize_path(removal.leftover_path) == normalize_path(busy.path)
            assert _is_empty_dir(busy.path)
            again = await projects.remove_worktree(project.id, busy.id, force=True)
            assert again.already_removed and again.leftover_path == removal.leftover_path
        else:
            assert removal.leftover_path is None  # POSIX는 쓰는 중인 폴더도 지울 수 있다.
    finally:
        _release(holder)
    # 폴더를 놓은 뒤 다시 요청하면 남은 빈 폴더를 지운다.
    final = await projects.remove_worktree(project.id, busy.id)
    assert final == WorktreeRemoval(removed=True, already_removed=True, leftover_path=None)
    assert not _exists(busy.path)


def test_leftover_cleanup_never_deletes_files(tmp_path: Path) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    assert _remove_empty_dir(str(empty)) is None and not empty.exists()
    kept = tmp_path / "full" / "sub" / "keep.txt"
    kept.parent.mkdir(parents=True)
    kept.write_text("x", encoding="utf-8")
    full = str(tmp_path / "full")
    assert _remove_empty_dir(full) == full
    assert kept.exists()
    assert _remove_empty_dir(str(tmp_path / "missing")) is None


async def test_remove_worktree_rules(
    projects: ProjectService, events: EventBus, repo: Path, run_git
) -> None:
    project = projects.register(str(repo))
    [root] = await projects.workspaces(project.id)
    with pytest.raises(ConflictError):
        await projects.remove_worktree(project.id, root.id)
    with pytest.raises(NotFoundError):
        await projects.remove_worktree(project.id, "nope")

    dirty = await projects.add_worktree(project.id, "dirty", True)
    _write_untracked(dirty.path)
    with events.subscribe() as sub:
        with pytest.raises(GitError):
            await projects.remove_worktree(project.id, dirty.id)
        with pytest.raises(TimeoutError):  # 아무것도 바뀌지 않았으므로 이벤트도 없다.
            await asyncio.wait_for(anext(sub), 0.1)
    await projects.remove_worktree(project.id, dirty.id, force=True)
    assert not _exists(dirty.path)

    locked = await projects.add_worktree(project.id, "locked", True)
    run_git(repo, "worktree", "lock", locked.path)
    [_, listed] = await projects.workspaces(project.id, verify_checkout=locked.id)
    assert listed.locked
    assert listed.checkout_available is True
    shutil.rmtree(locked.path)
    [_, missing] = await projects.workspaces(project.id, verify_checkout=locked.id)
    assert missing.locked and not missing.prunable
    assert missing.checkout_available is False
    await asyncio.to_thread(Path(locked.path).mkdir)
    [_, replaced] = await projects.workspaces(project.id, verify_checkout=locked.id)
    assert replaced.checkout_available is False
    sibling = await projects.add_worktree(project.id, "sibling", True)
    marker = Path(locked.path) / ".git"
    await asyncio.to_thread(shutil.copyfile, Path(sibling.path) / ".git", marker)
    entries = await projects.workspaces(project.id, verify_checkout=locked.id)
    assert next(ws for ws in entries if ws.id == locked.id).checkout_available is False
    run_git(repo, "worktree", "unlock", locked.path)
    entries = await projects.workspaces(project.id, verify_checkout=locked.id)
    assert next(ws for ws in entries if ws.id == locked.id).checkout_available is False
    assert next(ws for ws in entries if ws.id == sibling.id).checkout_available is None
    entries = await projects.workspaces(project.id, verify_checkout=sibling.id)
    assert next(ws for ws in entries if ws.id == sibling.id).checkout_available is True
    await asyncio.to_thread(marker.unlink)
    await projects.remove_worktree(project.id, sibling.id)
    await asyncio.to_thread(Path(locked.path).rmdir)
    [_, stale] = await projects.workspaces(project.id)
    assert stale.prunable
    await projects.remove_worktree(project.id, stale.id, force=True)
    assert len(await projects.workspaces(project.id)) == 1


async def test_registered_linked_worktree_lists_whole_repo(
    projects: ProjectService, repo: Path
) -> None:
    main_project = projects.register(str(repo))
    linked = await projects.add_worktree(main_project.id, "linked", True)
    project = projects.register(linked.path)
    assert project.is_git and project.id != main_project.id
    workspaces = await projects.workspaces(project.id)
    assert [(w.kind, w.is_main) for w in workspaces] == [("root", True), ("worktree", False)]
    assert Path(workspaces[0].path) == repo


async def test_registered_subdirectory_maps_into_worktrees(
    projects: ProjectService, repo: Path
) -> None:
    project = projects.register(str(repo / "sub" / "dir"))
    assert project.is_git and project.name == "dir"
    created = await projects.add_worktree(project.id, "sub-branch", True)
    assert Path(created.path) == repo.parent / "repo-worktrees" / "sub-branch" / "sub" / "dir"
    [root, _] = await projects.workspaces(project.id)
    assert Path(root.path) == repo / "sub" / "dir"


async def test_discovery_and_verification_skip_known_sibling_probes(
    projects: ProjectService, repo: Path, monkeypatch, run_git
) -> None:
    project = projects.register(str(repo / "sub" / "dir"))
    first = await projects.add_worktree(project.id, "first", True)
    second = repo.parent / "second"
    run_git(repo, "worktree", "add", "-b", "second", str(second))
    probe = projects_module.probe_workspace_path
    event_loop = threading.get_ident()

    def check_probe(root: str, prefix: str) -> tuple[str, int]:
        assert threading.get_ident() != event_loop
        assert Path(root) == second
        return probe(root, prefix)

    with monkeypatch.context() as patch:
        patch.setattr(projects_module, "probe_workspace_path", check_probe)
        entries = await projects.workspaces(project.id, discovery=True)
        sibling = next(ws for ws in entries if ws.id == first.id)
        assert sibling.path_revision == first.path_revision > 0
        assert sibling.checkout_root_id == first.checkout_root_id
        target = next(ws for ws in entries if ws.branch == "second")
        third = repo.parent / "third"
        run_git(repo, "worktree", "add", "-b", "third", str(third))
        discovered = await projects.workspaces(project.id, discover_checkout=target.id)
        assert next(ws for ws in discovered if ws.branch == "third").path_revision == 0
        assert (
            next(ws for ws in discovered if ws.id == target.id).path_revision > target.path_revision
        )
        verified = await projects.workspaces(project.id, verify_checkout=target.id)
        assert next(ws for ws in verified if ws.id == target.id).checkout_available is True
        provisional = next(ws for ws in verified if ws.branch == "third")
        assert provisional.checkout_root_id == provisional.id and provisional.path_revision == 0
        reviewed, _, _ = await projects.review_workspace(
            project.id, target.id, require_project_directory=True
        )
        assert reviewed.id == target.id
        assert (await projects.resolve_workspace(target.id))[1].id == target.id
        selected = await projects.find_workspace(project.id, target.id)
        assert selected and selected.id == target.id
        assert selected.path_revision > target.path_revision
        assert await projects.find_workspace(project.id, "unknown") is None
        assert await projects.find_workspace(project.id, workspace_id_for(second)) is None
        found = await projects.worktree_by_root(project.id, second)
        assert found and found.id == target.id and found.path_revision > target.path_revision
    listed = next(ws for ws in await projects.workspaces(project.id) if ws.branch == "third")
    assert listed.checkout_root_id == provisional.id and listed.path_revision > 0
    assert Path(listed.path) == third / "sub" / "dir"


@pytest.mark.parametrize("bare", [False, True])
async def test_checkout_rejects_new_nested_repository(
    projects: ProjectService, repo: Path, run_git, bare: bool
) -> None:
    project = projects.register(str(repo / "sub" / "dir"))
    target = await projects.add_worktree(project.id, "nested", True)
    run_git(Path(target.path).parent, "init", "-q", *(["--bare"] if bare else []))
    _, listed = await projects.workspaces(project.id, verify_checkout=target.id)
    assert listed.checkout_available is False


async def test_skill_workspace_cannot_fall_back_to_checkout_root(
    projects: ProjectService, repo: Path
) -> None:
    directory = repo / "untracked"
    await asyncio.to_thread(directory.mkdir)
    project = projects.register(str(directory))
    created = await projects.add_worktree(project.id, "missing-subdir", True)
    with pytest.raises(NotFoundError):
        await projects.review_workspace(project.id, created.id, require_project_directory=True)


async def test_without_git_projects_still_work(
    state: StateStore, events: EventBus, repo: Path
) -> None:
    projects = ProjectService(state, events, git=None)
    project = projects.register(str(repo))
    assert not project.is_git
    [root] = await projects.workspaces(project.id)
    assert root.kind == "root"
    with pytest.raises(UnavailableError):
        await projects.add_worktree(project.id, "x", True)


async def test_git_listing_failure_is_an_error_not_root_only(
    projects: ProjectService, repo: Path, tmp_path: Path
) -> None:
    # 루트만 돌려주면 클라이언트가 다른 Workspace를 "제거됨"으로 보고 에이전트 Run을 정리한다.
    good = projects.register(str(repo))
    broken_dir = tmp_path / "broken"
    broken_dir.mkdir()
    (broken_dir / ".git").write_text("gitdir: ../missing-gitdir\n", encoding="utf-8")
    broken = projects.register(str(broken_dir))
    assert broken.is_git
    with pytest.raises(UnavailableError) as error:
        await projects.workspaces(broken.id)
    assert error.value.status == 503
    assert "not a git repository" in error.value.message  # git stderr를 담는다
    # 다른 프로젝트의 실패가 Workspace 조회를 막지 않는다. 못 찾으면 "없음"으로 단정하지 않는다.
    [root] = await projects.workspaces(good.id)
    assert (await projects.resolve_workspace(root.id))[1] == root
    with pytest.raises(UnavailableError):
        await projects.resolve_workspace("unknown")


async def test_git_children_do_not_inherit_protected_env(
    state: StateStore, events: EventBus, git: str, repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 저장소 hook·alias 같은 git 자식도 Provider 키를 보지 못해야 한다.
    monkeypatch.setenv("SSD_TEST_SECRET", "secret-value-123")
    monkeypatch.setenv("SSD_TEST_VISIBLE", "visible-value-456")
    protected = ProtectedEnv()
    protected.set(["SSD_TEST_SECRET"])
    projects = ProjectService(state, events, git=git, protected_env=protected)
    result = await projects._run_git(str(repo), "-c", "alias.dump=!env", "dump")
    output = result.stdout.decode("utf-8", "replace")
    assert result.returncode == 0, result.stderr
    assert "SSD_TEST_VISIBLE=visible-value-456" in output
    assert "secret-value-123" not in output


async def test_services_share_one_protected_env(tmp_path: Path) -> None:
    services = create_services(tmp_path / "data")
    try:
        services.environments.set_protected_env(["SSD_TEST_SECRET"])
        assert services.projects._protected.names == ("SSD_TEST_SECRET",)
    finally:
        await services.aclose()


def test_parse_worktree_porcelain() -> None:
    text = (
        "worktree /srv/repo.git\nbare\n\n"
        "worktree /srv/main\nHEAD abc\nbranch refs/heads/main\n\n"
        "worktree /srv/detached\nHEAD def\ndetached\nlocked reason here\n\n"
        "worktree /srv/gone\nHEAD 123\nbranch refs/heads/feature/a\nprunable gitdir file points"
        " to non-existent location\n"
    )
    parsed = parse_worktree_porcelain(text, nul=False)
    assert [w.bare for w in parsed] == [True, False, False, False]
    assert parsed[1].branch == "main" and parsed[1].head == "abc"
    assert parsed[2].branch is None and parsed[2].locked
    assert parsed[3].branch == "feature/a" and parsed[3].prunable
    nul = parse_worktree_porcelain(text.replace("\n", "\0"), nul=True)
    assert nul == parsed
