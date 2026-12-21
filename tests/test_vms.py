"""VM 사용자 API와 전송 경계. 실제 WSL2·SSH는 integration/test_vm_live.py에서 검증한다."""

from __future__ import annotations

import base64
import hashlib
import json
import shlex
import sys
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal
from unittest.mock import AsyncMock, Mock

import pytest
from starlette.requests import Request
from starlette.types import Message
from starlette.websockets import WebSocketDisconnect

from ssd_studio.api.studio import VmIsoUploadQuery, _upload_iso
from ssd_studio.errors import InvalidRequestError
from ssd_studio.models import Environment, ExecResult, LaunchSpec, Terminal
from ssd_studio.services import vm_host
from ssd_studio.services.environments import SshHostSpec, _Detected, _LocalShell
from ssd_studio.services.exec import ExecPipe, ExecService
from ssd_studio.services.vms import _windows_bootstrap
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
    "iso": None,
    "qemu_version": "QEMU emulator version 9.2.0",
    "qemu_img": True,
    "kvm": False,
    "whpx": False,
    "tcg": True,
    "graphics": False,
    "free_bytes": 123456789,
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
    item, windows = client.get(f"{API}/targets").json()
    assert item["id"] == target and item["label"] == "test" and item["target_version"]
    assert item["platform"] == "linux"
    assert windows["label"] == "win" and windows["platform"] == "windows"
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
        _Detected(shells={"powershell": _LocalShell(environment, "powershell.exe")}, ssh="ssh"),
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


def _target(vm_api) -> dict[str, str]:
    studio, target, _ = vm_api
    return {
        "environment_id": target,
        "target_version": studio.client.get(f"{API}/targets").json()[0]["target_version"],
    }


def _host_action(spec: LaunchSpec) -> list[object]:
    return json.loads(base64.b64decode(shlex.split(spec.argv[-1])[-1]))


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
        **state,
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
def test_windows_guest_devices(accelerator: str, cpu: str) -> None:
    guest = {**MACHINE, "guest": vm_host.SERVER, "memory_mb": 4096, "disk_gb": 32}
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


def _stub_pipe(vm_api, monkeypatch, source: str) -> list[LaunchSpec]:
    studio, _, _ = vm_api
    open_pipe = studio.services.exec.open_pipe
    seen = []

    @asynccontextmanager
    async def launch(spec: LaunchSpec) -> AsyncIterator[ExecPipe]:
        seen.append(spec)
        async with open_pipe(replace(spec, argv=[sys.executable, "-I", "-c", source])) as pipe:
            yield pipe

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
    seen = _stub_pipe(vm_api, monkeypatch, source)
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
    (spec,) = seen
    assert _host_action(spec) == ["graphics", "live-instance", False]
