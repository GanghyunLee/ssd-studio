from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from fastapi import WebSocket
from starlette.requests import Request
from starlette.types import Message

from ssd_studio.agent.claude_policy import local_environment_id
from ssd_studio.api.studio import _stream_events, _verify_workspaces
from ssd_studio.app import CSP
from ssd_studio.errors import InvalidRequestError
from ssd_studio.services import environments as environments_module
from ssd_studio.services.events import EventBus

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
    assert info["features"] == {"codex": True, "freeze_dry": True, "vm": True, "sds_cli": True}


@pytest.mark.parametrize("windows", [True, False])
def test_bootstrap_names_the_claude_shell_environments(
    make_studio, monkeypatch: pytest.MonkeyPatch, windows: bool
) -> None:
    monkeypatch.setattr(environments_module, "_IS_WINDOWS", windows)
    studio = make_studio()
    shells = studio.client.get(f"{API}/bootstrap").json()["claude_shell_environments"]
    # Claude 셸 정책(7.7)의 역할 판정과 같은 값이다.
    assert shells == {
        "Bash": local_environment_id("Bash"),
        "PowerShell": local_environment_id("PowerShell"),
    }
    assert shells == {"Bash": "gitbash" if windows else "bash", "PowerShell": "powershell"}


def test_security_headers_on_api_and_static(make_studio) -> None:
    studio = make_studio()
    for path in (f"{API}/projects", "/"):
        headers = studio.client.get(path).headers
        assert headers["content-security-policy"] == CSP
        assert "frame-ancestors 'none'" in CSP
        assert "connect-src 'self';" in CSP
        assert "frame-src 'none';" in CSP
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


async def test_cancelled_event_stream_joins_receiver() -> None:
    started = asyncio.Event()
    stopped = asyncio.Event()

    async def receive() -> None:
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()

    socket = AsyncMock(spec=WebSocket)
    socket.receive.side_effect = receive
    stream = asyncio.create_task(_stream_events(socket, EventBus()))
    await asyncio.wait_for(started.wait(), timeout=2)
    stream.cancel()
    with pytest.raises(asyncio.CancelledError):
        await stream
    assert stopped.is_set()


async def test_disconnect_stops_checkout_verification(make_studio, monkeypatch) -> None:
    projects = make_studio().services.projects
    started = asyncio.Event()
    stopped = asyncio.Event()

    async def stalled(
        project_id: str, *, verify_checkout: str, discover_checkout: str | None
    ) -> None:
        assert discover_checkout is None
        assert verify_checkout == "w1"
        started.set()
        try:
            await asyncio.Future()
        finally:
            stopped.set()

    async def receive() -> Message:
        await started.wait()
        return {"type": "http.disconnect"}

    monkeypatch.setattr(projects, "workspaces", stalled)
    with pytest.raises(InvalidRequestError, match="워크트리 확인이 취소"):
        await _verify_workspaces(Request({"type": "http"}, receive), projects, "p1", "w1")
    assert stopped.is_set()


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
    listed = client.get(f"{base}/workspaces?verify_checkout={workspace['id']}").json()
    assert listed[1]["checkout_available"] is True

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

    root = Path(workspace["path"])
    admin = root / (root / ".git").read_text(encoding="utf-8").strip().removeprefix("gitdir: ")
    for name in ("index.lock", "ssd-studio-write.lock"):
        lock = admin / name
        lock.touch(exist_ok=False)
        busy = client.delete(f"{base}/worktrees/{workspace['id']}?close_terminals=true")
        assert busy.status_code == 409
        assert any(t["id"] == terminal["id"] for t in client.get(f"{API}/terminals").json())
        lock.unlink()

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


def _wait_exited(client, terminal_id: str, timeout: float = 30) -> dict:
    deadline = time.monotonic() + timeout
    terminal: dict = {}
    while time.monotonic() < deadline:
        [terminal] = [t for t in client.get(f"{API}/terminals").json() if t["id"] == terminal_id]
        if terminal["status"] == "exited":
            return terminal
        time.sleep(0.2)
    raise AssertionError(f"산출물 터미널이 끝나지 않았다: {terminal}")


def test_artifacts_crud_and_run_in_a_new_terminal(make_studio, tmp_path: Path) -> None:
    studio = make_studio()
    client = studio.client
    project = client.post(f"{API}/projects", json={"path": str(tmp_path)}).json()
    base = f"{API}/projects/{project['id']}/artifacts"
    spec = {
        "name": "echo args",
        "path": sys.executable,
        "environment_id": LOCAL_ENV,
        "args": ["-c", "import sys; print('artifact-' + '|'.join(sys.argv[1:])); sys.exit(3)", "a"],
    }
    artifact = client.post(base, json=spec).json()
    assert artifact["kind"] == "program" and artifact["command"] is None
    assert client.get(base).json() == [artifact]
    _error(client.post(base, json={**spec, "environment_id": "nope"}), 422, "invalid_request")
    _error(client.post(base, json={**spec, "path": "a\nb"}), 422, "invalid_request")
    _error(client.post(base, json={**spec, "command": "x"}), 422, "invalid_request")

    run = f"{base}/{artifact['id']}/run"
    # 옛 필드는 받지 않는다. 출력 캡처와 기존 터미널 실행은 에이전트에만 있다.
    for old in ({"mode": "capture"}, {"args": ["x"]}, {"terminal_id": "t"}, {"timeout": 5}):
        _error(client.post(run, json=old), 422, "invalid_request")
    _error(client.post(run, json={"workspace_id": "nope"}), 422, "invalid_request")
    _error(client.post(f"{base}/missing/run", json={}), 404, "not_found")

    [root] = client.get(f"{API}/projects/{project['id']}/workspaces").json()
    started = client.post(run, json={"workspace_id": root["id"], "cols": 100, "rows": 20})
    assert started.status_code == 200, started.text
    terminal = started.json()
    assert terminal["artifact_id"] == artifact["id"] and terminal["title"] == "echo args"
    assert terminal["workspace_id"] == root["id"] and terminal["command"]
    finished = _wait_exited(client, terminal["id"])
    assert finished["exit_code"] == 3
    output = client.get(f"{API}/terminals/{terminal['id']}/output").json()["text"]
    assert "artifact-a" in output
    # 산출물 터미널은 셸이 아니어서 테스트 SSD를 지정할 수 없다.
    _error(
        client.put(
            f"{API}/terminals/{terminal['id']}/test-devices", json={"devices": [], "version": 0}
        ),
        409,
        "not_shell_terminal",
    )
    assert client.delete(f"{API}/terminals/{terminal['id']}").status_code == 204

    command = {
        "name": "listing",
        "kind": "command",
        "command": "echo one && echo two",
        "environment_id": LOCAL_ENV,
    }
    saved = client.put(f"{base}/{artifact['id']}", json=command).json()
    assert saved["kind"] == "command" and saved["path"] is None and saved["args"] == []
    _error(
        client.put(f"{base}/{artifact['id']}", json={**command, "args": ["x"]}),
        422,
        "invalid_request",
    )
    _error(
        client.put(f"{base}/{artifact['id']}", json={**command, "path": "x"}),
        422,
        "invalid_request",
    )
    started = client.post(run).json()  # 본문이 없어도 된다(루트 Workspace)
    assert started["command"] == "echo one && echo two"
    assert _wait_exited(client, started["id"])["exit_code"] == 0
    output = client.get(f"{API}/terminals/{started['id']}/output").json()["text"]
    assert "one" in output and "two" in output
    assert client.delete(f"{API}/terminals/{started['id']}").status_code == 204

    assert client.delete(f"{base}/{artifact['id']}").status_code == 204
    assert client.get(base).json() == []
