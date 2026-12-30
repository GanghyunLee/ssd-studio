"""VM 사용자 API와 전송 경계. 실제 WSL2·SSH는 integration/test_vm_live.py에서 검증한다."""

from __future__ import annotations

import base64
import hashlib
import json
import shlex
import sys
import time
import zlib
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from threading import Event
from typing import Literal
from unittest.mock import AsyncMock, Mock

import pytest
from starlette.requests import Request
from starlette.types import Message
from starlette.websockets import WebSocketDisconnect

from ssd_studio.api.vms import VmIsoUploadQuery, _upload_iso
from ssd_studio.errors import ConflictError, InvalidRequestError
from ssd_studio.models import Environment, ExecResult, LaunchSpec, Terminal
from ssd_studio.services import vm_host
from ssd_studio.services.environments import SshHostSpec, _Detected
from ssd_studio.services.exec import ExecPipe, ExecService
from ssd_studio.services.shell_launch import LocalShell
from ssd_studio.services.state import StateStore
from ssd_studio.services.vms import VmService, _windows_bootstrap
from ssd_studio.terminal.pty_pipe import PipeBackend

API = "/api/studio/vms"
ORIGIN = "http://127.0.0.1:8765"
MACHINE_ID = "4384fd28-6b1f-4656-8a14-bd58bce40d21"
MACHINE = {
    "name": "Ubuntu",
    "iso": "setup.ISO",
    "boot": "iso",
    "memory_mb": 1024,
    "cpus": 2,
    "disk_gb": 20,
}
RUNNING = {
    "state": "running",
    "vm_id": "live-instance",
    "image": "boot.raw",
    "images": ["boot.raw"],
    "qemu": True,
    "accelerator": "tcg",
    "message": "TCG",
    "machines": [],
    "isos": [],
    "machine_id": None,
    "physical_disk": None,
    "iso": None,
    "qemu_version": "QEMU emulator version 9.2.0",
    "qemu_img": True,
    "kvm": False,
    "whpx": False,
    "tcg": True,
    "graphics": False,
    "free_bytes": 123456789,
}


def expected_status(state, target):
    fields = (
        "vm_id",
        "machine_id",
        "state",
        "image",
        "iso",
        "accelerator",
        "physical_disk",
        "graphics",
        "message",
    )
    return {
        **state,
        "freeze_dry": False,
        "physical_disks": [],
        "windows11": None,
        "environment_id": target,
        "error_code": None,
        "started_vm_id": None,
        "host_accelerator": state["accelerator"],
        "host_graphics": state["graphics"],
        "instances": [
            {
                **{key: state[key] for key in fields},
                "serial": True,
                "legacy": False,
                "nvme_controller": None,
                "nvme_controllers": [],
                "physical_disks": [],
                "nvme_recovery": None,
                "ssd_profile": None,
            }
        ],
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


def test_ssd_profile_start_is_confirmed_versioned_and_private(vm_api) -> None:
    studio, _, run = vm_api
    rule = dict(
        opcode=2,
        nsid=0xFFFFFFFF,
        cdw=[2, 0, 0, 0, 0, 0],
        offset=0,
        length=512,
        payload="",
        status=0,
        data="ab" * 512,
    )
    client = studio.client
    profile = client.post("/api/studio/ssd-profiles", json={"name": "A", "rules": [rule]}).json()
    ref = {key: profile[key] for key in ("id", "name", "revision")}
    url = f"{API}/machines/start"
    body = dict(
        _target(vm_api),
        machine_id=MACHINE_ID,
        confirmed=True,
        ssd_profile_id=ref["id"],
        ssd_profile_revision=ref["revision"],
    )
    for invalid in (
        {"confirmed": False},
        {"confirmed": 1},
        {"ssd_profile_id": None},
        {"ssd_profile_revision": None},
        {"physical_disk_id": "a" * 64},
        {"nvme_controller_id": "b" * 64},
        {"profile_name": "x"},
    ):
        assert client.post(url, json={**body, **invalid}).status_code == 422
    assert client.post(url, json=dict(body, ssd_profile_revision="0" * 64)).status_code == 409
    assert client.post(url, json=dict(body, target_version="old")).status_code == 409
    win = client.get(f"{API}/targets").json()[1]
    assert (
        client.post(
            url, json=dict(body, environment_id=win["id"], target_version=win["target_version"])
        ).status_code
        == 422
    )
    run.assert_not_called()
    run.return_value = reply(
        dict(RUNNING, machine_id=MACHINE_ID, image=None, ssd_profile=ref, freeze_dry=True)
    )
    result = client.post(url, json=body).json()
    assert result["instances"][0]["ssd_profile"] == ref
    spec = run.await_args.args[0]
    _, action, _ = _host_action(spec)
    assert spec.stdin_prefix.endswith(studio.services.profiles.get(ref["id"]).binary())
    assert isinstance(action, dict)
    assert str(rule["data"]) not in str(action)
    assert action["profile_size"] == 12 + 56 + 512
    run.return_value = reply(RUNNING)
    assert client.post(url, json=body).json()["state"] == "unknown"


def test_targets_and_ssh_launch(vm_api) -> None:
    studio, target, run = vm_api
    client = studio.client
    item, windows = client.get(f"{API}/targets").json()
    assert item["id"] == target and item["label"] == "test" and item["target_version"]
    assert item["platform"] == "linux"
    assert windows["label"] == "win" and windows["platform"] == "windows"
    body = {"environment_id": target, "image": "boot.raw", "target_version": item["target_version"]}
    response = client.post(f"{API}/start", json=body)
    data = response.json()
    assert data == {**expected_status(RUNNING, target), "started_vm_id": RUNNING["vm_id"]}
    spec = run.await_args.args[0]
    assert "PRIVATE_API_KEY" in spec.unset_env
    assert {"-T", "BatchMode=yes", "StrictHostKeyChecking=yes", "ClearAllForwardings=yes"} <= set(
        spec.argv
    )
    assert spec.argv[-2] == "linux.invalid"
    assert "boot.raw" not in spec.argv[-1] and "python3 -I" in spec.argv[-1]
    assert "2202" in spec.argv and "guest" in spec.argv


@pytest.mark.parametrize("shell", ["cmd", "powershell"])
def test_windows_ssh_requests_stay_on_stdin(vm_api, shell: Literal["cmd", "powershell"]) -> None:
    studio, _, run = vm_api
    host = studio.services.environments.create_ssh_host(
        SshHostSpec(name=shell, host="new-windows.invalid", remote_shell=shell)
    )
    environment_id = f"ssh:{host.id}"
    target = next(
        item for item in studio.client.get(f"{API}/targets").json() if item["id"] == environment_id
    )
    destination = {"environment_id": environment_id, "target_version": target["target_version"]}
    version = target["target_version"]
    machine = {**MACHINE, "guest": "windows-server-2025", "memory_mb": 4096, "disk_gb": 32}
    run.return_value = reply(
        {
            **RUNNING,
            "image": None,
            "images": [],
            "machine_id": MACHINE_ID,
            "whpx": True,
            "accelerator": "whpx",
            "machines": [{**machine, "machine_id": MACHINE_ID}],
        }
    )
    response = studio.client.post(f"{API}/machines/create", json={**destination, **machine})
    assert response.status_code == 200
    assert response.json()["machines"][0]["guest"] == "windows-server-2025"
    assert response.json()["accelerator"] == "whpx" and response.json()["whpx"]
    spec = run.await_args.args[0]
    assert spec.argv[-2] == "new-windows.invalid"
    assert spec.argv[-1].startswith('python.exe -I -c "')
    assert {"-T", "BatchMode=yes", "StrictHostKeyChecking=yes", "ClearAllForwardings=yes"} <= set(
        spec.argv
    )
    assert "PRIVATE_API_KEY" in spec.unset_env
    request = spec.stdin_prefix.rsplit(b"sys.argv=['ssd-studio-vm', '", 1)[1].split(b"'", 1)[0]
    assert request not in spec.argv[-1].encode()
    assert json.loads(base64.b64decode(request)) == ["create", machine, False]

    response = studio.client.get(f"{API}/status", params={"environment_id": environment_id})
    assert response.status_code == 200
    status_spec = run.await_args.args[0]
    assert status_spec.argv == spec.argv
    assert status_spec.stdin_prefix != spec.stdin_prefix
    run.reset_mock()
    assert (
        studio.client.post(f"{API}/start", json={**destination, "image": "boot.raw"}).status_code
        == 422
    )
    assert (
        studio.client.post(
            f"{API}/machines/create",
            json={**destination, **machine, "target_version": version + "x"},
        ).status_code
        == 409
    )
    run.assert_not_awaited()


@pytest.mark.asyncio
async def test_windows_prefix_precedes_binary_input(vm_api, monkeypatch) -> None:
    studio, _, _ = vm_api
    executor = ExecService(studio.services.environments)
    monkeypatch.setattr(
        "ssd_studio.services.vms._windows_sources",
        lambda: "import sys; COMMON=b''; WINDOWS=b'def main(): pass'; ",
    )
    bootstrap, prefix = _windows_bootstrap("c3RhdHVz")
    spec = LaunchSpec(
        [sys.executable, "-I", "-c", bootstrap + ";print(sys.argv[1])"],
        "powershell",
        stdin_prefix=prefix,
    )
    result = await executor.run_spec(spec)
    assert result.exit_code == 0 and result.stdout.strip() == "c3RhdHVz"

    stream_spec = replace(
        spec,
        argv=[
            sys.executable,
            "-I",
            "-c",
            bootstrap + ";sys.stdout.buffer.write(sys.stdin.buffer.read(4))",
        ],
    )
    body = b"\x00\xff\x04\n"
    async with executor.open_pipe(stream_spec) as pipe:
        await pipe.write(body)
        assert await pipe.stdout.readexactly(len(body)) == body
    process = PipeBackend().spawn(stream_spec, 120, 30)
    try:
        assert process.write(body) == len(body)
        assert process.read() == body
    finally:
        process.close()


def test_serial_prefix_timeout_stops_descendant_holding_stdin(monkeypatch) -> None:
    monkeypatch.setattr("ssd_studio.terminal.pty_pipe._PREFIX_TIMEOUT", 1.0)
    # 입력을 읽지 않는 자손이 파이프를 상속한다. 부모만 종료하면 쓰기가 계속 막힌다.
    script = (
        "import subprocess, sys; "
        "subprocess.run([sys.executable, '-I', '-c', 'import time; time.sleep(10)'], "
        "stdin=sys.stdin)"
    )
    spec = LaunchSpec([sys.executable, "-I", "-c", script], "powershell", stdin_prefix=bytes(2**21))
    started = time.monotonic()
    with pytest.raises(TimeoutError, match="시리얼 콘솔"):
        PipeBackend().spawn(spec, 120, 30)
    assert time.monotonic() - started < 8


@pytest.mark.skipif(sys.platform != "win32", reason="Windows 로컬 실행 대상")
@pytest.mark.parametrize("frozen", [False, True])
def test_windows_local_launch_uses_isolated_python(vm_api, monkeypatch, frozen: bool) -> None:
    studio, _, run = vm_api
    environment = Environment(
        id="powershell", label="PowerShell", kind="powershell", location="local"
    )
    monkeypatch.setattr(
        studio.services.environments,
        "_detected",
        _Detected(shells={"powershell": LocalShell(environment, "powershell.exe")}, ssh="ssh"),
    )
    monkeypatch.setattr(sys, "frozen", frozen, raising=False)
    run.return_value = reply(
        {**RUNNING, "state": "stopped", "vm_id": None, "image": None, "images": []}
    )
    local = studio.client.get(f"{API}/targets").json()[0]
    assert local == {
        "id": "powershell",
        "label": "PowerShell",
        "platform": "windows",
        "target_version": None,
    }
    status = studio.client.get(f"{API}/status", params={"environment_id": "powershell"})
    assert status.status_code == 200
    spec = run.await_args.args[0]
    assert spec.argv[:3] == ["python.exe" if frozen else sys.executable, "-I", "-c"]
    assert spec.unset_env == ("PRIVATE_API_KEY",)
    assert spec.stdin_prefix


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
    for route in ("console", "stop"):
        for stale in (version, None):
            instance = {"environment_id": target, "target_version": stale, "vm_id": "old"}
            assert client.post(f"{API}/{route}", json=instance).status_code == 409
    params = {"environment_id": target, "target_version": version}
    assert client.get(f"{API}/status", params=params).status_code == 409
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


@pytest.mark.parametrize(
    ("stderr", "hint", "category"),
    [
        ("Permission denied (publickey,password).", "SSH 터미널을 열어 로그인", "ssh_public_key"),
        ("Host key verification failed.", "서버 지문", "ssh_host_key"),
        ("Connection refused", "네트워크", "ssh_connection"),
    ],
)
def test_ssh_vm_diagnostics(vm_api, stderr: str, hint: str, category: str) -> None:
    studio, target, run = vm_api
    run.return_value = ExecResult(exit_code=255, stdout="", stderr=stderr, duration_ms=1)
    result = studio.client.get(f"{API}/status", params={"environment_id": target}).json()
    assert result["state"] == "unknown" and hint in result["message"]
    assert result["error_code"] == category
    assert stderr not in result["message"]
    assert studio.services.vms.last_check(target) == f"failed ({category})"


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
    assert studio.client.get(
        f"{API}/status", params={"environment_id": target}
    ).json() == expected_status(RUNNING, target)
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
    body = {**_target(vm_api), "vm_id": "old"}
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


def _target(vm_api) -> dict[str, str]:
    studio, target, _ = vm_api
    return {
        "environment_id": target,
        "target_version": studio.client.get(f"{API}/targets").json()[0]["target_version"],
    }


def _host_action(spec: LaunchSpec) -> list[object]:
    return json.loads(base64.b64decode(shlex.split(spec.argv[-1])[-1]))


PHYSICAL = {
    "id": "a" * 64,
    "path": "/dev/sdb",
    "model": "Test SSD",
    "serial": "SSD-2",
    "size": 2**32,
    "blocked_reason": None,
}


def test_inventory_resolves_ssh_peers_once_per_response(vm_api, monkeypatch):
    studio, env, run = vm_api
    target = _target(vm_api)
    vms = studio.services.vms
    endpoints = Mock(wraps=vms._ssh_endpoints)
    monkeypatch.setattr(vms, "_ssh_endpoints", endpoints)
    disks = [PHYSICAL, dict(PHYSICAL, id="a" * 64, path="/dev/sdc")]
    run.return_value = reply({"disks": disks})
    designated = Mock(side_effect=lambda peer, paths: peer == env and "/dev/sdc" in paths)
    monkeypatch.setattr(studio.services.disks, "host_designated", designated)
    first, second = studio.client.get(f"{API}/physical-disks", params=target).json()["disks"]
    assert not first["blocked_reason"] and second["blocked_reason"]
    endpoints.assert_called_once_with()


def test_physical_disk_excludes_host_designation_and_rechecks_before_start(vm_api, monkeypatch):
    studio, env, run = vm_api
    target = _target(vm_api)
    disk = dict(
        PHYSICAL,
        controllers=[dict(id="c" * 64, path="/dev/nvme3")],
        alternate_paths=[dict(id="b" * 64, path="/dev/sdc")],
    )
    payload = dict(target, machine_id=MACHINE_ID, physical_disk_ids=["c" * 64], confirmed=True)
    run.return_value = reply({"disks": [disk]})
    designated = Mock(return_value=True)
    monkeypatch.setattr(studio.services.disks, "host_designated", designated)
    refresh = AsyncMock()
    monkeypatch.setattr(studio.services.disks, "inventory", refresh)
    listed = studio.client.get(f"{API}/physical-disks", params=target)
    assert "허용 디스크" in listed.json()["disks"][0]["blocked_reason"]
    designated.assert_called_with(env, frozenset({"/dev/sdb", "/dev/sdc", "/dev/nvme3"}))
    denied = studio.client.post(f"{API}/machines/start", json=payload)
    assert denied.status_code == 409
    refresh.assert_awaited_once_with(env, refresh=True)
    assert _host_action(run.await_args.args[0])[0] == "physical_disks"
    run.return_value = reply({"disks": []})
    assert studio.client.post(f"{API}/machines/start", json=payload).status_code == 409
    assert _host_action(run.await_args.args[0])[0] == "physical_disks"

    designated.return_value = False
    track = Mock()
    monkeypatch.setattr(studio.services.disks, "set_vm_paths", track)
    run.return_value = reply(dict(RUNNING, image=None, machine_id=MACHINE_ID, physical_disk=disk))
    assert studio.client.post(f"{API}/machines/start", json=payload).status_code == 200
    assert track.call_args_list[0].args == (env, None)
    track.assert_called_with(env, frozenset({"/dev/sdb", "/dev/sdc", "/dev/nvme3"}))
    run.return_value = reply(dict(RUNNING, state="stopped", vm_id=None, image=None))
    assert studio.client.get(f"{API}/status", params=target).status_code == 200
    track.assert_called_with(env, frozenset())


async def test_ssh_key_change_preserves_vm_check_until_requery_or_deletion(vm_api, monkeypatch):
    studio, env, run = vm_api
    services = studio.services
    target = _target(vm_api)
    run.return_value = reply(
        dict(RUNNING, image=None, machine_id=MACHINE_ID, physical_disk=PHYSICAL)
    )
    assert studio.client.get(f"{API}/status", params=target).status_code == 200
    host_id = env.removeprefix("ssh:")
    host = services.environments.get_ssh_host(host_id)
    spec = SshHostSpec(**host.model_dump(exclude={"id", "identity_file"}), identity_file="new-key")
    services.environments.update_ssh_host(host_id, spec)
    assert services.state.snapshot().vm_disk_checks
    refresh = AsyncMock()
    monkeypatch.setattr(services.disks, "inventory", refresh)
    await services.vms.check_host_disks(env, True)
    refresh.assert_awaited_once_with(env, refresh=True)
    services.environments.delete_ssh_host(host_id)
    assert services.state.snapshot().vm_disk_checks
    new_env = "ssh:" + services.environments.create_ssh_host(spec).id
    run.return_value = reply({"error": "disconnected"})
    with pytest.raises(ConflictError, match="VM"):
        await services.vms.check_host_disks(new_env)
    run.return_value = reply(dict(RUNNING, state="stopped", vm_id=None, image=None))
    await services.vms.check_host_disks(new_env)
    assert not services.state.snapshot().vm_disk_checks


async def test_same_ssh_endpoint_shares_vm_and_shell_disk_checks(vm_api, monkeypatch):
    studio, env, run = vm_api
    services = studio.services
    target = _target(vm_api)
    duplicate = services.environments.create_ssh_host(
        SshHostSpec(name="second", host="LINUX.INVALID", port=2202, user="guest")
    )
    peer = f"ssh:{duplicate.id}"
    refresh = AsyncMock()
    monkeypatch.setattr(services.disks, "inventory", refresh)
    selected = Mock(side_effect=lambda host, paths=None: host == peer)
    monkeypatch.setattr(services.disks, "host_designated", selected)
    run.return_value = reply({"disks": [PHYSICAL]})
    payload = dict(target, machine_id=MACHINE_ID, physical_disk_id=PHYSICAL["id"], confirmed=True)
    assert studio.client.post(f"{API}/machines/start", json=payload).status_code == 409
    refresh.assert_awaited_once_with(peer, refresh=True)
    assert _host_action(run.await_args.args[0])[0] == "physical_disks"

    selected.side_effect = None
    selected.return_value = False
    track = Mock()
    monkeypatch.setattr(services.disks, "set_vm_paths", track)
    run.return_value = reply(
        dict(RUNNING, image=None, machine_id=MACHINE_ID, physical_disk=PHYSICAL)
    )
    assert studio.client.post(f"{API}/machines/start", json=payload).status_code == 200
    track.assert_any_call(peer, None)
    track.assert_any_call(peer, frozenset({"/dev/sdb"}))
    services.environments.delete_ssh_host(env.removeprefix("ssh:"))
    run.return_value = reply({"error": "disconnected"})
    with pytest.raises(ConflictError, match="VM"):
        await services.vms.check_host_disks(peer)


async def test_vm_check_survives_switch_to_another_ssh_endpoint_and_back(vm_api):
    studio, env, run = vm_api
    services = studio.services
    host_id = env.removeprefix("ssh:")
    original = services.environments.get_ssh_host(host_id).model_dump(exclude={"id"})
    run.return_value = reply(
        dict(RUNNING, image=None, machine_id=MACHINE_ID, physical_disk=PHYSICAL)
    )
    await services.vms.status(env)
    checks = services.state.snapshot().vm_disk_checks
    assert len(checks) == 1
    services.environments.update_ssh_host(host_id, SshHostSpec(**{**original, "host": "b.invalid"}))
    run.return_value = reply(dict(RUNNING, state="stopped", vm_id=None, image=None))
    await services.vms.status(env)
    assert services.state.snapshot().vm_disk_checks == checks
    services.environments.update_ssh_host(host_id, SshHostSpec(**original))
    run.return_value = reply({"error": "disconnected"})
    with pytest.raises(ConflictError, match="VM"):
        await services.vms.check_host_disks(env)


async def test_restart_restores_vm_disk_check_before_host_designation(vm_api, monkeypatch):
    studio, env, run = vm_api
    services = studio.services
    target = _target(vm_api)
    payload = dict(machine_id=MACHINE_ID, physical_disk_id=PHYSICAL["id"], confirmed=True)
    run.return_value = reply(
        dict(RUNNING, image=None, machine_id=MACHINE_ID, physical_disk=PHYSICAL)
    )
    assert (
        studio.client.post(f"{API}/machines/start", json={**target, **payload}).status_code == 200
    )
    state = StateStore(services.state.path)
    (check,) = state.snapshot().vm_disk_checks
    assert check.endpoint.startswith("ssh:") and check.endpoint != env
    track = Mock()
    monkeypatch.setattr(services.disks, "set_vm_paths", track)
    restored = VmService(
        services.environments, services.terminals, services.exec, disks=services.disks, state=state
    )
    track.assert_called_once_with(env, None)
    await restored.check_host_disks(env)
    track.assert_called_with(env, frozenset({"/dev/sdb"}))
    run.return_value = reply({"error": "disconnected"})
    with pytest.raises(ConflictError, match="VM"):
        await restored.check_host_disks(env)
    assert state.snapshot().vm_disk_checks
    run.return_value = reply(dict(RUNNING, state="stopped", vm_id=None, image=None))
    await restored.check_host_disks(env)
    assert not StateStore(state.path).snapshot().vm_disk_checks
    track.assert_called_with(env, frozenset())


def test_physical_disk_ssh_selection_and_start(vm_api) -> None:
    studio, _, run = vm_api
    client = studio.client
    target = _target(vm_api)
    url = f"{API}/physical-disks"
    token = client.post("/api/studio/cli-token").json()["token"]
    assert (
        client.get(url, params=target, headers={"Authorization": f"Bearer {token}"}).status_code
        == 403
    )
    assert client.get(url, params={**target, "target_version": "stale"}).status_code == 409
    run.assert_not_called()
    run.return_value = reply({"disks": [PHYSICAL]})
    assert client.get(url, params=target).json() == {"disks": [PHYSICAL]}
    assert _host_action(run.await_args.args[0]) == ["physical_disks", "", False]
    controller = dict(path="/dev/nvme4", model="SSD", serial="SN4", blocked_reason="No namespace")
    inventory = {"disks": [], "unmapped_controllers": [controller]}
    run.return_value = reply(inventory)
    assert client.get(url, params=target).json() == inventory
    payload = {"machine_id": MACHINE_ID, "physical_disk_id": PHYSICAL["id"], "confirmed": True}
    run.return_value = reply(
        {**RUNNING, "image": None, "machine_id": MACHINE_ID, "physical_disk": PHYSICAL}
    )
    response = client.post(f"{API}/machines/start", json={**target, **payload})
    assert response.json()["physical_disk"] == PHYSICAL
    assert _host_action(run.await_args.args[0]) == ["machine_start", payload, False]
    run.return_value = reply({"error": "inventory unavailable"})
    assert client.get(url, params=target).status_code == 503


@pytest.mark.parametrize(
    "extra",
    [
        {"nvme_controller_id": "a" * 64},
        {"nvme_controller_id": "0000:01:00.0", "confirmed": True},
        {"physical_disk_ids": [], "confirmed": True},
        {"physical_disk_ids": ["a" * 64, "a" * 64], "confirmed": True},
        {"physical_disk_ids": ["a" * 64, "/dev/sda"], "confirmed": True},
        {"physical_disk_ids": ["a" * 64], "physical_disk_id": "b" * 64, "confirmed": True},
        {"physical_disk_ids": ["a" * 64], "nvme_controller_ids": ["c" * 64], "confirmed": True},
        {"nvme_controller_ids": ["a" * 64, "a" * 64], "confirmed": True},
        {"nvme_controller_ids": ["a" * 64, "b" * 64]},
        {"nvme_controller_id": "a" * 64, "physical_disk_id": "b" * 64, "confirmed": True},
        {"nvme_controller_id": "a" * 64, "confirmed": True, "bdf": "0000:01:00.0"},
        {"physical_disk_id": PHYSICAL["id"]},
        {"physical_disk_id": PHYSICAL["id"], "confirmed": 1},
        {"physical_disk_id": "/dev/sda", "confirmed": True},
        {"physical_disk_id": "a" * 65, "confirmed": True},
        {"path": "/dev/sda", "confirmed": True},
        {"confirmed": True},
    ],
)
def test_invalid_physical_disk_requests_never_connect(vm_api, extra) -> None:
    studio, _, run = vm_api
    body = {**_target(vm_api), "machine_id": MACHINE_ID, **extra}
    assert studio.client.post(f"{API}/machines/start", json=body).status_code == 422
    run.assert_not_called()


def test_physical_disk_selection_is_resolved_again_on_host(monkeypatch) -> None:
    inventory = Mock(
        side_effect=[
            [PHYSICAL],
            [{**PHYSICAL, "blocked_reason": "system"}],
            [{**PHYSICAL, "id": "b" * 64}],
            [PHYSICAL, PHYSICAL],
        ]
    )
    monkeypatch.setattr(vm_host, "physical_disks", inventory, raising=False)
    assert vm_host.resolve_physical_disks(PHYSICAL["id"]) == [PHYSICAL]
    for _ in range(3):
        with pytest.raises(vm_host.Conflict):
            vm_host.resolve_physical_disks(PHYSICAL["id"])
    with pytest.raises(vm_host.Conflict):
        vm_host.control("machine_start", {"physical_disk_id": PHYSICAL["id"]})


def test_wsl_does_not_offer_host_disks_or_accept_a_selection(vm_api, monkeypatch) -> None:
    studio, _, run = vm_api
    env = Environment(id="wsl:Ubuntu", label="Ubuntu", kind="wsl", location="wsl")
    monkeypatch.setattr(
        studio.services.environments,
        "_detected",
        _Detected(shells={env.id: LocalShell(env, "wsl.exe")}, ssh="ssh"),
    )
    dest = {"environment_id": env.id}
    assert studio.client.get(f"{API}/physical-disks", params=dest).status_code == 422
    request = {
        **dest,
        "machine_id": MACHINE_ID,
        "physical_disk_id": PHYSICAL["id"],
        "confirmed": True,
    }
    assert studio.client.post(f"{API}/machines/start", json=request).status_code == 422
    run.assert_not_called()


@pytest.mark.parametrize(
    "guest, bus", [("linux", "virtio-blk-pci"), (vm_host.SERVER, "ide-hd,bus=ide.1")]
)
def test_physical_disk_uses_separate_paused_raw_device(guest, bus) -> None:
    filename = "/dev/fdset/4"
    args = vm_host.physical_options({"guest": guest}, filename)
    assert args[:2] == ["-S", "-blockdev"]
    assert json.loads(args[2]) == {
        "driver": "raw",
        "node-name": "ssphysical",
        "read-only": False,
        "file": {"driver": "host_device", "filename": filename},
    }
    assert args[3:] == ["-device", f"{bus},drive=ssphysical,id=physical,serial=SSD-STUDIO-DATA"]


def test_physical_disk_qmp_checks_distinguish_unnamed_drives(monkeypatch) -> None:
    root = {
        "node-name": "ssdisk",
        "file": "root",
        "drv": "qcow2",
        "ro": False,
        "backing_file_depth": 0,
    }
    physical = {
        **root,
        "node-name": "ssphysical",
        "file": "host",
        "drv": "raw",
        "image": {"virtual-size": PHYSICAL["size"]},
    }
    cd = {"drv": "raw", "file": "media", "ro": True}
    blocks = [{"device": "", "inserted": node} for node in (root, physical)]
    blocks.append({"device": "ssiso", "inserted": cd})
    monkeypatch.setattr(vm_host, "command", Mock(return_value=blocks))
    record = {"iso": "boot.iso", "physical_disk": PHYSICAL, "physical_filename": "host"}
    assert vm_host.check_blocks(None, record, "root", "media") == "boot.iso"
    with pytest.raises(ValueError):
        vm_host.check_blocks(None, {}, "root", "media")
    for changed in (
        {"ro": True},
        {"file": "wrong"},
        {"drv": "qcow2"},
        {"image": {}},
        {"node-name": "ssdisk"},
    ):
        blocks[1]["inserted"] = {**physical, **changed}
        with pytest.raises(ValueError):
            vm_host.check_blocks(None, record, "root", "media")


def test_profile_qmp_checks_bind_disk_to_the_selected_revision(monkeypatch) -> None:
    profile = {"id": "a" * 32, "revision": "b" * 64}
    record = {"ssd_profile": profile}
    root = {
        "node-name": "ssdisk",
        "file": "root",
        "drv": "qcow2",
        "ro": False,
        "backing_file_depth": 0,
    }
    device = {
        "node-name": "ssfreeze",
        "drv": "null-co",
        "ro": False,
        "image": {"virtual-size": 1024**3},
    }
    blocks = [
        {"device": "", "inserted": root},
        {"device": "", "inserted": device, "qdev": vm_host.profile_device(profile)},
    ]
    monkeypatch.setattr(vm_host, "command", Mock(return_value=blocks))
    assert vm_host.check_blocks(None, record, "root", "media") is None
    for change in ({"drv": "host_device"}, {"image": {}}, {"ro": True}):
        blocks[1]["inserted"] = {**device, **change}
        with pytest.raises(ValueError):
            vm_host.check_blocks(None, record, "root", "media")
    blocks[1]["inserted"] = device
    profile["revision"] = "c" * 64
    with pytest.raises(ValueError):
        vm_host.check_blocks(None, record, "root", "media")


def test_windows_rechecks_after_qemu_open_and_quits_on_change(monkeypatch) -> None:
    monkeypatch.setattr(vm_host.sys, "platform", "win32")
    command = Mock(return_value={"status": "prelaunch"})
    monkeypatch.setattr(vm_host, "command", command)
    monkeypatch.setattr(vm_host, "mounted_iso", lambda *_: None, raising=False)
    monkeypatch.setattr(
        vm_host, "physical_disks", Mock(side_effect=[[PHYSICAL], []]), raising=False
    )
    record = {"physical_disk": PHYSICAL, "iso": None}
    vm_host.resume_physical(None, record)
    with pytest.raises(vm_host.Conflict):
        vm_host.resume_physical(None, record)
    assert [call.args[1] for call in command.call_args_list] == [
        "query-status",
        "cont",
        "query-status",
        "quit",
    ]


@pytest.mark.parametrize(
    ("route", "action", "data"),
    [
        ("machines/create", "create", MACHINE),
        (
            "machines/update",
            "update",
            {**{k: v for k, v in MACHINE.items() if k != "disk_gb"}, "machine_id": MACHINE_ID},
        ),
        ("machines/start", "machine_start", {"machine_id": MACHINE_ID}),
        ("machines/delete", "delete", {"machine_id": MACHINE_ID, "confirmed": True}),
        ("power", "power", {"vm_id": "live-instance", "action": "eject"}),
        ("power", "power", {"vm_id": "live-instance", "action": "force", "confirmed": True}),
        ("isos/delete", "iso_delete", {"name": "setup.ISO", "confirmed": True}),
    ],
)
def test_persistent_vm_routes_use_fixed_host_actions(vm_api, route, action, data) -> None:
    studio, target, run = vm_api
    state = {
        **RUNNING,
        "image": None,
        "machine_id": MACHINE_ID,
        "machines": [{**MACHINE, "machine_id": MACHINE_ID}],
        "isos": ["setup.ISO"],
        "iso": "setup.ISO",
        "graphics": True,
    }
    run.return_value = reply(state)
    body = {**_target(vm_api), **data}
    response = studio.client.post(f"{API}/{route}", json=body)
    assert response.status_code == 200
    assert response.json() == {
        **expected_status(state, target),
        "started_vm_id": state["vm_id"] if action == "machine_start" else None,
        "machines": [{**MACHINE, "machine_id": MACHINE_ID, "guest": "linux", "force_tcg": False}],
        "environment_id": target,
    }
    assert _host_action(run.await_args.args[0]) == [action, data, False]
    run.reset_mock()
    body["target_version"] = "stale"
    response = studio.client.post(f"{API}/{route}", json=body)
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "environment_changed"
    run.assert_not_called()


@pytest.mark.parametrize(
    "bad_settings",
    [
        {"name": "\t"},
        {"name": " "},
        {"iso": None},
        {"iso": "../setup.iso"},
        {"iso": ".hidden.iso"},
        {"boot": "network"},
        {"cpus": True},
        {"force_tcg": "false"},
        {"cpus": 33},
        {"memory_mb": "1024"},
        {"memory_mb": 65537},
        {"disk_gb": 0},
        {"guest": "unknown"},
        {"guest": "windows-11", "memory_mb": 4095, "disk_gb": 64},
        {"guest": "windows-11", "memory_mb": 4096, "disk_gb": 63},
        {"guest": "windows-11", "memory_mb": 4096, "disk_gb": 64, "cpus": 1},
        {"guest": "windows-11", "memory_mb": 4096, "disk_gb": 64, "force_tcg": True},
        {"guest": "windows-server-2025", "memory_mb": 4095, "disk_gb": 32},
        {"guest": "windows-server-2025", "memory_mb": 4096, "disk_gb": 31},
        {"args": ["-nic", "user"]},
    ],
)
def test_invalid_machine_settings_never_connect(vm_api, bad_settings) -> None:
    studio, _, run = vm_api
    response = studio.client.post(
        f"{API}/machines/create", json={**_target(vm_api), **MACHINE, **bad_settings}
    )
    assert response.status_code == 422
    run.assert_not_called()


@pytest.mark.parametrize(
    ("route", "data"),
    [
        ("machines/start", {"machine_id": "../escape"}),
        (
            "machines/update",
            {
                **{k: v for k, v in MACHINE.items() if k != "disk_gb"},
                "machine_id": MACHINE_ID,
                "guest": "windows-server-2025",
            },
        ),
        (
            "machines/update",
            {
                **{k: v for k, v in MACHINE.items() if k != "disk_gb"},
                "machine_id": MACHINE_ID,
                "iso": None,
            },
        ),
        ("machines/delete", {"machine_id": MACHINE_ID, "confirmed": 1}),
        ("isos/delete", {"name": "setup.ISO", "confirmed": False}),
        ("power", {"vm_id": "live-instance", "action": "reset"}),
        ("power", {"vm_id": "live-instance", "action": "force", "confirmed": "true"}),
    ],
)
def test_invalid_vm_control_never_connects(vm_api, route, data) -> None:
    studio, _, run = vm_api
    response = studio.client.post(f"{API}/{route}", json={**_target(vm_api), **data})
    assert response.status_code == 422
    run.assert_not_called()


@pytest.mark.parametrize(
    "accelerator, cpu", [("kvm", "host"), ("tcg", "max"), ("whpx", "Westmere")]
)
@pytest.mark.parametrize("profile", [vm_host.SERVER, vm_host.WIN10])
def test_windows_guest_devices(accelerator: str, cpu: str, profile: str) -> None:
    guest = {**MACHINE, "guest": profile, "memory_mb": 4096, "disk_gb": 32}
    settings = vm_host.settings(guest)
    assert vm_host.guest_options(settings, accelerator) == ["-machine", "q35", "-cpu", cpu]
    disk = vm_host.disk_options(settings, "/dev/fdset/1")
    assert disk[0] == "-blockdev"
    assert json.loads(disk[1]) == {
        "driver": "qcow2",
        "node-name": "ssdisk",
        "backing": None,
        "file": {"driver": "file", "filename": "/dev/fdset/1"},
    }
    assert disk[2:] == [
        "-device",
        "ide-hd,bus=ide.0,drive=ssdisk,id=system",
        "-boot",
        "order=c,once=d",
    ]
    assert vm_host.cd_options(settings, "/dev/fdset/3") == [
        "-drive",
        "file=/dev/fdset/3,if=ide,index=2,id=ssiso,media=cdrom,format=raw,readonly=on",
    ]


@pytest.mark.parametrize("limits", [{"memory_mb": 4095}, {"disk_gb": 31}])
def test_host_enforces_windows_guest_minimum(limits: dict[str, int]) -> None:
    with pytest.raises(vm_host.Conflict):
        vm_host.settings(
            {**MACHINE, "guest": vm_host.SERVER, "memory_mb": 4096, "disk_gb": 32, **limits}
        )


def test_legacy_linux_guest_keeps_devices() -> None:
    settings = vm_host.settings(MACHINE)
    assert settings["guest"] == "linux"
    assert vm_host.guest_options(settings, "kvm") == []
    assert vm_host.disk_options(settings, "/dev/fdset/1")[3] == (
        "virtio-blk-pci,drive=ssdisk,id=system"
    )
    assert vm_host.cd_options(settings, "/dev/fdset/3") == [
        "-drive",
        "file=/dev/fdset/3,if=ide,id=ssiso,media=cdrom,format=raw,readonly=on",
    ]


def test_host_preserves_guest_on_update_and_eject(monkeypatch) -> None:
    saved = {
        **MACHINE,
        "machine_id": MACHINE_ID,
        "guest": vm_host.SERVER,
        "memory_mb": 4096,
        "disk_gb": 32,
        "inode": 123,
    }
    write = Mock()
    monkeypatch.setattr(vm_host, "machine", lambda _: saved)
    monkeypatch.setattr(vm_host, "images", lambda _: [MACHINE["iso"]])
    monkeypatch.setattr(vm_host, "write_json", write, raising=False)
    monkeypatch.setattr(vm_host, "mounted_iso", lambda *_: False, raising=False)
    vm_host.save_machine({**saved, "name": "Renamed", "guest": "linux"})
    assert write.call_args.args[1]["name"] == "Renamed"
    assert write.call_args.args[1]["guest"] == vm_host.SERVER
    write.reset_mock()
    vm_host.power(None, {"machine_id": MACHINE_ID, "iso": saved["iso"]}, {"action": "eject"})
    settings = write.call_args_list[0].args[1]
    assert settings["guest"] == vm_host.SERVER
    assert settings["boot"] == "disk" and settings["iso"] is None


def _stub_pipe(vm_api, monkeypatch, source: str, closed: Event | None = None) -> list[LaunchSpec]:
    studio, _, _ = vm_api
    open_pipe = studio.services.exec.open_pipe
    seen = []

    @asynccontextmanager
    async def launch(spec: LaunchSpec) -> AsyncIterator[ExecPipe]:
        seen.append(spec)
        # Substitute the remote controller but exercise the real Linux bootstrap and binary framing.
        bootstrap = shlex.split(spec.argv[-1])[-2]
        assert b"def launch_win11(" in zlib.decompress(spec.stdin_prefix)
        stub = zlib.compress(source.encode()).ljust(len(spec.stdin_prefix))
        async with open_pipe(
            replace(spec, argv=[sys.executable, "-I", "-c", bootstrap], stdin_prefix=stub)
        ) as pipe:
            yield pipe
        if closed is not None:
            closed.set()

    monkeypatch.setattr(studio.services.exec, "open_pipe", launch)
    return seen


@pytest.mark.parametrize("size_adjustment", [0, -1, 1])
def test_iso_upload_ends_with_binary_digest(vm_api, monkeypatch, size_adjustment) -> None:
    studio, _, _ = vm_api
    payload = bytes(range(256)) * 1024
    size = len(payload) + size_adjustment
    source = f"""
import hashlib, json, os, sys
assert 'PRIVATE_API_KEY' not in os.environ
payload = sys.stdin.buffer.read({size})
checksum = hashlib.sha256(payload)
assert len(payload) == {size}
assert sys.stdin.buffer.read() == checksum.digest()
print(json.dumps(dict(name='setup.ISO', sha256=checksum.hexdigest())))
"""
    monkeypatch.setenv("PRIVATE_API_KEY", "sensitive")
    seen = _stub_pipe(vm_api, monkeypatch, source)
    response = studio.client.post(
        f"{API}/isos/upload",
        params={**_target(vm_api), "name": "setup.ISO", "size": size},
        headers={"content-type": "application/octet-stream"},
        content=payload,
    )
    (spec,) = seen
    assert _host_action(spec) == ["upload", {"name": "setup.ISO", "size": size}, False]
    assert {"-T", "StrictHostKeyChecking=yes", "ClearAllForwardings=yes"} <= set(spec.argv)
    if size_adjustment:
        assert response.status_code == 422
    else:
        assert response.status_code == 200
        assert response.json() == {
            "name": "setup.ISO",
            "sha256": hashlib.sha256(payload).hexdigest(),
        }


def test_iso_upload_can_fail_before_receiving_body(vm_api, monkeypatch) -> None:
    studio, _, _ = vm_api
    seen = _stub_pipe(vm_api, monkeypatch, 'print(\'{"conflict":"Already exists"}\')')
    payload = bytes(2_000_000)
    response = studio.client.post(
        f"{API}/isos/upload",
        params={**_target(vm_api), "name": "setup.iso", "size": len(payload)},
        headers={"content-type": "application/octet-stream"},
        content=payload,
    )
    assert len(seen) == 1 and response.status_code == 409
    assert response.json()["error"]["code"] == "vm_conflict"


async def test_iso_upload_closes_input_after_browser_disconnect(
    vm_api, monkeypatch, tmp_path: Path
) -> None:
    studio, _, _ = vm_api
    received = tmp_path / "received.bin"
    source = f"""
from pathlib import Path
import sys
Path({str(received)!r}).write_bytes(sys.stdin.buffer.read())
"""
    seen = _stub_pipe(vm_api, monkeypatch, source)
    incomplete = bytes(range(256))
    messages = iter(
        [
            {"type": "http.request", "body": incomplete, "more_body": True},
            {"type": "http.disconnect"},
        ]
    )

    async def receive() -> Message:
        return next(messages)

    request = Request({"type": "http"}, receive)
    query = VmIsoUploadQuery.model_validate({**_target(vm_api), "name": "setup.ISO", "size": "512"})
    with pytest.raises(InvalidRequestError, match=r"ISO 전송이 취소되었습니다\."):
        await _upload_iso(studio.services.vms, request, query)
    assert len(seen) == 1
    assert received.read_bytes() == incomplete


def test_graphics_is_binary_and_requires_browser_origin(vm_api, monkeypatch) -> None:
    studio, _, _ = vm_api
    source = """
import sys
sys.stdout.buffer.write(b'RFB 003.008\\n')
sys.stdout.buffer.flush()
sys.stdout.buffer.write(sys.stdin.buffer.read(3))
sys.stdout.buffer.flush()
sys.stdin.buffer.read()
"""
    closed = Event()
    seen = _stub_pipe(vm_api, monkeypatch, source, closed)
    url = studio.ws_url(f"{API}/graphics")
    params = {**_target(vm_api), "vm_id": "live-instance"}
    headers = {"origin": ORIGIN}
    cli_token = studio.client.post("/api/studio/cli-token").json()["token"]
    with (
        pytest.raises(WebSocketDisconnect),
        studio.client.websocket_connect(url, params=params, subprotocols=["binary"]),
    ):
        pytest.fail("missing origin")
    with (
        pytest.raises(WebSocketDisconnect),
        studio.client.websocket_connect(
            url,
            params=params,
            headers={**headers, "authorization": f"Bearer {cli_token}"},
            subprotocols=["binary"],
        ),
    ):
        pytest.fail("CLI token")
    with (
        pytest.raises(WebSocketDisconnect),
        studio.client.websocket_connect(
            url,
            params={**params, "target_version": "stale"},
            headers=headers,
            subprotocols=["binary"],
        ),
    ):
        pytest.fail("stale target")
    assert not seen
    with studio.client.websocket_connect(
        url, params=params, headers=headers, subprotocols=["binary"]
    ) as websocket:
        assert websocket.accepted_subprotocol == "binary"
        assert websocket.receive_bytes() == b"RFB 003.008\n"
        websocket.send_bytes(b"\xff\x80\x00")
        assert websocket.receive_bytes() == b"\xff\x80\x00"
        websocket.send_text("invalid")
        with pytest.raises(WebSocketDisconnect) as exc:
            websocket.receive_bytes()
        assert exc.value.code == 1003
        assert closed.is_set()
    (spec,) = seen
    assert _host_action(spec) == ["graphics", "live-instance", False]


def test_host_refuses_overlapping_physical_or_legacy_start(monkeypatch):
    monkeypatch.setattr(vm_host, "machine", lambda _: {"machine_id": MACHINE_ID})
    request = {"machine_id": MACHINE_ID}
    runs = {"other": {"machine_id": "another", "physical_disk": PHYSICAL}}
    with pytest.raises(vm_host.Conflict, match="실제 디스크"):
        vm_host.start("machine_start", request, runs, PHYSICAL["id"])
    with pytest.raises(vm_host.Conflict, match="이전 버전"):
        vm_host.start("machine_start", request, {vm_host.LEGACY: RUNNING}, None)


def test_legacy_live_record_and_unknown_lock(tmp_path, monkeypatch):
    from contextlib import nullcontext

    monkeypatch.chdir(tmp_path)
    old = {"vm_id": MACHINE_ID, "image": "legacy.raw", "accelerator": "tcg"}
    current = Mock(return_value=old)
    monkeypatch.setattr(vm_host, "current", current, raising=False)
    monkeypatch.setattr(vm_host, "monitor", lambda *_: nullcontext(), raising=False)
    monkeypatch.setattr(vm_host, "mounted_iso", lambda *_: None, raising=False)
    monkeypatch.setattr(vm_host, "command", lambda *_: {"running": True})
    assert vm_host.inspect_runs()[vm_host.LEGACY]["vm_id"] == MACHINE_ID
    current.side_effect = FileNotFoundError("instance.json")
    assert vm_host.inspect_runs()[vm_host.LEGACY]["state"] == "unknown"


def test_multi_instance_status_and_console_with_partial_recovery(vm_api, monkeypatch):
    studio, target, run = vm_api
    params = _target(vm_api)
    healthy = {**RUNNING, "vm_id": "second", "serial": True}
    broken = {"state": "unknown", "message": "QMP failure", "vm_id": None}
    status = {
        **RUNNING,
        "vm_id": None,
        "image": None,
        "state": "unknown",
        "instances": [broken, healthy],
    }
    run.return_value = reply(status)
    client = studio.client
    result = client.get(f"{API}/status", params=params).json()
    assert result["state"] == "unknown" and result["vm_id"] is None
    assert result["instances"][1]["vm_id"] == "second"
    console = AsyncMock(
        return_value=Terminal(
            id="test",
            vm_id="second",
            title="console",
            environment=Environment(id=target, label="host", kind="ssh", location="remote"),
            created_at=datetime.now(UTC),
        )
    )
    monkeypatch.setattr(studio.services.terminals, "create_console", console)
    assert client.post(f"{API}/console", json={**params, "vm_id": "first"}).status_code == 409
    assert client.post(f"{API}/console", json={**params, "vm_id": "second"}).status_code == 200
    assert console.await_args is not None
    assert console.await_args.kwargs["vm_id"] == "second"
    run.return_value = reply({**status, "state": "running", "instances": [healthy, healthy]})
    assert client.get(f"{API}/status", params=params).json()["state"] == "unknown"


def test_snapshot_separates_live_acceleration_from_host_capabilities(monkeypatch):
    monkeypatch.setattr(vm_host, "images", lambda *_: [])
    monkeypatch.setattr(vm_host, "inventory", lambda: [])
    monkeypatch.setattr(vm_host, "free_bytes", lambda: 4096)
    caps = {"qemu": True, "accelerator": "kvm", "graphics": True, "qemu_img": False}
    instance = {
        "message": "TCG",
        "vm_id": "one",
        "accelerator": "tcg",
        "state": "running",
        "graphics": False,
        "image": "x.raw",
    }
    single = vm_host.status({"a": instance}, caps)
    assert single["host_graphics"] and not single["graphics"]
    assert single["host_accelerator"] == "kvm" and single["accelerator"] == "tcg"
    second = {**instance, "vm_id": "two", "image": "y.img"}
    both = vm_host.status({"a": instance, "b": second}, caps, "two")
    assert both["vm_id"] is None and both["image"] is None
    assert both["started_vm_id"] == "two" and both["instances"] == [instance, second]


@pytest.mark.parametrize("guest", ["windows-10", "windows-11"])
def test_nvme_ssh_selection_and_recovery(vm_api, guest):
    studio, _, run = vm_api
    client = studio.client
    target = _target(vm_api)
    url = f"{API}/nvme-controllers"
    token = client.post("/api/studio/cli-token").json()["token"]
    headers = {"Authorization": f"Bearer {token}"}
    assert client.get(url, params=target, headers=headers).status_code == 403
    assert client.get(url, params={**target, "target_version": "stale"}).status_code == 409
    payload = dict(machine_id=MACHINE_ID, nvme_controller_id="a" * 64, confirmed=True)
    start = f"{API}/machines/start"
    assert client.post(start, json={**target, **payload}, headers=headers).status_code == 403
    assert (
        client.post(start, json={**target, **payload, "target_version": "old"}).status_code == 409
    )
    run.assert_not_called()
    item = dict(
        id="a" * 64,
        bdf="0000:02:00.0",
        vendor="0x1234",
        device="0x5678",
        model="LAB",
        serial="test",
        driver="nvme",
        group="9",
        namespaces=[dict(name="nvme1n1", nsid=1, size=4096)],
        blocked_reason=None,
    )
    run.return_value = reply(dict(controllers=[item]))
    assert client.get(url, params=target).json() == {"controllers": [item]}
    assert _host_action(run.await_args.args[0]) == ["nvme_controllers", "", False]
    machine = dict(
        MACHINE,
        guest=guest,
        memory_mb=4096,
        disk_gb=64,
        machine_id=MACHINE_ID,
        iso=None,
        boot="disk",
    )
    if guest == "windows-11":
        machine["nvme_evidence"] = "e" * 64
    ready = dict(
        RUNNING,
        state="stopped",
        vm_id=None,
        machines=[machine],
        graphics=True,
        windows11=dict(blocked_reason=None),
        accelerator="kvm",
        kvm=True,
    )
    run.return_value = reply(ready)
    if guest == "windows-11":
        for extra in ({}, {"win11_acceptance": "f" * 64}):
            assert client.post(start, json={**target, **payload, **extra}).status_code == 409
            assert _host_action(run.await_args.args[0])[0] == "status"
        payload["win11_acceptance"] = "e" * 64
    instance = dict(
        state="running", vm_id="this-run", machine_id=MACHINE_ID, nvme_controller=item, message="ok"
    )
    run.return_value = reply(
        dict(RUNNING, instances=[instance], vm_id="this-run", image=None, machine_id=MACHINE_ID)
    )
    run.side_effect = [reply(ready), run.return_value]
    response = client.post(start, json={**target, **payload})
    assert response.status_code == 200, response.text
    assert response.json()["instances"][0]["nvme_controller"] == item
    assert _host_action(run.await_args.args[0]) == ["machine_start", payload, False]
    run.side_effect = None
    for state in ["restoring", "failed"]:
        instance.update(state="unknown", nvme_recovery=state)
        run.return_value = reply(dict(RUNNING, state="unknown", instances=[instance], vm_id=None))
        assert (
            client.get(f"{API}/status", params=target).json()["instances"][0]["nvme_recovery"]
            == state
        )
    run.return_value = ExecResult(exit_code=255, stdout="", stderr="disconnect", duration_ms=1)
    assert client.get(f"{API}/status", params=target).json()["state"] == "unknown"


def test_win11_ssh_and_windows_boundary(vm_api, monkeypatch):
    studio, _, run = vm_api
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    client = studio.client
    linux, windows = client.get(f"{API}/targets").json()
    request = dict(MACHINE, guest="windows-11", memory_mb=4096, disk_gb=64)

    def create(target, version):
        return client.post(
            f"{API}/machines/create",
            json=dict(request, environment_id=target["id"], target_version=version),
        )

    assert create(windows, windows["target_version"]).status_code == 422
    assert create(linux, "stale").status_code == 409
    run.assert_not_called()
    assert create(linux, linux["target_version"]).status_code == 200
    spec = run.call_args.args[0]
    assert len(spec.argv[-1]) < 8192 and b"def launch_win11(" in zlib.decompress(spec.stdin_prefix)
    assert _host_action(spec) == ["create", request, False]


def test_ssh_start_many_physical_disks(vm_api):
    studio, _, run = vm_api
    disks = [PHYSICAL, dict(PHYSICAL, id="b" * 64, path="/dev/sdc")]
    payload = dict(
        machine_id=MACHINE_ID, physical_disk_ids=[d["id"] for d in disks], confirmed=True
    )
    run.return_value = reply(
        dict(
            RUNNING, image=None, machine_id=MACHINE_ID, physical_disk=PHYSICAL, physical_disks=disks
        )
    )
    response = studio.client.post(f"{API}/machines/start", json={**_target(vm_api), **payload})
    assert response.status_code == 200
    assert response.json()["instances"][0]["physical_disks"] == disks
    assert _host_action(run.await_args.args[0]) == ["machine_start", payload, False]


def test_shared_namespace_expands_once(monkeypatch):
    controllers = [dict(id=c * 64, path=f"/dev/nvme{i}") for i, c in enumerate("cd")]
    shared = dict(PHYSICAL, controllers=controllers)
    other = dict(PHYSICAL, id="b" * 64, path="/dev/nvme1n2", controllers=controllers[1:])
    monkeypatch.setattr(vm_host, "physical_disks", lambda: [shared, other], raising=False)
    assert vm_host.resolve_physical_disks([c["id"] for c in controllers]) == [shared, other]


@pytest.mark.parametrize("guest", ["linux", "windows-10"])
def test_large_block_set_uses_distinct_guest_devices(guest):
    args = []
    for i in range(128):
        args.extend(vm_host.physical_options({"guest": guest}, f"/dev/fdset/{i + 10}", i))
    assert args.count("-S") == 1
    devices = [arg for arg in args if "drive=ssphysical" in arg]
    assert len({arg.split("serial=")[1] for arg in devices}) == 128
    if guest == "windows-10":
        buses = {arg.split("bus=")[1].split(",")[0] for arg in devices}
        assert len(buses) == 128 and not {"ide.0", "ide.2"} & buses
    else:
        assert sum("virtio-scsi-pci" in arg for arg in args) == 1
        assert sum("scsi-hd" in arg for arg in args) == 112
