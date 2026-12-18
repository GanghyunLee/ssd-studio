from __future__ import annotations

import sys
import time
from pathlib import Path

import pytest

from ssd_studio.app import CSP

API = "/api/studio"
LOCAL_ENV = "cmd" if sys.platform == "win32" else "bash"


def _error(response, status: int, code: str) -> None:
    assert response.status_code == status, response.text
    assert response.json()["error"]["code"] == code
    assert response.json()["error"]["message"]


def test_bootstrap_info(make_studio) -> None:
    studio = make_studio()
    info = studio.client.get(f"{API}/bootstrap").json()
    assert info["user"]["name"]
    assert info["host"]["os"] in ("windows", "linux", "macos")
    assert info["version"]
    assert info["features"] and not any(info["features"].values())


def test_security_headers_on_api_and_static(make_studio) -> None:
    studio = make_studio()
    for path in (f"{API}/projects", "/"):
        headers = studio.client.get(path).headers
        assert headers["content-security-policy"] == CSP
        assert headers["x-content-type-options"] == "nosniff"
        assert headers["x-frame-options"] == "DENY"
        assert headers["referrer-policy"] == "no-referrer"


def test_serves_frontend_dist_with_spa_fallback(make_studio, tmp_path: Path) -> None:
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<!doctype html><div id=root></div>", encoding="utf-8")
    (dist / "assets" / "app.js").write_text("console.log(1)", encoding="utf-8")
    studio = make_studio(frontend_dist=dist)
    assert "id=root" in studio.client.get("/").text
    assert studio.client.get("/assets/app.js").text == "console.log(1)"
    assert "id=root" in studio.client.get("/projects/abc").text  # 클라이언트 라우팅
    assert studio.client.get("/assets/missing.js").status_code == 404
    assert studio.client.get("/../pyproject.toml").status_code == 404


@pytest.mark.parametrize(("dev", "hint"), [(False, "run build"), (True, "5173")])
def test_missing_frontend_explains_how_to_build(make_studio, dev: bool, hint: str) -> None:
    studio = make_studio(dev=dev)
    page = studio.client.get("/")
    assert page.status_code == 200
    assert "frontend/dist" in page.text and hint in page.text


def test_unknown_api_paths_return_json(make_studio) -> None:
    studio = make_studio()
    _error(studio.client.get(f"{API}/nope"), 404, "not_found")
    _error(studio.client.get("/agent/ws/provider/chat"), 404, "not_found")
    _error(studio.client.put(f"{API}/projects"), 405, "method_not_allowed")


def test_projects(make_studio, tmp_path: Path) -> None:
    studio = make_studio()
    client = studio.client
    project_dir = tmp_path / "my project"
    project_dir.mkdir()
    created = client.post(f"{API}/projects", json={"path": str(project_dir)}).json()
    assert created["name"] == "my project" and created["exists"] and not created["is_git"]
    again = client.post(f"{API}/projects", json={"path": str(project_dir), "name": "x"})
    assert again.json()["id"] == created["id"]

    renamed = client.patch(f"{API}/projects/{created['id']}", json={"name": "SSD 펌웨어"})
    assert renamed.json()["name"] == "SSD 펌웨어"
    assert [p["id"] for p in client.get(f"{API}/projects").json()] == [created["id"]]
    workspaces = client.get(f"{API}/projects/{created['id']}/workspaces").json()
    assert [w["kind"] for w in workspaces] == ["root"]

    _error(client.post(f"{API}/projects", json={"path": "relative/dir"}), 422, "invalid_request")
    _error(client.post(f"{API}/projects", json={"path": str(project_dir), "x": 1}), 422,
           "invalid_request")  # fmt: skip
    _error(client.post(f"{API}/projects", json={}), 422, "invalid_request")

    assert client.delete(f"{API}/projects/{created['id']}").status_code == 204
    _error(client.delete(f"{API}/projects/{created['id']}"), 404, "not_found")


def test_worktrees(make_studio, repo: Path) -> None:
    studio = make_studio()
    client = studio.client
    project = client.post(f"{API}/projects", json={"path": str(repo)}).json()
    base = f"{API}/projects/{project['id']}"
    assert project["is_git"]

    added = client.post(f"{base}/worktrees", json={"branch": "feature/x", "new_branch": True})
    assert added.status_code == 200, added.text
    workspace = added.json()
    assert workspace["kind"] == "worktree" and workspace["branch"] == "feature/x"
    assert Path(workspace["path"]).is_dir()
    assert len(client.get(f"{base}/workspaces").json()) == 2

    _error(client.post(f"{base}/worktrees", json={"branch": "a..b", "new_branch": True}), 422,
           "invalid_request")  # fmt: skip
    _error(client.post(f"{base}/worktrees", json={"branch": "x"}), 422, "invalid_request")
    main = client.get(f"{base}/workspaces").json()[0]
    _error(client.delete(f"{base}/worktrees/{main['id']}"), 409, "main_worktree")

    # 그 worktree에서 셸이 돌고 있으면 거부한다(Windows에서 폴더가 잠긴다).
    terminal = client.post(
        f"{API}/terminals",
        json={
            "environment_id": LOCAL_ENV,
            "workspace_id": workspace["id"],
            "cwd": workspace["path"],
        },
    ).json()
    in_use = client.delete(f"{base}/worktrees/{workspace['id']}")
    _error(in_use, 409, "worktree_in_use")
    assert "1개" in in_use.json()["error"]["message"]
    assert Path(workspace["path"]).is_dir()

    # 실패할 요청은 터미널을 닫지 않는다: 변경 사항이 있는 worktree, 다른 프로젝트 경로.
    untracked = Path(workspace["path"], "untracked.txt")
    untracked.write_text("x", encoding="utf-8")
    dirty = client.delete(f"{base}/worktrees/{workspace['id']}?close_terminals=true")
    _error(dirty, 409, "git_error")
    other_dir = repo.parent / "other"
    other_dir.mkdir()
    other = client.post(f"{API}/projects", json={"path": str(other_dir)}).json()
    foreign = client.delete(
        f"{API}/projects/{other['id']}/worktrees/{workspace['id']}?close_terminals=true"
    )
    _error(foreign, 404, "not_found")
    assert any(t["id"] == terminal["id"] for t in client.get(f"{API}/terminals").json())
    untracked.unlink()

    removed = client.delete(f"{base}/worktrees/{workspace['id']}?close_terminals=true")
    assert removed.status_code == 200, removed.text
    assert removed.json() == {"removed": True, "already_removed": False, "leftover_path": None}
    assert all(t["id"] != terminal["id"] for t in client.get(f"{API}/terminals").json())
    assert not Path(workspace["path"]).exists()
    assert len(client.get(f"{base}/workspaces").json()) == 1
    again = client.delete(f"{base}/worktrees/{workspace['id']}?force=true")
    assert again.json() == {"removed": True, "already_removed": True, "leftover_path": None}
    _error(client.delete(f"{base}/worktrees/unknown"), 404, "not_found")


def test_environments_and_ssh_hosts(make_studio) -> None:
    studio = make_studio()
    client = studio.client
    ids = {e["id"] for e in client.get(f"{API}/environments").json()}
    assert LOCAL_ENV in ids
    assert {e["id"] for e in client.get(f"{API}/environments?refresh=true").json()} == ids

    host = client.post(
        f"{API}/ssh-hosts", json={"name": "lab", "host": "10.0.0.5", "user": "tester"}
    ).json()
    assert host["port"] == 22 and host["remote_shell"] == "posix"
    env_ids = {e["id"] for e in client.get(f"{API}/environments").json()}
    assert f"ssh:{host['id']}" in env_ids

    updated = client.put(
        f"{API}/ssh-hosts/{host['id']}",
        json={"name": "lab", "host": "10.0.0.5", "port": 2222},
    ).json()
    assert updated["port"] == 2222 and updated["user"] is None

    for bad in (
        {"name": "x", "host": "-oProxyCommand=calc"},
        {"name": "x", "host": "h", "port": 0},
        {"name": "x", "host": "h", "user": "a b"},
        {"name": "x", "host": "h", "password": "secret"},
    ):
        _error(client.post(f"{API}/ssh-hosts", json=bad), 422, "invalid_request")

    assert client.get(f"{API}/ssh-hosts/discovered").status_code == 200
    assert client.delete(f"{API}/ssh-hosts/{host['id']}").status_code == 204
    assert client.get(f"{API}/ssh-hosts").json() == []
    _error(client.delete(f"{API}/ssh-hosts/{host['id']}"), 404, "not_found")


def test_exec(make_studio, tmp_path: Path) -> None:
    studio = make_studio()
    client = studio.client
    result = client.post(
        f"{API}/exec",
        json={"environment_id": LOCAL_ENV, "command": "echo hello", "cwd": str(tmp_path)},
    ).json()
    assert result["exit_code"] == 0 and result["stdout"].strip() == "hello"
    assert not result["timed_out"]

    body = {"environment_id": LOCAL_ENV, "command": "echo x"}
    _error(client.post(f"{API}/exec", json={**body, "timeout": 0}), 422, "invalid_request")
    _error(client.post(f"{API}/exec", json={**body, "timeout": 3601}), 422, "invalid_request")
    _error(client.post(f"{API}/exec", json={**body, "environment_id": "nope"}), 404, "not_found")
    _error(
        client.post(f"{API}/exec", json={**body, "cwd": str(tmp_path / "missing")}),
        422,
        "invalid_request",
    )


def test_artifacts_capture_and_terminal(make_studio, tmp_path: Path) -> None:
    studio = make_studio()
    client = studio.client
    project = client.post(f"{API}/projects", json={"path": str(tmp_path)}).json()
    base = f"{API}/projects/{project['id']}/artifacts"
    spec = {
        "name": "echo args",
        "path": sys.executable,
        "environment_id": LOCAL_ENV,
        "args": ["-c", "import sys; print('artifact-' + '|'.join(sys.argv[1:]))"],
    }
    artifact = client.post(base, json=spec).json()
    assert client.get(base).json() == [artifact]
    _error(client.post(base, json={**spec, "environment_id": "nope"}), 422, "invalid_request")
    _error(client.post(base, json={**spec, "path": "a\nb"}), 422, "invalid_request")

    run = f"{base}/{artifact['id']}/run"
    captured = client.post(run, json={"mode": "capture", "args": ["a b", "c"]}).json()
    assert captured["exit_code"] == 0 and captured["stdout"].strip() == "artifact-a b|c"
    _error(client.post(run, json={"mode": "other"}), 422, "invalid_request")
    [root] = client.get(f"{API}/projects/{project['id']}/workspaces").json()
    in_root = client.post(run, json={"mode": "capture", "workspace_id": root["id"]})
    assert in_root.json()["exit_code"] == 0
    _error(
        client.post(run, json={"mode": "capture", "workspace_id": "nope"}), 422, "invalid_request"
    )

    started = client.post(run, json={"mode": "terminal", "args": ["term"]})
    assert started.status_code == 200, started.text
    terminal_id = started.json()["terminal_id"]
    deadline = time.monotonic() + 20
    output = ""
    while time.monotonic() < deadline:
        output = client.get(f"{API}/terminals/{terminal_id}/output").json()["text"]
        if "artifact-term" in output:
            break
        time.sleep(0.2)
    assert "artifact-term" in output
    missing = client.post(run, json={"mode": "terminal", "terminal_id": "missing"})
    assert missing.status_code == 404
    assert client.delete(f"{API}/terminals/{terminal_id}").status_code == 204

    updated = client.put(f"{base}/{artifact['id']}", json={**spec, "name": "renamed"}).json()
    assert updated["name"] == "renamed"
    assert client.delete(f"{base}/{artifact['id']}").status_code == 204
    assert client.get(base).json() == []
