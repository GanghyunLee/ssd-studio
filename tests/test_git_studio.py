import asyncio
import io
import os
import sys
from pathlib import Path
from typing import Any

import pytest

from ssd_studio.services import git_studio
from ssd_studio.services.projects import _run_bounded_git, mask_git_urls, workspace_id_for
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
    assert git_studio._command(repo, status, request) == ["stash", "drop", "stash@{1}"]
    request.value = ""
    with pytest.raises(git_studio.InvalidRequestError):
        git_studio._command(repo, status, request)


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
    original = git_studio._hash_file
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

    monkeypatch.setattr(git_studio, "_hash_file", changed)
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
    original = git_studio._worktree_version

    def new_file(root: Path, files: list[git_studio.GitFile], deadline: float) -> bytes:
        digest = original(root, files, deadline)
        (root / "late").write_bytes(b"late")
        return digest

    monkeypatch.setattr(git_studio, "_worktree_version", new_file)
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


def test_resolve_and_continue(make_studio: StudioFactory, repo: Path, run_git: GitRunner) -> None:
    configure(repo, run_git)
    git = GitClient(make_studio, repo)
    run_git(repo, "switch", "-c", "topic")
    (repo / "README.md").write_bytes(b"theirs\n")
    run_git(repo, "commit", "-am", "topic")
    run_git(repo, "switch", "main")
    (repo / "README.md").write_bytes(b"ours\n")
    run_git(repo, "commit", "-am", "main")
    status = git.post("status")
    response = git.client.post(
        git.url + "/action",
        json={"version": status["version"], "action": "merge", "target": "refs/heads/topic"},
    )
    assert response.status_code == 409
    conflict = git.post("status")
    assert git.repositories()[0]["conflicts"] == 1
    assert conflict["operation"] == "merge" and conflict["files"][0]["conflict"]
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
