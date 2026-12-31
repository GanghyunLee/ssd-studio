import asyncio
import io
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from ssd_studio.errors import UnavailableError
from ssd_studio.services import (
    git_commands,
    git_index,
    git_reset,
    git_studio,
    git_worktree,
    projects,
)
from ssd_studio.services.events import EventBus
from ssd_studio.services.projects import GitError, _run_bounded_git, mask_git_urls, workspace_id_for
from ssd_studio.services.state import StateStore
from tests.conftest import GitRunner, StudioFactory


class GitClient:
    def __init__(self, make_studio: StudioFactory, repo: Path):
        self.client = make_studio().client
        project = self.client.post("/api/studio/projects", json={"path": str(repo)}).json()
        self.url = f"/api/studio/projects/{project['id']}/workspaces/{workspace_id_for(repo)}/git"
        self.repo: list[str] = []

    def post(self, endpoint: str, **params: Any) -> dict[str, Any]:
        response = self.client.post(f"{self.url}/{endpoint}", json={"repo": self.repo, **params})
        assert response.status_code == 200, response.text
        return response.json()

    def act(self, action: str, target: str = "", value: str = "") -> None:
        self.post(
            "action",
            action=action,
            target=target,
            value=value,
            version=self.post("status")["version"],
        )

    def repositories(self) -> list[dict[str, Any]]:
        response = self.client.get(self.url + "/repositories")
        assert response.status_code == 200, response.text
        return response.json()


def configure(repo: Path, run_git: GitRunner) -> None:
    for key, value in [
        ("user.name", "Studio"),
        ("user.email", "studio@example.org"),
        ("commit.gpgsign", "false"),
    ]:
        run_git(repo, "config", key, value)


def test_index_history_and_stale_actions(
    make_studio: StudioFactory, repo: Path, run_git: GitRunner
) -> None:
    configure(repo, run_git)
    git = GitClient(make_studio, repo)
    first = git.post("status")
    assert first["branch"] == "main"
    assert first["commits"][0]["oid"] == first["head"]
    assert "+hello" in git.post("diff", kind="commit", oid=first["head"], path="README.md")["patch"]
    path = "-한 글.txt"
    (repo / path).write_bytes(b"new\n")
    assert git.post("diff", kind="working", path=path)["patch"] == "+new"
    git.act("stage", path)
    (repo / path).write_bytes(b"updated\n")
    assert "+updated" in git.post("diff", kind="working", path=path)["patch"]
    assert "+new" in git.post("diff", kind="staged", path=path)["patch"]
    git.act("discard", path)
    assert (repo / path).read_text().strip() == "new"
    git.act("unstage", path)
    git.act("stage-all")
    git.act("commit", value="커밋\n\n본문")
    latest = git.post("status", limit=1)
    assert latest["more"] and latest["commits"][0]["subject"] == "커밋"
    assert (
        git.client.post(
            git.url + "/action",
            json={"action": "revert", "version": first["version"], "target": first["head"]},
        ).status_code
        == 409
    )
    assert git.client.post(git.url + "/status", json={"repo": ["../"]}).status_code == 422
    assert (
        git.client.post(
            git.url + "/action",
            json={"action": "stage", "target": "..", "version": latest["version"]},
        ).status_code
        == 422
    )


def test_history_reachability_follows_all_head_parents(
    make_studio: StudioFactory, repo: Path, run_git: GitRunner
) -> None:
    configure(repo, run_git)
    base = run_git(repo, "rev-parse", "HEAD").strip()
    run_git(repo, "switch", "-qc", "topic")
    run_git(repo, "commit", "--allow-empty", "-qm", "topic")
    topic = run_git(repo, "rev-parse", "HEAD").strip()
    run_git(repo, "switch", "-q", "main")
    run_git(repo, "merge", "--no-ff", "--no-edit", "topic")
    head = run_git(repo, "rev-parse", "HEAD").strip()
    run_git(repo, "switch", "-qc", "ahead")
    run_git(repo, "commit", "--allow-empty", "-qm", "ahead")
    ahead = run_git(repo, "rev-parse", "HEAD").strip()
    run_git(repo, "switch", "-q", "--detach", head)
    git = GitClient(make_studio, repo)
    assert {c["oid"]: c["reachable_from_head"] for c in git.post("status")["commits"]} == {
        ahead: False,
        head: True,
        topic: True,
        base: True,
    }
    limited = git.post("status", limit=1)
    assert limited["more"] and limited["commits"][0]["oid"] == ahead
    assert limited["commits"][0]["reachable_from_head"] is False


def test_refs_and_stash(make_studio: StudioFactory, repo: Path, run_git: GitRunner) -> None:
    configure(repo, run_git)
    git = GitClient(make_studio, repo)
    git.act("branch", "topic")
    git.act("tag", "v1")
    (repo / "new").write_bytes(b"inside\n")
    git.act("stash", value="stash test")
    stash = git.post("status")["stashes"][0]
    assert "+inside" in git.post("diff", kind="stash", oid=stash["oid"])["patch"]
    git.act("pop", stash["oid"])
    git.act("stage-all")
    git.act("commit", value="test")
    git.act("switch", "main")
    git.act("merge", "refs/heads/topic")
    git.act("delete-branch", "topic")
    git.act("delete-tag", "v1")
    assert (repo / "new").read_text().strip() == "inside"


def test_submodules(
    make_studio: StudioFactory, repo: Path, run_git: GitRunner, tmp_path: Path
) -> None:
    child = tmp_path / "source"
    run_git(tmp_path, "clone", "--quiet", str(repo), str(child))
    path = "libs/한 글"
    run_git(repo, "-c", "protocol.file.allow=always", "submodule", "add", str(child), path)
    run_git(repo, "commit", "-qm", "pin")
    configure(repo / path, run_git)
    git = GitClient(make_studio, repo)
    module = git.post("status")["modules"][0]
    assert module["branch"] == "main" and module["head"] == module["index"]
    (repo / path / "README.md").write_bytes(b"module\n")
    assert git.post("status")["modules"][0]["dirty"]
    git.repo = [path]
    git.act("stage", "README.md")
    git.act("commit", value="child")
    head = git.post("status")["head"]
    root, child_status = git.repositories()
    assert root["changed"] == 0
    assert child_status["ahead"] == 1 and child_status["upstream"] == "origin/main"
    assert child_status["index"] != child_status["head"] == head
    git.repo = []
    assert git.post("status")["modules"][0]["head"] == head
    git.act("stage", path)
    assert git.post("status")["modules"][0]["index"] == head
    assert git.repositories()[0]["staged"] == 1
    git.act("unstage", path)
    assert "child" in git.post("diff", kind="working", path=path)["patch"]
    (repo / "README.md").write_bytes(b"parent\n")
    git.act("stage-modules")
    assert run_git(repo, "diff", "--cached", "--name-only", "-z") == path + "\0"
    git.act("unstage", path)
    git.act("sync", path)
    git.act("update", path)
    assert git.post("status")["modules"][0]["head"] == module["index"]


def test_pending_merge_blocks_parent_and_child_writes_without_merge_head(
    make_studio: StudioFactory, repo: Path, run_git: GitRunner, tmp_path: Path
) -> None:
    source = tmp_path / "source"
    run_git(tmp_path, "clone", str(repo), str(source))
    run_git(repo, "-c", "protocol.file.allow=always", "submodule", "add", str(source), "child")
    run_git(repo, "commit", "-qm", "pin")
    child = repo / "child"
    metadata = Path(run_git(child, "rev-parse", "--absolute-git-dir").strip())
    (metadata / "ssd-merge-pending").touch()
    readme = child / "README.md"
    client = GitClient(make_studio, repo)
    for path, action, target in [
        ([], "sync", "child"),
        ([], "update", "child"),
        (["child"], "discard", "README.md"),
    ]:
        if action == "discard":
            readme.write_bytes(b"keep")
        client.repo = path
        state = client.post("status")
        response = client.client.post(
            client.url + "/action",
            json={"version": state["version"], "repo": path, "action": action, "target": target},
        )
        assert response.status_code == 409, response.text
        assert "복구" in response.json()["error"]["message"]
    assert client.post("status")["operation"] == "merge-recovery"
    assert readme.read_bytes() == b"keep"


@pytest.mark.parametrize("submodule", [False, True, "unlinked", "removing"])
def test_other_studio_writer_blocks_root_and_separately_registered_module(
    make_studio: StudioFactory, repo: Path, run_git: GitRunner, submodule: bool | str
) -> None:
    if submodule in ("unlinked", "removing"):
        worktree = repo.parent / "linked"
        run_git(repo, "worktree", "add", "-b", "linked", str(worktree))
        repo = worktree
    root = repo
    if submodule:
        run_git(repo, "clone", str(repo), "child")
        run_git(repo, "submodule", "add", str(repo), "child")
        run_git(repo, "commit", "-qm", "pin")
        root = repo / "child"
        if submodule in ("unlinked", "removing"):
            run_git(repo, "rm", "--cached", "child")
    client = GitClient(make_studio, root)
    (root / "README.md").write_bytes(b"pending")
    state = client.post("status")
    lock = Path(run_git(repo, "rev-parse", "--absolute-git-dir").strip()) / "ssd-studio-write.lock"
    if submodule == "removing":
        lock = repo.with_name(".linked.ssd-studio-removing")
        (repo / ".git").rename(repo / ".gone")
    lock.write_bytes(b"other writer")
    response = client.client.post(
        client.url + "/action",
        json={"version": state["version"], "action": "stage", "target": "README.md"},
    )
    assert response.status_code == 409
    assert lock.read_bytes() == b"other writer"
    assert not run_git(root, "diff", "--cached", "--name-only")
    if submodule:
        assert not (root / ".git/ssd-studio-write.lock").exists()


@pytest.mark.parametrize("inside_admin", [False, True])
def test_external_checkout_respects_lock_containing_its_git_dir(
    make_studio: StudioFactory, repo: Path, run_git: GitRunner, inside_admin: bool
) -> None:
    parent = repo.parent / "linked"
    run_git(repo, "worktree", "add", "-b", "linked", str(parent))
    checkout = repo.parent / "outside"
    admin = Path(run_git(parent, "rev-parse", "--absolute-git-dir").strip())
    metadata = (admin if inside_admin else parent) / "metadata"
    run_git(repo, "clone", str(repo), str(metadata))
    run_git(metadata, "worktree", "add", "-b", "external", str(checkout))
    client = GitClient(make_studio, checkout)
    (checkout / "README.md").write_bytes(b"pending")
    state = client.post("status")
    (admin / "ssd-studio-write.lock").touch()
    if inside_admin:
        (repo / ".git/ssd-worktree-add.lock").touch()
    response = client.client.post(
        client.url + "/action",
        json={"version": state["version"], "action": "stage", "target": "README.md"},
    )
    assert response.status_code == 409
    assert not run_git(checkout, "diff", "--cached", "--name-only")


@pytest.mark.parametrize("action", ["init", "clone"])
def test_new_repository_during_worktree_removal(
    make_studio: StudioFactory, tmp_path: Path, action: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    child = tmp_path / "linked/child"
    child.mkdir(parents=True)
    client = GitClient(make_studio, child)
    (tmp_path / ".linked.ssd-studio-removing").touch()
    calls = []

    async def observe(*args, **kwargs):
        calls.append(args)
        return ""

    monkeypatch.setattr(projects.ProjectService, "run_git_action", observe)
    response = client.client.post(
        client.url + "/action",
        json={"version": "", "action": action, "target": "https://example.invalid/repo.git"},
    )
    assert not calls
    assert response.status_code == 409


def test_partial_stage(make_studio: StudioFactory, repo: Path, run_git: GitRunner) -> None:
    configure(repo, run_git)
    git = GitClient(make_studio, repo)
    name = "구간 test.txt"
    before = "\n".join(map(str, range(30))) + "\n"
    (repo / name).write_bytes(before.encode())
    run_git(repo, "add", ".")
    run_git(repo, "commit", "-qm", "before")
    (repo / name).write_bytes(before.replace("0\n", "zero\n", 1).replace("29\n", "end\n").encode())
    hunks = git.post("diff", kind="working", path=name)["hunks"]
    assert len(hunks) == 2
    git.act("stage-hunk", name, hunks[1])
    staged = git.post("diff", kind="staged", path=name)
    assert "+end" in staged["patch"] and "+zero" not in staged["patch"]
    git.act("unstage-hunk", name, staged["hunks"][0])
    assert not git.post("status")["files"][0]["staged"]


def test_local_remote(
    make_studio: StudioFactory, repo: Path, run_git: GitRunner, tmp_path: Path
) -> None:
    remote = tmp_path / "origin.git"
    run_git(tmp_path, "init", "--bare", "-b", "main", str(remote))
    run_git(repo, "remote", "add", "origin", str(remote))
    git = GitClient(make_studio, repo)
    git.act("push", "origin", "main")
    git.act("fetch", "origin")
    git.act("pull", "origin", "main")
    assert git.post("status")["upstream"] == "origin/main"
    git.act("add-remote", "backup", "https://example.org/project.git")
    git.act("set-remote", "backup", "git@example.org:work/app.git")
    assert "(push) git@example.org:work/app.git" in git.post("status")["remote_urls"]["backup"]
    git.act("remove-remote", "backup")
    assert git.post("status")["remotes"] == ["origin"]
    run_git(repo, "remote", "rename", "origin", "team/origin")
    state = git.post("status")
    assert (state["upstream_remote"], state["upstream_branch"]) == ("team/origin", "main")


def test_pull_into_unborn_branch(
    make_studio: StudioFactory, repo: Path, run_git: GitRunner, tmp_path: Path
) -> None:
    checkout = tmp_path / "empty"
    run_git(tmp_path, "init", "-b", "main", str(checkout))
    run_git(checkout, "remote", "add", "origin", str(repo))
    git = GitClient(make_studio, checkout)
    git.act("pull", "origin", "main")
    first = git.post("status")["head"]
    assert first == run_git(repo, "rev-parse", "HEAD").strip()
    run_git(checkout, "tag", "main", first)
    (checkout / ".git/FETCH_HEAD").write_bytes(f"{first}\t\tother\n".encode())
    configure(repo, run_git)
    (repo / "README.md").write_bytes(b"second")
    run_git(repo, "commit", "-am", "second")
    git.act("pull", "origin", "main")
    assert (checkout / "README.md").read_bytes() == b"second"
    assert (checkout / ".git/FETCH_HEAD").read_bytes().startswith(first.encode())
    assert not run_git(checkout, "for-each-ref", "refs/ssd-studio/pull")


def test_git_diagnostics_hide_credentials() -> None:
    output = mask_git_urls(
        "fatal: https://name:pass@server/repo?token=secret\nssh://user@host/repo#secret"
    )
    assert output == "fatal: https://***@server/repo\nssh://***@host/repo"


def test_reject_redirected_module_metadata(
    make_studio: StudioFactory, repo: Path, run_git: GitRunner
) -> None:
    oid = run_git(repo, "rev-parse", "HEAD").strip()
    run_git(repo, "update-index", "--add", "--cacheinfo", f"160000,{oid},lib")
    (repo / ".gitmodules").write_bytes(b'[submodule "widget"]\n\tpath = lib\n')
    metadata = repo / ".git/modules/widget"
    metadata.mkdir(parents=True)
    (metadata / "commondir").write_text("../../..\n", encoding="utf-8")
    git = GitClient(make_studio, repo)
    response = git.client.post(
        git.url + "/action", json={"version": git.post("status")["version"], "action": "sync"}
    )
    assert response.status_code == 409
    assert "공용 Git" in response.json()["error"]["message"]


def test_init_rejects_linked_parent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = tmp_path / "new"
    folder.mkdir()
    monkeypatch.setattr(Path, "is_junction", lambda path: path == tmp_path)
    with pytest.raises(git_studio.ConflictError, match="정션"):
        git_studio._check_new_root(folder, False)


def test_duplicate_stash_position(make_studio: StudioFactory, repo: Path) -> None:
    status = git_studio.GitStatus.model_validate(GitClient(make_studio, repo).post("status"))
    status.stashes = [git_studio.GitRef(name="same", oid=status.head)] * 2
    request = git_studio.GitAction(
        action="drop", target=status.head, value="1", version=status.version
    )
    assert git_commands.command(repo, status, request) == ["stash", "drop", "stash@{1}"]
    request.value = ""
    with pytest.raises(git_studio.InvalidRequestError):
        git_commands.command(repo, status, request)


def test_protect_ignored(make_studio: StudioFactory, repo: Path, run_git: GitRunner) -> None:
    configure(repo, run_git)
    run_git(repo, "switch", "-c", "topic")
    (repo / "local").write_bytes(b"tracked")
    run_git(repo, "add", "local")
    run_git(repo, "commit", "-m", "track local")
    run_git(repo, "switch", "main")
    (repo / ".git/info/exclude").write_bytes(b"local\n")
    (repo / "local").write_bytes(b"private")
    git = GitClient(make_studio, repo)
    for action, target in [("switch", "topic"), ("merge", "refs/heads/topic")]:
        response = git.client.post(
            git.url + "/action",
            json={"version": git.post("status")["version"], "action": action, "target": target},
        )
        assert response.status_code == 409
        assert (repo / "local").read_bytes() == b"private"


@pytest.mark.parametrize(
    ("mode", "index", "working"),
    [
        ("soft", "staged", b"working\n"),
        ("mixed", "hello", b"working\n"),
        ("hard", "hello", b"hello\n"),
    ],
)
def test_reset_modes(
    make_studio: StudioFactory,
    repo: Path,
    run_git: GitRunner,
    mode: str,
    index: str,
    working: bytes,
) -> None:
    configure(repo, run_git)
    target = run_git(repo, "rev-parse", "HEAD").strip()
    readme = repo / "README.md"
    readme.write_bytes(b"committed\n")
    run_git(repo, "commit", "-qam", "next")
    readme.write_bytes(b"staged\n")
    run_git(repo, "add", "README.md")
    readme.write_bytes(b"working\n")
    (repo / "local").write_bytes(b"untracked")
    if mode == "hard":
        run_git(repo, "update-index", "--assume-unchanged", "README.md")

    git = GitClient(make_studio, repo)
    if mode == "hard":
        version = git.post("status")["version"]
        readme.write_bytes(b"modified after confirmation\n")
        assert git.post("status")["version"] != version
    git.act("reset", target, mode)

    status = git.post("status")
    assert status["branch"] == "main" and status["head"] == target
    assert run_git(repo, "show", ":README.md").strip() == index
    assert readme.read_bytes().replace(b"\r\n", b"\n") == working
    assert (repo / "local").read_bytes() == b"untracked"


def test_soft_reset_needs_no_second_index_copy(
    make_studio: StudioFactory, repo: Path, run_git: GitRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = run_git(repo, "rev-parse", "HEAD").strip()
    index = repo / ".git/index"
    original = index.read_bytes()

    def no_space(alternate):
        raise OSError("No space for backup")

    monkeypatch.setattr(git_reset, "_save_index", no_space)
    GitClient(make_studio, repo).act("reset", target, "soft")
    assert index.read_bytes() == original


def test_hard_reset_cleanup_continues_after_backup_unlink_failure(
    make_studio: StudioFactory,
    repo: Path,
    run_git: GitRunner,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    target = run_git(repo, "rev-parse", "HEAD").strip()
    readme = repo / "README.md"
    readme.write_bytes(b"working\n")
    metadata = repo / ".git"
    unlink = Path.unlink

    def locked_backup(path, *args, **kwargs):
        if path.name.startswith("ssd-reset-index-"):
            raise PermissionError("File in use")
        unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", locked_backup)
    GitClient(make_studio, repo).act("reset", target, "hard")
    (saved,) = metadata.glob("ssd-reset-index-*")
    assert str(saved) in caplog.text
    assert readme.read_bytes().strip() == b"hello"
    assert not list(metadata.glob("ssd-reset-recovery-*"))
    assert not run_git(repo, "for-each-ref", "refs/ssd-studio/reset-recovery/")


def test_reset_protects_untracked_paths(
    make_studio: StudioFactory, repo: Path, run_git: GitRunner
) -> None:
    configure(repo, run_git)
    path = repo / "local"
    path.write_bytes(b"tracked")
    run_git(repo, "add", "local")
    run_git(repo, "commit", "-qm", "track local")
    target = run_git(repo, "rev-parse", "HEAD").strip()
    run_git(repo, "rm", "local")
    run_git(repo, "commit", "-qm", "remove local")
    path.mkdir()
    (path / "private").write_bytes(b"local contents")

    git = GitClient(make_studio, repo)
    for ignored in (False, True):
        if ignored:
            (repo / ".git/info/exclude").write_bytes(b"local/\n")
        status = git.post("status")
        response = git.client.post(
            git.url + "/action",
            json={
                "version": status["version"],
                "action": "reset",
                "target": target,
                "value": "hard",
            },
        )
        assert response.status_code == 409, response.text
        assert (path / "private").read_bytes() == b"local contents"
        assert git.post("status")["head"] == status["head"]


def test_reset_protects_submodule_checkout(
    make_studio: StudioFactory, repo: Path, run_git: GitRunner, tmp_path: Path
) -> None:
    configure(repo, run_git)
    source = tmp_path / "source"
    run_git(tmp_path, "clone", "--quiet", str(repo), str(source))
    path = repo / "lib"
    path.write_bytes(b"file")
    run_git(repo, "add", "lib")
    run_git(repo, "commit", "-qm", "track file")
    target = run_git(repo, "rev-parse", "HEAD").strip()
    run_git(repo, "rm", "lib")
    run_git(repo, "-c", "protocol.file.allow=always", "submodule", "add", str(source), "lib")
    run_git(repo, "commit", "-qm", "track module")
    pin = run_git(repo, "rev-parse", "HEAD").strip()
    run_git(repo, "commit", "--allow-empty", "-qm", "next")
    (path / "README.md").write_bytes(b"local module change")

    git = GitClient(make_studio, repo)
    git.act("reset", pin, "hard")
    status = git.post("status")
    assert status["head"] == pin
    response = git.client.post(
        git.url + "/action",
        json={"version": status["version"], "action": "reset", "target": target, "value": "hard"},
    )
    assert response.status_code == 409, response.text
    assert (path / "README.md").read_bytes() == b"local module change"
    assert git.post("status")["head"] == pin


def test_hard_reset_protects_file_created_at_checkout(
    make_studio: StudioFactory, repo: Path, run_git: GitRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    configure(repo, run_git)
    path = repo / "local"
    path.write_bytes(b"tracked")
    run_git(repo, "add", "local")
    run_git(repo, "commit", "-qm", "track local")
    target = run_git(repo, "rev-parse", "HEAD").strip()
    run_git(repo, "rm", "local")
    run_git(repo, "commit", "-qm", "remove local")
    (repo / "README.md").write_bytes(b"working edit")
    (repo / ".git/info/exclude").write_bytes(b"local\n")
    run_action = git_studio.ProjectService.run_git_action

    async def write_before_checkout(self, project_id, root, *args, **kwargs):
        if "checkout" in args:
            path.write_bytes(b"late local data")
        return await run_action(self, project_id, root, *args, **kwargs)

    monkeypatch.setattr(git_studio.ProjectService, "run_git_action", write_before_checkout)
    client = GitClient(make_studio, repo)
    status = client.post("status")
    request = {"version": status["version"], "action": "reset", "target": target, "value": "hard"}
    index = repo / ".git/index"
    original_index = index.read_bytes()
    branch_lock = repo / ".git/refs/heads/main.lock"
    branch_lock.touch()
    response = client.client.post(client.url + "/action", json=request)
    assert response.status_code == 409, response.text
    assert not path.exists()
    branch_lock.unlink()

    response = client.client.post(client.url + "/action", json=request)
    assert response.status_code == 409, response.text
    assert path.read_bytes() == b"late local data"
    assert (repo / "README.md").read_bytes() == b"working edit"
    assert client.post("status")["head"] == status["head"]
    assert index.read_bytes() == original_index
    assert not index.with_suffix(".lock").exists()


def test_hard_reset_checks_edits_saved_during_snapshot(
    make_studio: StudioFactory, repo: Path, run_git: GitRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    configure(repo, run_git)
    target = run_git(repo, "rev-parse", "HEAD").strip()
    readme = repo / "README.md"
    readme.write_bytes(b"committed\n")
    run_git(repo, "commit", "-qam", "next")
    original_snapshot = git_reset.GitReset._reset_snapshot

    async def save_during_snapshot(self):
        readme.write_bytes(b"edit saved after confirmation")
        return await original_snapshot(self)

    monkeypatch.setattr(git_reset.GitReset, "_reset_snapshot", save_during_snapshot)
    client = GitClient(make_studio, repo)
    status = client.post("status")
    response = client.client.post(
        client.url + "/action",
        json={"version": status["version"], "action": "reset", "target": target, "value": "hard"},
    )
    assert response.status_code == 409, response.text
    assert client.post("status")["head"] == status["head"]
    assert readme.read_bytes() == b"edit saved after confirmation"


def test_hard_reset_keeps_backup_if_commit_acknowledgement_is_lost(
    make_studio: StudioFactory, repo: Path, run_git: GitRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    configure(repo, run_git)
    target = run_git(repo, "rev-parse", "HEAD").strip()
    readme = repo / "README.md"
    readme.write_bytes(b"committed\n")
    run_git(repo, "commit", "-qam", "next")
    readme.write_bytes(b"working\n")
    run_action = git_studio.ProjectService.run_git_action
    unreachable = False

    async def interrupt(self, project_id, root, *args, **kwargs):
        callback = kwargs.get("before_ref_commit")
        if unreachable and args[0] == "update-ref":
            raise UnavailableError("Recovery ref unavailable")
        if callback is not None:

            async def abort():
                nonlocal unreachable
                await callback()
                unreachable = True
                kwargs["ref_receipt"].submitted = True
                raise GitError("Missing acknowledgement")

            kwargs["before_ref_commit"] = abort
        return await run_action(self, project_id, root, *args, **kwargs)

    monkeypatch.setattr(git_studio.ProjectService, "run_git_action", interrupt)
    client = GitClient(make_studio, repo)
    status = client.post("status")
    response = client.client.post(
        client.url + "/action",
        json={"version": status["version"], "action": "reset", "target": target, "value": "hard"},
    )
    assert response.status_code == 409, response.text
    (saved,) = list((repo / ".git").glob("ssd-reset-recovery-*"))
    assert (saved / "README.md").read_bytes() == b"working\n"
    assert len(list((repo / ".git").glob("ssd-reset-index-*"))) == 1
    assert run_git(repo, "rev-parse", "HEAD").strip() == status["head"]


@pytest.mark.parametrize("mode", ["mixed", "hard"])
def test_reset_keeps_staged_index_when_rollback_cannot_replace_it(
    make_studio: StudioFactory,
    repo: Path,
    run_git: GitRunner,
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
) -> None:
    configure(repo, run_git)
    target = run_git(repo, "rev-parse", "HEAD").strip()
    readme = repo / "README.md"
    readme.write_bytes(b"committed\n")
    run_git(repo, "commit", "-qam", "next")
    readme.write_bytes(b"staged\n")
    run_git(repo, "add", "README.md")
    readme.write_bytes(b"working\n")
    index = repo / ".git/index"
    original = index.read_bytes()
    replace = os.replace
    run_action = git_studio.ProjectService.run_git_action

    def lock_index_during_rollback(source, destination):
        if Path(destination) == index:
            if Path(source).name.startswith("ssd-reset-index-"):
                raise PermissionError("Active index is in use")
            (backup,) = list(index.parent.glob("ssd-reset-index-*"))
            assert backup.read_bytes() == original
        replace(source, destination)

    async def interrupt(self, project_id, root, *args, **kwargs):
        callback = kwargs.get("before_ref_commit")
        if callback is not None:

            async def abort():
                await callback()
                raise GitError("Abort before changing HEAD")

            kwargs["before_ref_commit"] = abort
        return await run_action(self, project_id, root, *args, **kwargs)

    monkeypatch.setattr(os, "replace", lock_index_during_rollback)
    monkeypatch.setattr(git_studio.ProjectService, "run_git_action", interrupt)
    client = GitClient(make_studio, repo)
    status = client.post("status")
    response = client.client.post(
        client.url + "/action",
        json={"version": status["version"], "action": "reset", "target": target, "value": mode},
    )
    assert response.status_code == 409, response.text
    (saved,) = list((repo / ".git").glob("ssd-reset-index-*"))
    assert saved.name in response.json()["error"]["message"]
    assert saved.read_bytes() == original
    assert run_git(repo, "rev-parse", "HEAD").strip() == status["head"]
    assert readme.read_bytes().replace(b"\r\n", b"\n") == (
        b"hello\n" if mode == "hard" else b"working\n"
    )


@pytest.mark.parametrize(
    "interruption",
    [
        "checkout",
        "reference",
        "reference_external",
        "rollback_edit",
        "rollback_pre_edit",
        "rollback_delete",
        "rollback_late_delete",
        "stale_reflog",
    ],
)
def test_hard_reset_rolls_back_before_reference_commit(
    make_studio: StudioFactory,
    repo: Path,
    run_git: GitRunner,
    monkeypatch: pytest.MonkeyPatch,
    interruption: str,
) -> None:
    configure(repo, run_git)
    new = repo / "only-in-target"
    new.write_bytes(b"target entry")
    run_git(repo, "add", "only-in-target")
    run_git(repo, "commit", "-qm", "track extra file")
    target = run_git(repo, "rev-parse", "HEAD").strip()
    run_git(repo, "rm", "only-in-target")
    readme = repo / "README.md"
    readme.write_bytes(b"committed\n")
    run_git(repo, "commit", "-qam", "next")
    base = run_git(repo, "rev-parse", "HEAD").strip()
    run_git(repo, "config", "core.autocrlf", "true")
    readme.write_bytes(b"staged\n")
    run_git(repo, "add", "README.md")
    readme.write_bytes(b"working\n")
    original_index = (repo / ".git/index").read_bytes()
    run_action = git_studio.ProjectService.run_git_action
    checkout_aborted = False

    async def abort_after_checkout(self, project_id, root, *args, **kwargs):
        nonlocal checkout_aborted
        if "checkout" in args:
            result = await run_action(self, project_id, root, *args, **kwargs)
            if interruption == "checkout" and not checkout_aborted:
                assert new.exists(), result
                checkout_aborted = True
                raise GitError("Checkout interrupted after writing target entries")
            return result
        callback = kwargs.get("before_ref_commit")
        if interruption != "checkout" and callback is not None:

            async def abort():
                await callback()
                assert readme.read_bytes().replace(b"\r\n", b"\n") == b"hello\n"
                if interruption == "rollback_pre_edit":
                    assert readme.read_bytes() == b"hello\r\n"
                    readme.write_bytes(b"hello\n")
                if interruption == "rollback_delete":
                    readme.unlink()
                raise GitError("Abort before committing references")

            kwargs["before_ref_commit"] = abort
        try:
            return await run_action(self, project_id, root, *args, **kwargs)
        except GitError:
            if interruption == "reference_external" and callback is not None:
                run_git(repo, "update-ref", "refs/heads/main", target)
            if interruption == "rollback_edit":
                readme.write_bytes(b"later worktree edit\n")
            if interruption == "rollback_late_delete":
                readme.unlink()
            if interruption == "stale_reflog" and callback is not None:
                receipt = kwargs["ref_receipt"]
                receipt.submitted = True
                run_git(repo, "update-ref", "-m", receipt.message, "HEAD", target, base)
                run_git(repo, "update-ref", "HEAD", base, target)
            raise

    monkeypatch.setattr(git_studio.ProjectService, "run_git_action", abort_after_checkout)
    client = GitClient(make_studio, repo)
    status = client.post("status")
    response = client.client.post(
        client.url + "/action",
        json={"version": status["version"], "action": "reset", "target": target, "value": "hard"},
    )
    assert response.status_code == 409, response.text
    expected = {
        "rollback_edit": b"later worktree edit\n",
        "rollback_pre_edit": b"hello\n",
    }.get(interruption, b"hello\r\n")
    (saved,) = list((repo / ".git").glob("ssd-reset-recovery-*"))
    assert (saved / "README.md").read_bytes() == b"working\n"
    if interruption in ("rollback_delete", "rollback_late_delete"):
        assert not readme.exists()
    else:
        assert readme.read_bytes() == expected
    assert new.read_bytes() == b"target entry"
    if interruption == "stale_reflog":
        (saved_index,) = list((repo / ".git").glob("ssd-reset-index-*"))
        assert saved_index.read_bytes() == original_index
        assert run_git(repo, "show", ":README.md").strip() == "hello"
    else:
        assert run_git(repo, "show", ":README.md").strip() == "staged"
    assert client.post("status")["head"] == (
        target if interruption == "reference_external" else status["head"]
    )
    assert not (repo / ".git/index.lock").exists()
    assert not (repo / ".git/HEAD.lock").exists()
    assert not (repo / ".git/refs/heads/main.lock").exists()


def test_hard_reset_abort_never_recreates_deleted_symlink(
    make_studio: StudioFactory, repo: Path, run_git: GitRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    configure(repo, run_git)
    run_git(repo, "config", "core.symlinks", "true")
    path = repo / "link"
    try:
        path.symlink_to("checkout-target")
    except OSError:
        pytest.skip("Symlinks unavailable")
    run_git(repo, "add", "link")
    run_git(repo, "commit", "-qm", "first link")
    target = run_git(repo, "rev-parse", "HEAD").strip()
    path.unlink()
    path.symlink_to("original-target")
    run_git(repo, "commit", "-qam", "second link")
    run_action = git_studio.ProjectService.run_git_action

    async def delete_after_checkout(self, project_id, root, *args, **kwargs):
        callback = kwargs.get("before_ref_commit")
        if callback is not None:

            async def abort():
                await callback()
                assert os.readlink(path) == "checkout-target"
                path.unlink()
                raise GitError("Abort after external symlink deletion")

            kwargs["before_ref_commit"] = abort
        return await run_action(self, project_id, root, *args, **kwargs)

    monkeypatch.setattr(git_studio.ProjectService, "run_git_action", delete_after_checkout)
    client = GitClient(make_studio, repo)
    status = client.post("status")
    response = client.client.post(
        client.url + "/action",
        json={"version": status["version"], "action": "reset", "target": target, "value": "hard"},
    )
    assert response.status_code == 409, response.text
    assert not os.path.lexists(path)
    assert run_git(repo, "show", ":link").strip() == "original-target"


@pytest.mark.parametrize("operation", ["merge", "soft", "mixed"])
def test_git_action_locks_out_switch_to_branch_at_same_head(
    make_studio: StudioFactory,
    repo: Path,
    run_git: GitRunner,
    git: str,
    monkeypatch: pytest.MonkeyPatch,
    operation: str,
) -> None:
    configure(repo, run_git)
    run_git(repo, "branch", "other")
    run_git(repo, "switch", "-c", "topic")
    (repo / "feature").write_bytes(b"feature")
    run_git(repo, "add", "feature")
    run_git(repo, "commit", "-qm", "feature")
    target = run_git(repo, "rev-parse", "HEAD").strip()
    run_git(repo, "switch", "main")
    base = run_git(repo, "rev-parse", "HEAD").strip()
    run_action = git_studio.ProjectService.run_git_action
    if operation == "merge":
        hook = repo / ".git/hooks/post-merge"
        hook.write_bytes(b"#!/bin/sh\nprintf forwarded > .git/test-merge-hook\n")
        hook.chmod(0o755)
        install = git_index.install_index

        def try_symbolic_switch_at_publication(alternate: Path, index: Path) -> None:
            result = subprocess.run(
                [git, "-C", str(repo), "symbolic-ref", "HEAD", "refs/heads/other"],
                capture_output=True,
                check=False,
            )
            assert result.returncode and b"HEAD.lock" in result.stderr
            install(alternate, index)

        monkeypatch.setattr(git_index, "install_index", try_symbolic_switch_at_publication)

    async def switch_before_merge(self, project_id, root, *args, **kwargs):
        if args[0] == "merge" or kwargs.get("before_ref_commit") is not None:
            result = await asyncio.to_thread(
                subprocess.run,
                [git, "-C", str(repo), "switch", "other"],
                capture_output=True,
                check=False,
            )
            assert result.returncode and b"index.lock" in result.stderr
        return await run_action(self, project_id, root, *args, **kwargs)

    monkeypatch.setattr(git_studio.ProjectService, "run_git_action", switch_before_merge)
    client = GitClient(make_studio, repo)
    if operation == "merge":
        client.act("merge", target)
    else:
        client.act("reset", target, operation)
    assert run_git(repo, "symbolic-ref", "--short", "HEAD").strip() == "main"
    assert run_git(repo, "rev-parse", "HEAD").strip() == target
    assert run_git(repo, "rev-parse", "other").strip() == base
    if operation == "merge":
        assert (repo / "feature").read_bytes() == b"feature"
        assert (repo / ".git/test-merge-hook").read_text() == "forwarded"
    else:
        assert not (repo / "feature").exists()
    assert not (repo / ".git/index.lock").exists()


def test_up_to_date_merge_without_index(
    make_studio: StudioFactory, repo: Path, run_git: GitRunner
) -> None:
    target = run_git(repo, "rev-parse", "HEAD").strip()
    index = repo / ".git/index"
    index.unlink()
    GitClient(make_studio, repo).act("merge", target)
    assert run_git(repo, "rev-parse", "HEAD").strip() == target
    assert not index.exists()


def test_squash_merge_requires_result_even_without_original_index(
    make_studio: StudioFactory, repo: Path, run_git: GitRunner
) -> None:
    configure(repo, run_git)
    run_git(repo, "switch", "--orphan", "empty")
    run_git(repo, "commit", "--allow-empty", "-qm", "base")
    run_git(repo, "switch", "-c", "feature")
    (repo / "feature").write_bytes(b"new")
    run_git(repo, "add", "feature")
    run_git(repo, "commit", "-qm", "feature")
    target = run_git(repo, "rev-parse", "HEAD").strip()
    run_git(repo, "switch", "empty")
    run_git(repo, "config", "branch.empty.mergeOptions", "--squash")
    (repo / ".git/index").unlink(missing_ok=True)
    hook = repo / ".git/hooks/post-merge"
    hook.write_bytes(b'#!/bin/sh\nmv "$GIT_INDEX_FILE" .git/hook-index\n')
    hook.chmod(0o755)
    client = GitClient(make_studio, repo)
    status = client.post("status")
    response = client.client.post(
        client.url + "/action",
        json={"version": status["version"], "action": "merge", "target": target},
    )
    assert (repo / ".git/hook-index").exists()
    assert run_git(repo, "rev-parse", "HEAD").strip() == status["head"]
    assert response.status_code == 409, response.text
    assert "인덱스" in response.json()["error"]["message"]


def test_unconfirmed_merge_does_not_finalize_while_git_may_write(
    make_studio: StudioFactory, repo: Path, run_git: GitRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = GitClient(make_studio, repo)
    status = client.post("status")
    run_action = projects.ProjectService.run_git_action

    async def interrupt(self, project, root, *args, **kwargs):
        if args[0] == "merge":
            git_index.note_unconfirmed_exit(123)
            raise GitError("Unconfirmed exit")
        return await run_action(self, project, root, *args, **kwargs)

    monkeypatch.setattr(projects.ProjectService, "run_git_action", interrupt)
    response = client.client.post(
        client.url + "/action",
        json={"version": status["version"], "action": "merge", "target": status["head"]},
    )
    assert response.status_code == 409
    assert client.post("status")["operation"] == "merge-recovery"
    retained = next((repo / ".git").glob("ssd-git-*/index"))
    assert str(retained) in response.json()["error"]["message"]
    assert (repo / ".git/index.lock").exists()


def test_squash_message_rejects_foreign_marker(tmp_path: Path) -> None:
    (tmp_path / "SQUASH_MSG").mkdir()
    with pytest.raises(git_studio.ConflictError):
        git_index.squash_message(tmp_path)


def test_merge_head_requires_eof(tmp_path: Path) -> None:
    (tmp_path / "MERGE_HEAD").write_bytes(b"1" * 64 + b"\n\n\nother\n")
    with pytest.raises(git_studio.ConflictError):
        git_index.merge_head(tmp_path)


def test_merge_recovery_reports_retained_index_and_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    index = tmp_path / "index"
    lock = tmp_path / "index.lock"
    unlink = Path.unlink

    def block_unlock(path, *args, **kwargs):
        if path == lock:
            raise PermissionError("Lock in use")
        unlink(path, *args, **kwargs)

    def block_move(source, destination):
        raise PermissionError("Index in use")

    monkeypatch.setattr(Path, "unlink", block_unlock)
    monkeypatch.setattr(os, "replace", block_move)
    with (
        pytest.raises(git_studio.ConflictError, match=r"index\.lock") as caught,
        git_index.locked_index(index) as alternate,
    ):
        alternate.write_bytes(b"result")
        git_index.save_merge_result(alternate, index)
    assert str(alternate) in str(caught.value)
    assert alternate.read_bytes() == b"result"
    assert lock.exists()


@pytest.mark.parametrize("operation", [git_index.install_index, git_index.save_merge_result])
def test_index_rejects_dangling_symlink(tmp_path: Path, operation) -> None:
    alternate = tmp_path / "alternate"
    index = tmp_path / "index"
    index.write_bytes(b"original")
    try:
        alternate.symlink_to(tmp_path / "missing")
    except OSError as exc:
        pytest.skip(f"Cannot create symlink: {exc}")
    with pytest.raises(git_studio.ConflictError):
        operation(alternate, index)
    assert index.read_bytes() == b"original"
    assert not list(tmp_path.glob("ssd-merge-index-*"))


@pytest.mark.parametrize(
    "failure", ["install", "concurrent", "roundtrip", "retarget", "save", "hook", "pending", "auto"]
)
def test_merge_restores_only_its_own_ref_change_when_index_publication_fails(
    make_studio: StudioFactory,
    repo: Path,
    run_git: GitRunner,
    monkeypatch: pytest.MonkeyPatch,
    failure: str,
) -> None:
    configure(repo, run_git)
    run_git(repo, "switch", "-c", "topic")
    (repo / "feature").write_bytes(b"feature")
    run_git(repo, "add", "feature")
    run_git(repo, "commit", "-qm", "feature")
    target = run_git(repo, "rev-parse", "HEAD").strip()
    run_git(repo, "switch", "main")
    external = run_git(repo, "commit-tree", "HEAD^{tree}", "-m", "external change").strip()
    index = repo / ".git/index"
    original_index = index.read_bytes()

    def fail_publication(_alternate: Path, _index: Path) -> None:
        if failure == "pending":
            (index.parent / "MERGE_HEAD").write_bytes(external.encode() + b"\n")
        if failure == "auto":
            (index.parent / "AUTO_MERGE").write_bytes(external.encode() + b"\n")
        raise PermissionError("Index open in another application")

    recover_merge = git_studio.GitStudioService._recover_merge

    async def change_ref_before_recovery(self, project, root, state, reflog):
        run_git(repo, "update-ref", "refs/heads/main", external, target)
        if failure == "roundtrip":
            run_git(repo, "update-ref", "refs/heads/main", target, external)
        if failure == "retarget":
            run_git(repo, "update-ref", "refs/heads/main", state.head, external)
            run_git(repo, "branch", "same", state.head)
            run_git(repo, "symbolic-ref", "HEAD", "refs/heads/same")
        await recover_merge(self, project, root, state, reflog)

    if failure == "save":
        replace = os.replace

        def block_move(source, destination):
            if Path(destination).name.startswith("ssd-merge-index-"):
                raise PermissionError("Cannot move merge result")
            replace(source, destination)

        monkeypatch.setattr(os, "replace", block_move)
    if failure in ("concurrent", "roundtrip", "retarget"):
        monkeypatch.setattr(
            git_studio.GitStudioService, "_recover_merge", change_ref_before_recovery
        )
    if failure == "hook":
        hook = index.parent / "hooks/post-merge"
        hook.write_bytes(b'#!/bin/sh\nmv "$GIT_INDEX_FILE" .git/hook-index\n')
        hook.chmod(0o755)
    else:
        monkeypatch.setattr(git_index, "install_index", fail_publication)
    client = GitClient(make_studio, repo)
    status = client.post("status")
    response = client.client.post(
        client.url + "/action",
        json={"version": status["version"], "action": "merge", "target": target},
    )
    assert response.status_code == 409, response.text
    after = client.post("status")
    if failure == "hook":
        assert (index.parent / "hook-index").exists()
        assert "인덱스" in response.json()["error"]["message"]
        assert after["head"] == target
    elif failure == "save":
        (saved,) = index.parent.glob("ssd-git-*/index")
        assert str(saved) in response.json()["error"]["message"]
        assert b"feature" in saved.read_bytes()
        assert after["head"] == target
    else:
        expected = {"concurrent": external, "roundtrip": target, "pending": target, "auto": target}
        assert after["head"] == expected.get(failure, status["head"])
        assert list((repo / ".git").glob("ssd-merge-index-*"))
    assert after["branch"] == ("same" if failure == "retarget" else "main")
    assert after["operation"] == ("" if failure == "install" else "merge-recovery")
    assert index.read_bytes() == original_index
    assert (repo / "feature").read_bytes() == b"feature"
    assert not (repo / ".git/index.lock").exists()


def test_named_merge_pins_the_annotated_tag_when_its_ref_moves(
    make_studio: StudioFactory, repo: Path, run_git: GitRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    configure(repo, run_git)
    run_git(repo, "switch", "-c", "topic")
    (repo / "feature").write_bytes(b"feature")
    run_git(repo, "add", "feature")
    run_git(repo, "commit", "-qm", "feature")
    run_git(repo, "-c", "tag.gpgsign=false", "tag", "-a", "reviewed", "-m", "reviewed")
    tag = run_git(repo, "rev-parse", "refs/tags/reviewed").strip()
    selected = run_git(repo, "rev-parse", "HEAD").strip()
    run_git(repo, "commit", "--allow-empty", "-qm", "unreviewed")
    newer = run_git(repo, "rev-parse", "HEAD").strip()
    run_git(repo, "switch", "main")
    run_action = git_studio.ProjectService.run_git_action

    async def update_source_before_merge(self, project_id, root, *args, **kwargs):
        if args[0] == "merge":
            assert args[-1] == tag
            run_git(repo, "update-ref", "refs/tags/reviewed", newer)
        return await run_action(self, project_id, root, *args, **kwargs)

    monkeypatch.setattr(git_studio.ProjectService, "run_git_action", update_source_before_merge)
    client = GitClient(make_studio, repo)
    status = client.post("status")
    response = client.client.post(
        client.url + "/action",
        json={"version": status["version"], "action": "merge", "target": "refs/tags/reviewed"},
    )
    assert response.status_code == 200, response.text
    ancestors = run_git(repo, "rev-list", "HEAD").splitlines()
    assert selected in ancestors
    assert newer not in ancestors
    assert (repo / "feature").read_bytes() == b"feature"


def test_detached_merge_recovery_does_not_rewind_a_newly_attached_branch(
    make_studio: StudioFactory, repo: Path, run_git: GitRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    configure(repo, run_git)
    run_git(repo, "switch", "-c", "topic")
    (repo / "feature").write_bytes(b"feature")
    run_git(repo, "add", "feature")
    run_git(repo, "commit", "-qm", "feature")
    target = run_git(repo, "rev-parse", "HEAD").strip()
    run_git(repo, "switch", "--detach", "main")
    recover = git_studio.GitStudioService._recover_merge

    def fail_publication(_alternate: Path, _index: Path) -> None:
        raise PermissionError("Index open in another application")

    async def attach_before_recovery(self, project, root, state, reflog):
        run_git(repo, "symbolic-ref", "HEAD", "refs/heads/topic")
        await recover(self, project, root, state, reflog)

    monkeypatch.setattr(git_index, "install_index", fail_publication)
    monkeypatch.setattr(git_studio.GitStudioService, "_recover_merge", attach_before_recovery)
    client = GitClient(make_studio, repo)
    state = client.post("status")
    response = client.client.post(
        client.url + "/action",
        json={"version": state["version"], "action": "merge", "target": target},
    )
    assert response.status_code == 409, response.text
    assert run_git(repo, "symbolic-ref", "--short", "HEAD").strip() == "topic"
    assert run_git(repo, "rev-parse", "topic").strip() == target
    assert list((repo / ".git").glob("ssd-merge-index-*"))


@pytest.mark.parametrize("phase", ["checkout", "publish", "roundtrip"])
def test_merge_rejects_ref_only_receiver_move(
    make_studio: StudioFactory,
    repo: Path,
    run_git: GitRunner,
    monkeypatch: pytest.MonkeyPatch,
    phase: str,
) -> None:
    configure(repo, run_git)
    run_git(repo, "switch", "-c", "topic")
    (repo / "feature").write_bytes(b"feature")
    run_git(repo, "add", "feature")
    run_git(repo, "commit", "-qm", "feature")
    target = run_git(repo, "rev-parse", "HEAD").strip()
    run_git(repo, "switch", "main")
    base = run_git(repo, "rev-parse", "HEAD").strip()
    external = run_git(
        repo, "commit-tree", "HEAD^{tree}", "-p", base, "-m", "external change"
    ).strip()
    run_action = git_studio.ProjectService.run_git_action

    async def move_receiver(self, project_id, root, *args, **kwargs):
        if phase == "checkout" and args[0] == "merge":
            run_git(repo, "update-ref", "refs/heads/main", external, base)
        if phase in ("publish", "roundtrip") and b"verify HEAD " in (kwargs.get("data") or b""):
            run_git(repo, "update-ref", "refs/heads/main", external, target)
            if phase == "roundtrip":
                run_git(repo, "update-ref", "refs/heads/main", target, external)
        return await run_action(self, project_id, root, *args, **kwargs)

    monkeypatch.setattr(git_studio.ProjectService, "run_git_action", move_receiver)
    client = GitClient(make_studio, repo)
    status = client.post("status")
    response = client.client.post(
        client.url + "/action",
        json={"version": status["version"], "action": "merge", "target": target},
    )
    assert response.status_code == 409, response.text
    assert client.post("status")["head"] == (target if phase == "roundtrip" else external)
    assert (repo / "feature").exists() == (phase != "checkout")
    if phase == "roundtrip":
        (saved,) = (repo / ".git").glob("ssd-merge-index-*")
        assert str(saved) in response.json()["error"]["message"]
    assert not run_git(repo, "ls-files", "feature").strip()


@pytest.mark.parametrize("other_merge", [False, True, "move-failed"])
def test_merge_keeps_old_index_when_existing_hook_vetoes_fast_forward(
    make_studio: StudioFactory,
    repo: Path,
    run_git: GitRunner,
    monkeypatch: pytest.MonkeyPatch,
    other_merge: bool | str,
    git: str,
) -> None:
    configure(repo, run_git)
    run_git(repo, "switch", "-c", "topic")
    (repo / "feature").write_bytes(b"feature")
    run_git(repo, "add", "feature")
    run_git(repo, "commit", "-qm", "feature")
    target = run_git(repo, "rev-parse", "HEAD").strip()
    run_git(repo, "switch", "main")
    hook = repo / ".git/hooks/reference-transaction"
    metadata = repo / ".git"
    save = git_index.save_merge_result

    def concurrent_merge(alternate: Path, index: Path) -> Path:
        saved = save(alternate, index)
        (metadata / "MERGE_HEAD").write_bytes(target.encode() + b"\n")
        (metadata / "MERGE_MSG").write_bytes(b"external merge")
        return saved

    if other_merge == "move-failed":
        replace = os.replace

        def fail_move(source, destination):
            if Path(destination).name.startswith("ssd-merge-index-"):
                raise PermissionError("Cannot move result")
            replace(source, destination)

        monkeypatch.setattr(os, "replace", fail_move)
    elif other_merge:
        monkeypatch.setattr(git_index, "save_merge_result", concurrent_merge)
    hook.write_bytes(
        b'#!/bin/sh\nif test "$1" = prepared; then\n'
        b"  while read -r old new ref; do\n"
        b'    if test "$ref" = refs/heads/main; then exit 1; fi\n'
        b"  done\nfi\nexit 0\n"
    )
    hook.chmod(0o755)
    client = GitClient(make_studio, repo)
    state = client.post("status")
    response = client.client.post(
        client.url + "/action",
        json={"version": state["version"], "action": "merge", "target": target},
    )
    assert response.status_code == 409, response.text
    assert client.post("status")["head"] == state["head"]
    assert (repo / "feature").read_bytes() == b"feature"
    assert not run_git(repo, "ls-files", "feature").strip()
    if other_merge == "move-failed":
        assert client.post("status")["operation"] == "merge-recovery"
        (saved,) = metadata.glob("ssd-git-*/index")
    else:
        (saved,) = metadata.glob("ssd-merge-index-*")
    assert str(saved) in response.json()["error"]["message"]
    assert not (metadata / "index.lock").exists()
    result = subprocess.check_output(
        [git, "show", ":feature"], cwd=repo, env={**os.environ, "GIT_INDEX_FILE": str(saved)}
    )
    assert result == b"feature"
    if other_merge is True:
        assert (metadata / "MERGE_HEAD").read_bytes().strip() == target.encode()
        assert (metadata / "MERGE_MSG").read_bytes() == b"external merge"


@pytest.mark.parametrize("failure", ["none", "publication", "concurrent", "retarget", "abort"])
def test_unborn_merge_prepares_receiver_before_checkout(
    make_studio: StudioFactory,
    repo: Path,
    run_git: GitRunner,
    git: str,
    monkeypatch: pytest.MonkeyPatch,
    failure: str,
) -> None:
    configure(repo, run_git)
    run_git(repo, "branch", "topic")
    target = run_git(repo, "rev-parse", "topic").strip()
    run_git(repo, "switch", "--orphan", "unborn")
    if failure == "abort":
        index = repo / ".git/index"
        index.unlink(missing_ok=True)
        publish = git_reset.GitReset._publish

        def abort_after_publication(self):
            publish(self)
            assert index.exists()
            raise GitError("Abort after first index publication")

        monkeypatch.setattr(git_reset.GitReset, "_publish", abort_after_publication)

    def fail_publication(_alternate: Path, _index: Path) -> None:
        raise PermissionError("Index open in another application")

    run_action = git_studio.ProjectService.run_git_action

    async def create_before_prepare(self, project_id, root, *args, **kwargs):
        if failure == "concurrent" and b"update HEAD " in (kwargs.get("data") or b""):
            run_git(repo, "update-ref", "refs/heads/unborn", target)
        if failure == "retarget" and "checkout" in args:
            result = await asyncio.to_thread(
                subprocess.run,
                [git, "-C", str(repo), "symbolic-ref", "HEAD", "refs/heads/other-unborn"],
                capture_output=True,
                check=False,
            )
            assert result.returncode and b"HEAD.lock" in result.stderr
        return await run_action(self, project_id, root, *args, **kwargs)

    if failure == "publication":
        monkeypatch.setattr(git_index, "install_index", fail_publication)
    if failure in ("concurrent", "retarget"):
        monkeypatch.setattr(git_studio.ProjectService, "run_git_action", create_before_prepare)
    client = GitClient(make_studio, repo)
    state = client.post("status")
    assert not state["head"]
    response = client.client.post(
        client.url + "/action",
        json={"version": state["version"], "action": "merge", "target": "refs/heads/topic"},
    )
    assert response.status_code == (200 if failure in ("none", "retarget") else 409), response.text
    if failure == "abort":
        assert not (repo / ".git/index").exists()
        assert "ssd-reset-index-" not in response.text
    assert client.post("status")["head"] == ("" if failure in ("publication", "abort") else target)
    assert run_git(repo, "symbolic-ref", "--short", "HEAD").strip() == "unborn"
    assert (repo / "README.md").exists() == (failure != "concurrent")


def test_merge_respects_reference_transaction_executable_on_windows(
    make_studio: StudioFactory, repo: Path, run_git: GitRunner
) -> None:
    where = shutil.which("where.exe") if os.name == "nt" else None
    if where is None:
        pytest.skip("Windows executable hook unavailable")
    configure(repo, run_git)
    run_git(repo, "switch", "-c", "topic")
    (repo / "feature").write_bytes(b"feature")
    run_git(repo, "add", "feature")
    run_git(repo, "commit", "-qm", "feature")
    target = run_git(repo, "rev-parse", "HEAD").strip()
    run_git(repo, "switch", "main")
    # where.exe rejects the hook phase because it cannot find a file by that name.
    hook = repo / ".git/hooks/reference-transaction.exe"
    shutil.copyfile(where, hook)
    client = GitClient(make_studio, repo)
    state = client.post("status")
    response = client.client.post(
        client.url + "/action",
        json={"version": state["version"], "action": "merge", "target": target},
    )
    assert response.status_code == 409, response.text
    assert client.post("status")["head"] == state["head"]
    assert not (repo / "feature").exists()

    for phase in ("preparing", "prepared", "committed"):
        (repo / phase).touch()
    state = client.post("status")
    result = client.post("action", version=state["version"], action="merge", target=target)
    assert str(repo / "prepared") in result["output"]
    assert client.post("status")["head"] == target


@pytest.mark.parametrize("restart", [True, False])
def test_merge_publishes_index_when_successful_summary_exceeds_output_limit(
    make_studio: StudioFactory,
    repo: Path,
    run_git: GitRunner,
    monkeypatch: pytest.MonkeyPatch,
    restart: bool,
) -> None:
    configure(repo, run_git)
    filename = "feature-with-a-name-long-enough-to-exceed-the-output-limit.txt"
    path = repo / filename
    middle = "".join(f"line {number}\n" for number in range(20))
    path.write_text(f"first\n{middle}last\n", encoding="utf-8")
    run_git(repo, "add", filename)
    run_git(repo, "commit", "-qm", "common")
    run_git(repo, "switch", "-c", "topic")
    path.write_text(f"first\n{middle}topic\n", encoding="utf-8")
    run_git(repo, "commit", "-qam", "feature")
    target = run_git(repo, "rev-parse", "HEAD").strip()
    run_git(repo, "switch", "main")
    path.write_text(f"main\n{middle}last\n", encoding="utf-8")
    run_git(repo, "commit", "-qam", "main change")
    run_git(repo, "config", "branch.main.mergeOptions", "--no-commit")
    bounded_git = projects._run_bounded_git

    async def cap_merge_output(args, cwd, env, limit, data, **kwargs):
        result = await bounded_git(args, cwd, env, 32 if "merge" in args else limit, data, **kwargs)
        if restart and "merge" in args:
            marker = repo / ".git/AUTO_MERGE"
            replacement = marker.with_name("new-result")
            replacement.write_bytes(marker.read_bytes())
            replacement.replace(marker)
        return result

    monkeypatch.setattr(projects, "_run_bounded_git", cap_merge_output)
    client = GitClient(make_studio, repo)
    before = client.post("status")
    if restart:
        response = client.client.post(
            client.url + "/action",
            json={"version": before["version"], "action": "merge", "target": target},
        )
        assert response.status_code == 409
        assert client.post("status")["operation"] == "merge-recovery"
        assert not run_git(repo, "diff", "--cached", "--name-only")
        return
    result = client.post("action", version=before["version"], action="merge", target=target)
    after = client.post("status")
    assert "Auto-merging" in result["output"] and filename not in result["output"]
    assert after["head"] == before["head"]
    assert after["operation"] == "merge"
    assert run_git(repo, "show", f":{filename}") == f"main\n{middle}topic\n"


def test_merge_preview_and_selected_commit(
    make_studio: StudioFactory, repo: Path, run_git: GitRunner
) -> None:
    configure(repo, run_git)
    run_git(repo, "switch", "-c", "topic")
    for name in ("feature", "docs", "later"):
        (repo / f"{name}.txt").write_text(name, encoding="utf-8")
        run_git(repo, "add", ".")
        run_git(repo, "commit", "-qm", f"Add {name}")
    target = run_git(repo, "rev-parse", "HEAD^").strip()
    run_git(repo, "switch", "main")
    (repo / "README.md").write_bytes(b"main change\n")
    run_git(repo, "commit", "-qam", "Main change")

    git = GitClient(make_studio, repo)
    status = git.post("status")
    compare = {"kind": "merge", "base": status["head"], "oid": target}
    preview = git.post("diff", **compare)
    assert preview["files"] == ["docs.txt", "feature.txt"]
    assert {line.split("\t", 1)[1] for line in preview["message"].splitlines()} == {
        "Add feature",
        "Add docs",
    }
    patch = git.post("diff", **compare, path="feature.txt")["patch"]
    assert "+feature" in patch and "docs.txt" not in patch
    sequencer = repo / ".git/sequencer"
    sequencer.mkdir()
    response = git.client.post(
        git.url + "/action",
        json={"version": status["version"], "action": "merge", "target": target},
    )
    assert response.status_code == 409, response.text
    sequencer.rmdir()
    git.post("action", action="merge", target=target, version=status["version"])
    assert run_git(repo, "rev-parse", "HEAD^2").strip() == target
    assert (repo / "README.md").read_text().strip() == "main change"
    assert not (repo / "later.txt").exists()
    assert not git.post("diff", kind="merge", base=git.post("status")["head"], oid=target)[
        "message"
    ]


def test_merge_with_multiple_bases(
    make_studio: StudioFactory, repo: Path, run_git: GitRunner
) -> None:
    configure(repo, run_git)

    def commit(name: str, *parents: str) -> str:
        args = [arg for parent in parents for arg in ("-p", parent)]
        return run_git(repo, "commit-tree", "HEAD^{tree}", "-m", name, *args).strip()

    left, right = commit("left", "HEAD"), commit("right", "HEAD")
    run_git(repo, "update-ref", "refs/heads/main", commit("one", left, right))
    run_git(repo, "update-ref", "refs/heads/topic", commit("two", right, left))
    assert len(run_git(repo, "merge-base", "--all", "main", "topic").splitlines()) == 2
    (repo / ".git/info/exclude").write_bytes(b"private\n")
    (repo / "private").write_bytes(b"local")
    git = GitClient(make_studio, repo)
    git.act("merge", "refs/heads/topic")
    assert (repo / "private").read_bytes() == b"local"
    assert len(git.post("status")["commits"][0]["parents"]) == 2


def test_reject_embedded_repository(
    make_studio: StudioFactory, repo: Path, run_git: GitRunner
) -> None:
    run_git(repo, "clone", str(repo), "nested")
    git = GitClient(make_studio, repo)
    response = git.client.post(
        git.url + "/action", json={"version": git.post("status")["version"], "action": "stage-all"}
    )
    assert response.status_code == 409
    assert not run_git(repo, "ls-files", "nested")


def test_tracked_change_invalidates_discard(make_studio: StudioFactory, repo: Path) -> None:
    git = GitClient(make_studio, repo)
    path = repo / "README.md"
    path.write_bytes(b"first edit")
    version = git.post("status")["version"]
    timestamp = path.stat().st_mtime_ns
    path.write_bytes(b"later edit")
    os.utime(path, ns=(timestamp, timestamp))
    response = git.client.post(
        git.url + "/action", json={"version": version, "action": "discard", "target": path.name}
    )
    assert response.status_code == 409
    assert path.read_bytes() == b"later edit"


def test_resolve_delete(make_studio: StudioFactory, repo: Path, run_git: GitRunner) -> None:
    configure(repo, run_git)
    run_git(repo, "switch", "-c", "topic")
    run_git(repo, "rm", "README.md")
    run_git(repo, "commit", "-m", "delete")
    run_git(repo, "switch", "main")
    (repo / "README.md").write_bytes(b"ours")
    run_git(repo, "commit", "-am", "modify")
    git = GitClient(make_studio, repo)
    response = git.client.post(
        git.url + "/action",
        json={
            "version": git.post("status")["version"],
            "action": "merge",
            "target": "refs/heads/topic",
        },
    )
    assert response.status_code == 409
    assert git.post("status")["files"][0]["deleted_side"] == "theirs"
    git.act("theirs", "README.md")
    assert not (repo / "README.md").exists()
    assert git.post("status")["files"][0]["staged"] == "D"


def test_nested_modules(
    make_studio: StudioFactory, repo: Path, run_git: GitRunner, tmp_path: Path
) -> None:
    parent = tmp_path / "parent"
    nested = tmp_path / "nested"
    run_git(tmp_path, "clone", str(repo), str(parent))
    run_git(tmp_path, "clone", str(repo), str(nested))
    run_git(
        parent, "-c", "protocol.file.allow=always", "submodule", "add", str(nested), "vendor/inner"
    )
    run_git(parent, "commit", "-qm", "pin inner")
    run_git(repo, "-c", "protocol.file.allow=always", "submodule", "add", str(parent), "lib/outer")
    run_git(repo, "commit", "-qm", "pin outer")
    git = GitClient(make_studio, repo)
    git.repo = ["lib/outer"]
    assert not git.post("status")["modules"][0]["head"]
    before = git.repositories()
    assert [row["repo"] for row in before] == [[], ["lib/outer"], ["lib/outer", "vendor/inner"]]
    assert not before[-1]["initialized"] and not before[-1]["error"]
    assert not (repo / "lib/outer/vendor/inner/.git").exists()
    run_git(
        repo, "-c", "protocol.file.allow=always", "submodule", "update", "--init", "--recursive"
    )
    git.repo.append("vendor/inner")
    state = git.post("status")
    assert Path(state["root"]) == repo / "lib/outer/vendor/inner"
    assert not state["branch"]
    git.repo = []
    git.act("sync")
    git.repo = ["lib/outer", "vendor/inner"]
    inner = repo / "lib/outer/vendor/inner"
    (inner / "README.md").write_bytes(b"staged\n")
    run_git(inner, "add", "README.md")
    (inner / "README.md").write_bytes(b"working\n")
    (inner / "new").write_bytes(b"new\n")
    root, outer, leaf = git.repositories()
    assert root["changed"] == outer["changed"] == 0
    assert leaf["changed"] == 2
    assert leaf["staged"] == leaf["working"] == leaf["untracked"] == 1
    assert leaf["initialized"] and leaf["head"] == state["head"] and not leaf["branch"]
    git.act("branch", "inner-work")
    assert git.post("status")["branch"] == "inner-work"
    assert run_git(repo, "branch", "--show-current").strip() == "main"
    git.repo = []
    version = git.post("status")["version"]
    with (inner / ".git").open("r+", encoding="utf-8") as marker:
        marker.write(f"gitdir: {nested}/.git\n")
        marker.truncate()
    for endpoint, body in [
        ("status", {}),
        ("diff", {"kind": "working", "path": "lib/outer"}),
        ("action", {"action": "sync", "version": version}),
        ("action", {"action": "update", "version": version}),
    ]:
        response = git.client.post(git.url + "/" + endpoint, json=body)
        assert response.status_code == 409
        assert "저장소 밖" in response.json()["error"]["message"]


def test_untracked_change_invalidates_action(make_studio: StudioFactory, repo: Path) -> None:
    git = GitClient(make_studio, repo)
    new = repo / "new.txt"
    new.write_bytes(b"before")
    version = git.post("status")["version"]
    timestamp = new.stat().st_mtime_ns
    new.write_bytes(b"after!")
    os.utime(new, ns=(timestamp, timestamp))
    for action in ("stage", "stage-all", "stash"):
        response = git.client.post(
            git.url + "/action", json={"version": version, "action": action, "target": "new.txt"}
        )
        assert response.status_code == 409
    assert new.read_bytes() == b"after!"


@pytest.mark.parametrize("during_second", [False, True])
def test_untracked_change_while_reading(
    make_studio: StudioFactory, repo: Path, monkeypatch: pytest.MonkeyPatch, during_second: bool
) -> None:
    git = GitClient(make_studio, repo)
    new = repo / "untracked"
    new.write_bytes(b"before")
    if during_second:
        (repo / "z-last").write_bytes(b"second file")
    version = git.post("status")["version"]
    original = git_worktree._hash_file
    sizes: list[int] = []

    def changed(stream: io.BufferedReader, size: int, deadline: float) -> bytes:
        result = original(stream, size, deadline)
        sizes.append(size)
        if during_second and size == 6:
            return result
        timestamp = new.stat().st_mtime_ns
        new.write_bytes(b"after!")
        os.utime(new, ns=(timestamp, timestamp))
        return result

    monkeypatch.setattr(git_worktree, "_hash_file", changed)
    response = git.client.post(
        git.url + "/action", json={"version": version, "action": "stage-all"}
    )
    assert response.status_code == 409
    assert new.read_bytes() == b"after!"
    assert sizes == ([6, 11] if during_second else [6])


@pytest.mark.parametrize("action", ["stage-all", "stash"])
def test_new_file_during_snapshot(
    make_studio: StudioFactory, repo: Path, monkeypatch: pytest.MonkeyPatch, action: str
) -> None:
    git = GitClient(make_studio, repo)
    (repo / "reviewed").write_bytes(b"reviewed")
    version = git.post("status")["version"]
    original = git_worktree._worktree_version

    def new_file(root: Path, files: list[git_studio.GitFile], deadline: float) -> bytes:
        digest = original(root, files, deadline)
        (root / "late").write_bytes(b"late")
        return digest

    monkeypatch.setattr(git_worktree, "_worktree_version", new_file)
    response = git.client.post(git.url + "/action", json={"version": version, "action": action})
    assert response.status_code == 409
    assert "미추적 파일 목록" in response.json()["error"]["message"]


def test_add_module_checks_metadata(make_studio: StudioFactory, repo: Path) -> None:
    git = GitClient(make_studio, repo)
    (repo / ".git/modules/libs/widget").mkdir(parents=True)
    version = git.post("status")["version"]
    response = git.client.post(
        git.url + "/action",
        json={
            "version": version,
            "action": "add-module",
            "target": "libs/widget",
            "value": "https://example.invalid/widget.git",
        },
    )
    assert response.status_code == 409
    assert not (repo / ".gitmodules").exists()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows Job")
async def test_git_does_not_resume_without_job(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("ssd_studio.services._proc._win_job_for", lambda pid: None)
    with pytest.raises(OSError, match="Windows Job"):
        await _run_bounded_git(
            [sys.executable, "-I", "-c", "open('ran','w').close()"],
            str(tmp_path),
            dict(os.environ),
            100,
            None,
        )
    assert not (tmp_path / "ran").exists()


async def test_git_timeout_closes_descendant_pipes(tmp_path: Path) -> None:
    script = (
        "import subprocess,sys; "
        "subprocess.Popen([sys.executable,'-I','-c','import time; time.sleep(15)'])"
    )
    async with asyncio.timeout(6):
        with pytest.raises(TimeoutError):
            await _run_bounded_git(
                [sys.executable, "-I", "-c", script],
                str(tmp_path),
                dict(os.environ),
                100,
                None,
                seconds=1,
            )


def test_repository_error_is_local(
    make_studio: StudioFactory, repo: Path, run_git: GitRunner, tmp_path: Path
) -> None:
    source = tmp_path / "source"
    run_git(tmp_path, "clone", str(repo), str(source))
    run_git(repo, "-c", "protocol.file.allow=always", "submodule", "add", str(source), "working")
    oid = run_git(source, "rev-parse", "HEAD").strip()
    run_git(repo, "update-index", "--add", "--cacheinfo", f"160000,{oid},broken")
    (repo / "broken").mkdir()
    (repo / "broken/.git").write_text(f"gitdir: {source}/.git\n", encoding="utf-8")
    root, broken, working = GitClient(make_studio, repo).repositories()
    assert not root["error"]
    assert broken["error"] and not broken["initialized"]
    assert working["repo"] == ["working"] and working["branch"] == "main"


def test_init(make_studio: StudioFactory, tmp_path: Path, run_git: GitRunner) -> None:
    folder = tmp_path / "empty"
    folder.mkdir()
    git = GitClient(make_studio, folder)
    git.post("action", action="init", version="")
    configure(folder, run_git)
    (folder / "first").write_bytes(b"one\n")
    git.act("stage", "first")
    git.act("unstage", "first")
    git.act("stage-all")
    git.act("commit", value="first")
    assert git.post("status")["head"]


def test_rejected_merge_with_unchanged_index_cannot_continue(
    make_studio: StudioFactory, repo: Path, run_git: GitRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = GitClient(make_studio, repo)
    before = client.post("status")
    run_action = projects.ProjectService.run_git_action

    async def interrupt(self, project, root, *args, **kwargs):
        if args[0] == "merge":
            (repo / ".git/MERGE_HEAD").write_bytes(before["head"].encode() + b"\n")
            raise GitError("Merge stopped before writing index")
        return await run_action(self, project, root, *args, **kwargs)

    monkeypatch.setattr(projects.ProjectService, "run_git_action", interrupt)
    response = client.client.post(
        client.url + "/action",
        json={"version": before["version"], "action": "merge", "target": before["head"]},
    )
    assert response.status_code == 409
    assert client.post("status")["operation"] == "merge-recovery"
    assert run_git(repo, "rev-parse", "HEAD").strip() == before["head"]


@pytest.mark.parametrize("disk_full", [False, True])
def test_unpublished_conflicts_cannot_be_committed_from_old_index(
    make_studio: StudioFactory,
    repo: Path,
    run_git: GitRunner,
    monkeypatch: pytest.MonkeyPatch,
    disk_full: bool,
) -> None:
    configure(repo, run_git)
    run_git(repo, "switch", "-c", "topic")
    (repo / "README.md").write_bytes(b"theirs\n")
    run_git(repo, "commit", "-am", "topic")
    run_git(repo, "switch", "main")
    (repo / "README.md").write_bytes(b"ours\n")
    run_git(repo, "commit", "-am", "main")
    client = GitClient(make_studio, repo)
    before = client.post("status")

    def fail_publication(alternate, index):
        raise PermissionError("Index in use")

    touch = Path.touch

    def fail_marker(path, *args, **kwargs):
        if path.name.startswith("ssd-merge-unpublished-"):
            raise OSError("No space left")
        touch(path, *args, **kwargs)

    if disk_full:
        monkeypatch.setattr(Path, "touch", fail_marker)
    monkeypatch.setattr(git_index, "install_index", fail_publication)
    response = client.client.post(
        client.url + "/action",
        json={"version": before["version"], "action": "merge", "target": "refs/heads/topic"},
    )
    assert response.status_code == 409
    (saved,) = (repo / ".git").glob("ssd-merge-index-*")
    assert str(saved) in response.json()["error"]["message"]
    pending = client.post("status")
    assert pending["operation"] == "merge-recovery"
    assert bool(list((repo / ".git").glob("ssd-merge-unpublished-*"))) != disk_full
    assert (repo / ".git/ssd-merge-pending").exists() == disk_full
    client = GitClient(make_studio, repo)
    assert client.post("status")["operation"] == "merge-recovery"
    for action in ("commit", "continue", "abort", "stash", "discard", "stage-all"):
        response = client.client.post(
            client.url + "/action",
            json={
                "version": pending["version"],
                "action": action,
                "value": "unsafe",
                "target": "README.md" if action == "discard" else "",
            },
        )
        assert response.status_code == 409
    assert run_git(repo, "rev-parse", "HEAD").strip() == before["head"]
    assert (repo / ".git/MERGE_HEAD").exists()
    run_git(repo, "merge", "--quit")
    after = client.post("status")
    assert after["operation"] == ("merge-recovery" if disk_full else "")
    if disk_full:
        response = client.client.post(
            client.url + "/action",
            json={"version": after["version"], "action": "merge", "target": "refs/heads/topic"},
        )
        assert response.status_code == 409
        assert "복구" in response.json()["error"]["message"]
        assert (repo / ".git/ssd-merge-pending").exists()
    assert saved.exists()


@pytest.mark.parametrize(
    "change", ["replace", "restart", "quit", "squash", "quoted", "during", "negated", "late", "ref"]
)
def test_merge_checks_merge_head_before_publication(
    make_studio: StudioFactory,
    repo: Path,
    run_git: GitRunner,
    monkeypatch: pytest.MonkeyPatch,
    change: str,
    git: str,
) -> None:
    configure(repo, run_git)
    base = run_git(repo, "rev-parse", "HEAD").strip()
    run_git(repo, "switch", "-c", "topic")
    (repo / "README.md").write_bytes(b"theirs\n")
    run_git(repo, "commit", "-am", "topic")
    run_git(repo, "switch", "main")
    (repo / "README.md").write_bytes(b"ours\n")
    run_git(repo, "commit", "-am", "main")
    client = GitClient(make_studio, repo)
    before = client.post("status")
    merge_head = repo / ".git/MERGE_HEAD"
    original = (repo / ".git/index").read_bytes()
    if change == "ref":
        prepare = git_studio._prepare_merge_hooks

        def intercept(hooks, original):
            prepare(hooks, original)
            guard = hooks / "reference-transaction"
            guard.write_bytes(
                guard.read_bytes().replace(
                    b"#!/bin/sh\n",
                    b'#!/bin/sh\nif test "$1" = committed && test -f .git/AUTO_MERGE; then\n'
                    b"cp .git/AUTO_MERGE .git/other && mv .git/other .git/AUTO_MERGE\nfi\n",
                )
            )

        monkeypatch.setattr(git_studio, "_prepare_merge_hooks", intercept)
    if change == "squash":
        run_git(repo, "config", "branch.main.mergeOptions", "--squash")
    elif change == "quoted":
        run_git(repo, "config", "branch.main.mergeOptions", '"--squash"')
    elif change == "negated":
        run_git(repo, "config", "branch.main.mergeOptions", "--squash --no-squash")
    elif change == "during":
        install = git_index.install_index

        def quit_during_install(alternate: Path, index: Path) -> None:
            run_git(repo, "merge", "--quit")
            install(alternate, index)

        monkeypatch.setattr(git_index, "install_index", quit_during_install)
    run_action = projects.ProjectService.run_git_action

    async def replace_head(self, project, root, *args, **kwargs):
        if change in ("quit", "negated", "restart") and args[0] == "merge":
            try:
                return await run_action(self, project, root, *args, **kwargs)
            finally:
                run_git(repo, "merge", "--quit")
                if change == "restart":
                    other = repo / ".git/other-index"
                    other.write_bytes(original)
                    env = {**os.environ, "GIT_INDEX_FILE": str(other)}
                    await asyncio.to_thread(
                        subprocess.run,
                        [git, "checkout-index", "-afu"],
                        cwd=repo,
                        env=env,
                        check=True,
                    )
                    result = await asyncio.to_thread(
                        subprocess.run, [git, "merge", "topic"], cwd=repo, env=env
                    )
                    assert result.returncode == 1
                    assert merge_head.exists()
        if change == "replace" and b"verify HEAD " in (kwargs.get("data") or b""):
            merge_head.write_bytes(base.encode() + b"\n")
        if change == "late" and b"verify HEAD " in (kwargs.get("data") or b""):
            result = await run_action(self, project, root, *args, **kwargs)
            run_git(repo, "merge", "--quit")
            return result
        return await run_action(self, project, root, *args, **kwargs)

    monkeypatch.setattr(projects.ProjectService, "run_git_action", replace_head)
    response = client.client.post(
        client.url + "/action",
        json={"version": before["version"], "action": "merge", "target": "refs/heads/topic"},
    )
    assert response.status_code == 409
    if change in ("squash", "quoted"):
        assert not merge_head.exists()
        assert run_git(repo, "ls-files", "-u")
        assert not (repo / ".git/ssd-merge-pending").exists()
        return
    if change in ("during", "late"):
        assert client.post("status")["operation"] == "merge-recovery"
        assert run_git(repo, "ls-files", "-u")
        saved = next((repo / ".git").glob("ssd-git-*/original-index"))
        assert saved.read_bytes() == original
        assert str(saved) in response.json()["error"]["message"]
        return
    if change == "replace":
        assert merge_head.read_bytes().strip() == base.encode()
    elif change in ("restart", "ref"):
        assert merge_head.read_text().strip() == run_git(repo, "rev-parse", "topic").strip()
    else:
        assert not merge_head.exists()
    assert not run_git(repo, "ls-files", "-u")
    assert client.post("status")["operation"] == "merge-recovery"
    assert list((repo / ".git").glob("ssd-merge-index-*"))


def test_squash_with_only_a_merge_commit_in_the_range(
    make_studio: StudioFactory, repo: Path, run_git: GitRunner
) -> None:
    configure(repo, run_git)
    run_git(repo, "commit", "--allow-empty", "-qm", "base")
    (repo / "feature").write_bytes(b"new")
    run_git(repo, "add", "feature")
    tree = run_git(repo, "write-tree").strip()
    merge = run_git(repo, "commit-tree", tree, "-p", "HEAD", "-p", "HEAD^", "-m", "merge").strip()
    run_git(repo, "restore", "--staged", "--worktree", "feature")
    run_git(repo, "config", "branch.main.mergeOptions", "--squash")
    GitClient(make_studio, repo).act("merge", merge)
    assert run_git(repo, "show", ":feature") == "new"


def test_fast_forward_squash_preserves_unrelated_staged_entries(
    make_studio: StudioFactory, repo: Path, run_git: GitRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Even a single raw diff record exceeds this capture budget.
    review = projects.ProjectService.run_review_git

    async def small_capture(self, root, *args, **kwargs):
        if args[0] == "diff-index":
            kwargs["limit"] = 16
        return await review(self, root, *args, **kwargs)

    monkeypatch.setattr(projects.ProjectService, "run_review_git", small_capture)
    configure(repo, run_git)
    run_git(repo, "switch", "-c", "topic")
    (repo / "feature").write_bytes(b"new")
    run_git(repo, "add", "feature")
    run_git(repo, "commit", "-qm", "topic")
    run_git(repo, "switch", "main")
    (repo / "README.md").write_bytes(b"staged")
    run_git(repo, "add", "README.md")
    (repo / "README.md").write_bytes(b"unstaged")
    run_git(repo, "config", "branch.main.mergeOptions", "--squash")
    GitClient(make_studio, repo).act("merge", "refs/heads/topic")
    assert run_git(repo, "show", ":feature") == "new"
    assert run_git(repo, "show", ":README.md") == "staged"
    assert (repo / "README.md").read_bytes() == b"unstaged"


@pytest.mark.parametrize(
    "change",
    [
        "none",
        "rewrite",
        "replace",
        "install",
        "early",
        "foreign",
        "same",
        "diverged",
        "in-place",
        "mailmap",
    ],
)
def test_squash_keeps_its_own_message(
    make_studio: StudioFactory,
    repo: Path,
    run_git: GitRunner,
    change: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    configure(repo, run_git)
    run_git(repo, "switch", "-c", "topic")
    (repo / "feature").write_bytes(b"new")
    run_git(repo, "add", "feature")
    run_git(repo, "commit", "-qm", "topic")
    run_git(repo, "switch", "main")
    if change in ("same", "diverged", "in-place"):
        run_git(repo, "commit", "--allow-empty", "-qm", "diverge")
    if change == "mailmap":
        run_git(repo, "config", "log.mailmap", "true")
        email = run_git(repo, "log", "-1", "--format=%ae", "topic").strip()
        (repo / ".mailmap").write_bytes(f"Mapped <mapped@example.org> <{email}>\n".encode())
        assert "Mapped" in run_git(repo, "log", "-1", "--pretty=medium", "topic")
    if change != "foreign":
        run_git(repo, "config", "branch.main.mergeOptions", "--squash")
    hook = repo / ".git/hooks/post-merge"
    if change == "install":

        def fail_install(*args):
            raise PermissionError

        monkeypatch.setattr(git_index, "install_index", fail_install)
    if change == "early":
        prepare = git_studio._prepare_merge_hooks

        def intercept(hooks, original):
            prepare(hooks, original)
            guard = hooks / "post-merge"
            guard.write_bytes(
                guard.read_bytes().replace(
                    b"#!/bin/sh\n", b"#!/bin/sh\necho external > .git/SQUASH_MSG\n"
                )
            )

        monkeypatch.setattr(git_studio, "_prepare_merge_hooks", intercept)
    update = {
        "none": "",
        "diverged": "",
        "mailmap": "",
        "foreign": "echo external > .git/SQUASH_MSG",
        "same": "cp .git/AUTO_MERGE .git/restart && mv .git/restart .git/AUTO_MERGE",
        "in-place": "git rev-parse HEAD^{tree} > .git/AUTO_MERGE",
        "install": "",
        "early": "",
        "rewrite": "echo external > .git/SQUASH_MSG",
        "replace": "echo external > .git/new && mv .git/new .git/SQUASH_MSG",
    }
    hook.write_bytes(("#!/bin/sh\necho ran > .git/called\n" + update[change] + "\n").encode())
    hook.chmod(0o755)
    client = GitClient(make_studio, repo)
    response = client.client.post(
        client.url + "/action",
        json={
            "version": client.post("status")["version"],
            "action": "merge",
            "target": "refs/heads/topic",
        },
    )
    assert (repo / ".git/called").exists()
    if change in ("none", "diverged", "mailmap"):
        assert response.status_code == 200
        assert run_git(repo, "show", ":feature") == "new"
    else:
        assert response.status_code == 409
        if change not in ("install", "same", "in-place"):
            assert (repo / ".git/SQUASH_MSG").read_bytes().strip() == b"external"
        assert client.post("status")["operation"] == "merge-recovery"
        assert not run_git(repo, "ls-files", "feature")


@pytest.mark.parametrize("failure", ["late-error", "eof", "metadata", "squash", "squash-quit"])
def test_merge_uncertain_publication_preserves_both_indexes(
    make_studio: StudioFactory,
    repo: Path,
    run_git: GitRunner,
    monkeypatch: pytest.MonkeyPatch,
    failure: str,
) -> None:
    configure(repo, run_git)
    run_git(repo, "switch", "-c", "topic")
    (repo / "feature").write_bytes(b"new")
    run_git(repo, "add", "feature")
    run_git(repo, "commit", "-qm", "topic")
    run_git(repo, "switch", "main")
    if failure.startswith("squash"):
        run_git(repo, "config", "branch.main.mergeOptions", "--squash")
    index = repo / ".git/index"
    original = index.read_bytes()
    run_action = projects.ProjectService.run_git_action
    run_git_command = projects.ProjectService._run_git

    async def lose_ack(self, cwd, *args, **kwargs):
        result = await run_git_command(self, cwd, *args, **kwargs)
        if b"verify HEAD " in (kwargs.get("data") or b""):
            receipt = kwargs.get("ref_receipt")
            if receipt is not None:
                receipt.committed = False
        return result

    async def interrupt(self, project, root, *args, **kwargs):
        result = await run_action(self, project, root, *args, **kwargs)
        if failure.startswith("squash") and args[0] == "merge":
            if failure == "squash-quit":
                (index.parent / "SQUASH_MSG").unlink()
            raise GitError("Interrupted after squash")
        if b"verify HEAD " in (kwargs.get("data") or b""):
            if failure == "late-error":
                raise GitError("No acknowledgement")
            (index.parent / "MERGE_HEAD").write_bytes(b"0" * 40 + b"\n")
        return result

    if failure == "eof":
        monkeypatch.setattr(projects.ProjectService, "_run_git", lose_ack)
    else:
        monkeypatch.setattr(projects.ProjectService, "run_git_action", interrupt)
    client = GitClient(make_studio, repo)
    response = client.client.post(
        client.url + "/action",
        json={
            "version": client.post("status")["version"],
            "action": "merge",
            "target": "refs/heads/topic",
        },
    )
    assert response.status_code == 409
    assert client.post("status")["operation"] == "merge-recovery"
    if failure.startswith("squash"):
        assert index.read_bytes() == original
        saved = next(index.parent.glob("ssd-merge-index-*"))
        assert b"feature" in saved.read_bytes()
    else:
        assert b"feature" in index.read_bytes()
        saved = next(index.parent.glob("ssd-git-*/original-index"))
        assert saved.read_bytes() == original
    assert str(saved) in response.json()["error"]["message"]


@pytest.mark.parametrize("intent", [False, True])
def test_interrupted_merge_distinguishes_intent_from_stat_refresh(
    make_studio: StudioFactory,
    repo: Path,
    run_git: GitRunner,
    monkeypatch: pytest.MonkeyPatch,
    intent: bool,
    git: str,
) -> None:
    if intent:
        (repo / "empty").touch()
        run_git(repo, "add", "-N", "empty")
    client = GitClient(make_studio, repo)
    status = client.post("status")
    run_action = projects.ProjectService.run_git_action

    async def refresh(self, project, root, *args, **kwargs):
        if args[0] == "merge":
            name = "empty" if intent else "README.md"
            (repo / name).touch()
            await asyncio.to_thread(
                subprocess.run,
                [git, "add", name],
                check=True,
                cwd=repo,
                env={**os.environ, "GIT_INDEX_FILE": str(kwargs["index_file"])},
            )
            raise GitError("Interrupted")
        return await run_action(self, project, root, *args, **kwargs)

    monkeypatch.setattr(projects.ProjectService, "run_git_action", refresh)
    response = client.client.post(
        client.url + "/action",
        json={"version": status["version"], "action": "merge", "target": status["head"]},
    )
    assert response.status_code == 409
    assert (repo / ".git/ssd-merge-pending").exists() is intent
    assert bool(list((repo / ".git").glob("ssd-merge-index-*"))) is intent


@pytest.mark.parametrize("nested_tag", [False, True])
def test_resolve_and_continue(
    make_studio: StudioFactory, repo: Path, run_git: GitRunner, nested_tag: bool
) -> None:
    configure(repo, run_git)
    git = GitClient(make_studio, repo)
    run_git(repo, "switch", "-c", "topic")
    (repo / "README.md").write_bytes(b"theirs\n")
    run_git(repo, "commit", "-am", "topic")
    run_git(repo, "switch", "main")
    (repo / "README.md").write_bytes(b"ours\n")
    run_git(repo, "commit", "-am", "main")
    status = git.post("status")
    target = "refs/heads/topic"
    if nested_tag:
        run_git(repo, "-c", "tag.gpgsign=false", "tag", "-a", "inner", "-m", "inner", "topic")
        run_git(repo, "-c", "tag.gpgsign=false", "tag", "-a", "outer", "-m", "outer", "inner")
        target = "refs/tags/outer"
        status = git.post("status")
    response = git.client.post(
        git.url + "/action",
        json={"version": status["version"], "action": "merge", "target": target},
    )
    assert response.status_code == 409
    conflict = git.post("status")
    assert git.repositories()[0]["conflicts"] == 1
    assert conflict["operation"] == "merge" and conflict["files"][0]["conflict"]
    response = git.client.post(
        git.url + "/action",
        json={
            "version": conflict["version"],
            "action": "reset",
            "target": status["head"],
            "value": "hard",
        },
    )
    assert response.status_code == 409
    git.act("theirs", "README.md")
    git.act("stage", "README.md")
    git.act("continue")
    after = git.post("status")
    assert not after["operation"] and not after["files"]
    assert len(after["commits"][0]["parents"]) == 2
    assert "+theirs" in git.post("diff", kind="commit", oid=after["head"])["patch"]
    git.act("switch", "topic")
    git.act("rebase", "refs/heads/main")
    assert git.post("status")["head"] == after["head"]


@pytest.mark.parametrize("submitted", [False, True])
def test_mixed_reset_interrupted_after_index_install(
    make_studio: StudioFactory,
    repo: Path,
    run_git: GitRunner,
    monkeypatch: pytest.MonkeyPatch,
    submitted: bool,
) -> None:
    target = run_git(repo, "rev-parse", "HEAD").strip()
    readme = repo / "README.md"
    readme.write_bytes(b"staged\n")
    run_git(repo, "add", "README.md")
    readme.write_bytes(b"working\n")
    client = GitClient(make_studio, repo)
    version = client.post("status")["version"]
    metadata = repo / ".git"
    index = metadata / "index"
    original = index.read_bytes()
    run_action = projects.ProjectService.run_git_action

    async def interrupt(self, project_id, root, *args, **kwargs):
        callback = kwargs.get("before_ref_commit")
        if callback is not None:

            async def abort():
                await callback()
                assert index.read_bytes() != original
                assert not kwargs["ref_receipt"].submitted
                if submitted:
                    kwargs["ref_receipt"].submitted = True
                raise GitError("Interrupted ref transaction")

            kwargs["before_ref_commit"] = abort
        return await run_action(self, project_id, root, *args, **kwargs)

    monkeypatch.setattr(projects.ProjectService, "run_git_action", interrupt)
    response = client.client.post(
        client.url + "/action",
        json={"version": version, "action": "reset", "target": target, "value": "mixed"},
    )
    assert response.status_code == 409, response.text
    backups = list(metadata.glob("ssd-reset-index-*"))
    if submitted:
        (saved,) = backups
        assert saved.name in response.json()["error"]["message"]
        assert saved.read_bytes() == original
        assert run_git(repo, "show", ":README.md").strip() == "hello"
    else:
        assert "Interrupted ref transaction" in response.json()["error"]["message"]
        assert not backups
        assert index.read_bytes() == original
    assert readme.read_bytes() == b"working\n"
    assert not (metadata / "index.lock").exists()
    assert not list(metadata.glob("ssd-git-*"))


@pytest.mark.parametrize("mode", ["mixed", "hard"])
@pytest.mark.parametrize("submitted", [True, False], ids=["lost-ack", "backup-moved"])
async def test_reset_recovery_during_repeated_cancellation(
    mode: str,
    submitted: bool,
    state: StateStore,
    events: EventBus,
    git: str,
    repo: Path,
    run_git: GitRunner,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    readme = repo / "README.md"
    readme.write_bytes(b"staged\n")
    run_git(repo, "add", "README.md")
    readme.write_bytes(b"working\n")
    service = git_studio.GitStudioService(projects.ProjectService(state, events, git=git))
    project = service.projects.register(str(repo)).id
    workspace = workspace_id_for(repo)
    status = await service.status(project, workspace, git_studio.GitQuery())
    request = git_studio.GitAction(
        action="reset", target=status.head, value=mode, version=status.version
    )
    metadata = repo / ".git"
    index = metadata / "index"
    original = index.read_bytes()
    moved = metadata / "moved-index"

    async def interrupt(self, target, before_commit):
        await before_commit()
        assert self.phase == "published"
        self.receipt.submitted = submitted
        if not submitted:
            self.original.rename(moved)
        task.cancel("interrupted transaction")
        try:
            await asyncio.sleep(0)
        finally:
            asyncio.get_running_loop().call_soon(task.cancel, "disconnect")

    monkeypatch.setattr(git_reset.GitReset, "_reset_ref", interrupt)
    task = asyncio.create_task(service.action(project, workspace, request))
    with pytest.raises(git_studio.ConflictError, match="ssd-reset-index-") as caught:
        await task
    if submitted:
        (backup,) = metadata.glob("ssd-reset-index-*")
        assert str(backup) in str(caught.value)
        assert backup.read_bytes() == original
        assert isinstance(caught.value.__cause__, asyncio.CancelledError)
        assert caught.value.__cause__.args == ("interrupted transaction",)
    else:
        assert moved.read_bytes() == original
    assert index.is_file()
    assert run_git(repo, "show", ":README.md").strip() == "hello"
    if mode == "hard":
        (saved,) = metadata.glob("ssd-reset-recovery-*")
        assert (saved / "README.md").read_bytes() == b"working\n"
        assert str(saved) in str(caught.value)
        ref = "refs/ssd-studio/reset-recovery/" + saved.name.removeprefix("ssd-reset-recovery-")
        assert ref in str(caught.value)
        assert run_git(repo, "show", f"{ref}:README.md").strip() == "working"
    assert not (metadata / "index.lock").exists()


@pytest.mark.parametrize("fail_install", [False, True])
async def test_cancel_during_merge_publication_keeps_head_and_index_together(
    fail_install: bool,
    state: StateStore,
    events: EventBus,
    git: str,
    repo: Path,
    run_git: GitRunner,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    configure(repo, run_git)
    run_git(repo, "switch", "-c", "topic")
    (repo / "feature").write_bytes(b"feature")
    run_git(repo, "add", "feature")
    run_git(repo, "commit", "-qm", "feature")
    target = run_git(repo, "rev-parse", "HEAD").strip()
    run_git(repo, "switch", "main")
    service = git_studio.GitStudioService(projects.ProjectService(state, events, git=git))
    project = service.projects.register(str(repo)).id
    workspace = workspace_id_for(repo)
    status = await service.status(project, workspace, git_studio.GitQuery())
    request = git_studio.GitAction(action="merge", target=target, version=status.version)
    lock = repo / ".git/index.lock"
    method = "_recover_merge" if fail_install else "_publish_merge_index"
    finish = getattr(service, method)
    if fail_install:

        def fail_publication(alternate: Path, index: Path) -> None:
            raise PermissionError("Index open in another application")

        monkeypatch.setattr(git_index, "install_index", fail_publication)

    async def cancel_during_finish(*args):
        for _ in range(2):
            task.cancel()
            await asyncio.sleep(0)
            assert lock.exists()
        await finish(*args)

    monkeypatch.setattr(service, method, cancel_during_finish)
    task = asyncio.create_task(service.action(project, workspace, request))
    if fail_install:
        with pytest.raises(git_studio.ConflictError, match="병합 결과 인덱스"):
            await task
        assert run_git(repo, "rev-parse", "HEAD").strip() == status.head
        assert list((repo / ".git").glob("ssd-merge-index-*"))
        assert (repo / "feature").read_bytes() == b"feature"
        assert not run_git(repo, "diff", "--cached", "--name-only")
    else:
        with pytest.raises(asyncio.CancelledError):
            await task
        assert run_git(repo, "rev-parse", "HEAD").strip() == target
        assert run_git(repo, "show", ":feature") == "feature"
        assert not run_git(repo, "status", "--porcelain")
    assert not lock.exists()
