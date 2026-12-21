"""VM 사용자 API와 전송 경계. 실제 WSL2·SSH는 integration/test_vm_live.py에서 검증한다."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from unittest.mock import AsyncMock

import pytest

from ssd_studio.models import Environment, ExecResult, Terminal
from ssd_studio.services.environments import SshHostSpec, _Detected

API = "/api/studio/vms"
RUNNING = {
    "state": "running",
    "vm_id": "live-instance",
    "image": "boot.raw",
    "images": ["boot.raw"],
    "qemu": True,
    "accelerator": "tcg",
    "message": "TCG",
}


def reply(data: object) -> ExecResult:
    return ExecResult(exit_code=0, stdout=json.dumps(data), stderr="", duration_ms=1)


@pytest.fixture
def vm_api(make_studio, monkeypatch: pytest.MonkeyPatch):
    studio = make_studio()
    envs = studio.services.environments
    monkeypatch.setattr(envs, "_detected", _Detected(shells={}, ssh="ssh"))
    envs.set_protected_env(["PRIVATE_API_KEY"])
    host = envs.create_ssh_host(
        SshHostSpec(name="test", host="linux.invalid", port=2202, user="guest")
    )
    envs.create_ssh_host(SshHostSpec(name="win", host="win.invalid", remote_shell="cmd"))
    run = AsyncMock(return_value=reply(RUNNING))
    monkeypatch.setattr(studio.services.exec, "run_spec", run)
    return studio, f"ssh:{host.id}", run


def test_targets_and_ssh_launch(vm_api) -> None:
    studio, target, run = vm_api
    client = studio.client
    (item,) = client.get(f"{API}/targets").json()
    assert item["id"] == target and item["label"] == "test" and item["target_version"]
    body = {"environment_id": target, "image": "boot.raw", "target_version": item["target_version"]}
    response = client.post(f"{API}/start", json=body)
    assert response.json() == {**RUNNING, "environment_id": target}
    spec = run.await_args.args[0]
    assert "PRIVATE_API_KEY" in spec.unset_env
    assert {"-T", "BatchMode=yes", "StrictHostKeyChecking=yes", "ClearAllForwardings=yes"} <= set(
        spec.argv
    )
    assert spec.argv[-2] == "linux.invalid"
    assert "boot.raw" not in spec.argv[-1] and "python3 -I" in spec.argv[-1]
    assert "2202" in spec.argv and "guest" in spec.argv


def test_vm_start_rejects_retargeted_ssh_host_before_connecting(vm_api) -> None:
    studio, target, run = vm_api
    client = studio.client
    version = client.get(f"{API}/targets").json()[0]["target_version"]
    body = {"environment_id": target, "image": "boot.raw"}
    assert client.post(f"{API}/start", json=body).status_code == 409
    host_id = target.removeprefix("ssh:")
    envs = studio.services.environments
    renamed = SshHostSpec(name="new label", host="linux.invalid", port=2202, user="guest")
    envs.update_ssh_host(host_id, renamed)
    assert client.get(f"{API}/targets").json()[0]["target_version"] == version
    envs.update_ssh_host(host_id, renamed.model_copy(update={"host": "different.invalid"}))
    assert client.get(f"{API}/targets").json()[0]["target_version"] != version
    response = client.post(f"{API}/start", json={**body, "target_version": version})
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "environment_changed"
    run.assert_not_called()


@pytest.mark.parametrize("image", ["/dev/sda", "../file.img", "/dev/disk.raw", "a\n.img", "a.iso"])
def test_vm_rejects_paths_and_options_before_launch(vm_api, image: str) -> None:
    studio, target, run = vm_api
    for body in (
        {"environment_id": target, "image": image},
        {"environment_id": target, "image": "boot.img", "args": ["-nic", "user"]},
        {"environment_id": "ssh:unknown", "image": "ok.img"},
    ):
        assert studio.client.post(f"{API}/start", json=body).status_code == 422
    run.assert_not_called()


def test_vm_unknown_and_recovery(vm_api) -> None:
    studio, target, run = vm_api
    version = studio.client.get(f"{API}/targets").json()[0]["target_version"]
    run.side_effect = [
        ExecResult(exit_code=255, stdout="", stderr="sensitive", duration_ms=1),
        reply({"error": "QMP 조회 실패"}),
        reply({}),
        reply(RUNNING),
        reply({"conflict": "이미 실행 중"}),
    ]
    for _ in range(3):
        data = studio.client.get(f"{API}/status", params={"environment_id": target}).json()
        assert data["state"] == "unknown" and data["vm_id"] is None
        assert "sensitive" not in data["message"]
    assert studio.client.get(f"{API}/status", params={"environment_id": target}).json() == {
        **RUNNING,
        "environment_id": target,
    }
    assert (
        studio.client.post(
            f"{API}/start",
            json={"environment_id": target, "image": "boot.raw", "target_version": version},
        ).status_code
        == 409
    )
    assert run.await_count == 5


def test_vm_console_requires_current_id_and_browser_session(vm_api, monkeypatch) -> None:
    studio, target, _ = vm_api
    client = studio.client
    session = Terminal(
        id="terminal",
        vm_id="live-instance",
        title="guest",
        environment=Environment(id=target, label="host", kind="ssh", location="remote"),
        created_at=datetime.now(UTC),
    )
    create = AsyncMock(return_value=session)
    monkeypatch.setattr(studio.services.terminals, "create_console", create)
    body = {"environment_id": target, "vm_id": "old"}
    assert client.post(f"{API}/console", json=body).status_code == 409
    create.assert_not_called()
    body["vm_id"] = "live-instance"
    assert client.post(f"{API}/console", json=body).json()["id"] == session.id
    create.assert_awaited_once()
    monkeypatch.setattr(studio.services.terminals, "list", lambda _: [session])
    token = client.post("/api/studio/cli-token").json()["token"]
    headers = {"authorization": f"Bearer {token}"}
    assert client.get("/api/studio/terminals", headers=headers).json() == []
    assert client.get("/api/studio/terminals").json()[0]["vm_id"] == session.vm_id
    assert client.get(f"{API}/targets", headers=headers).status_code == 403
    assert client.post(f"{API}/stop", json=body, headers=headers).status_code == 403
