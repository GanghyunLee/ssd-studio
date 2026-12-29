"""SSH 수집 전송, 장치 귀속과 프로파일 저장 경계를 검증한다."""

import json
import re
import struct
import subprocess
import sys
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, Mock

import pytest

from ssd_studio.models import ExecResult
from ssd_studio.services.environments import SshHostSpec
from ssd_studio.services.nvme_ssh import _READ_SNAPSHOT, MAX_BYTES

API = "/api/studio/ssd-profiles"
DEVICE = dict(path="/dev/nvme3", model="Test", serial="SN42", location="240:3:17:0000")
INVENTORY = dict(devices=[DEVICE], omitted=False)
IDENTIFY = bytearray(4096)
IDENTIFY[4:8] = b"SN42"
IDENTIFY[24:28] = b"Test"
IDENTIFY[256] = 4
BUFFERS = [IDENTIFY.hex(), "bb" * 512, "cc" * 512]
DATA = dict(device=DEVICE, buffers=BUFFERS)


def reply(data=INVENTORY, **changes):
    return ExecResult(
        exit_code=changes.pop("exit_code", 0),
        stdout=json.dumps(data),
        stderr="sensitive",
        duration_ms=1,
        **changes,
    )


def add_target(studio, host="linux.invalid", **options):
    envs = studio.services.environments
    saved = envs.create_ssh_host(SshHostSpec(name=host, host=host, **options))
    env = envs.get(f"ssh:{saved.id}")
    return dict(environment_id=env.id, connection_version=env.connection_version)


@pytest.fixture
def remote(make_studio, monkeypatch):
    studio = make_studio()
    run = AsyncMock(return_value=reply())
    monkeypatch.setattr(studio.services.exec, "run_spec", run)
    return studio, add_target(studio), run


def select(studio, target):
    response = studio.client.get(f"{API}/devices", params=target)
    assert response.status_code == 200, response.text
    device = response.json()["devices"][0]
    assert set(device) == {"path", "id", "model", "serial"}
    return dict(**target, name="example", device_id=device["id"], confirmed=True)


def test_ssh_session_lookup_does_not_stop_collection(remote):
    studio, target, run = remote
    session = dict(
        session_id="ab" * 16,
        bdf="0000:01:00.0",
        include_vendor=True,
        stopped=False,
        max_payload_bytes=2097152,
        oversize_count=2,
    )
    run.return_value = reply(session)
    assert studio.client.get(f"{API}/collector", params=target).json() == session
    source = run.await_args.args[0].stdin_prefix
    assert b"/sys/module/ssd_capture/parameters" in source and b"debug/ssd_capture" not in source
    run.return_value = reply(dict(session, session_id=""))
    assert studio.client.get(f"{API}/collector", params=target).status_code == 503


def test_ssh_fixed_capture(remote):
    studio, target, run = remote
    body = select(studio, target)
    spec = run.await_args.args[0]
    assert {"-T", "BatchMode=yes", "StrictHostKeyChecking=yes"} <= set(spec.argv)
    assert spec.argv[-2] == "linux.invalid"
    assert re.fullmatch("exec python3 -I - [0-9a-f]{64}", spec.argv[-1])
    assert b"def capture(" in spec.stdin_prefix
    assert b"ssd_studio" not in spec.stdin_prefix
    run.return_value = reply(DATA)
    response = studio.client.post(f"{API}/capture", json=body)
    assert response.status_code == 200, response.text
    assert run.await_args.args[0].argv[-1] == f"{spec.argv[-1]} {body['device_id']}"
    rules = response.json()["rules"]
    assert [r["cdw"][0] for r in rules] == [1, 0x8002, 2, 0x8003, 3]
    assert [r["data"] for r in rules] == [BUFFERS[i] for i in [0, 1, 1, 2, 2]]
    assert all(r["source"] == "captured" for r in rules)


def test_ssh_capture_rejects_missing_or_changed_parameters(remote):
    studio, target, run = remote
    win = add_target(studio, "win.invalid", remote_shell="powershell")
    for params in [
        {"environment_id": target["environment_id"]},
        {"connection_version": target["connection_version"]},
        {**target, "environment_id": "powershell"},
        win,
    ]:
        assert studio.client.get(f"{API}/devices", params=params).status_code == 422
        body = dict(**params, device_id="0" * 64, name="example", confirmed=True)
        assert studio.client.post(f"{API}/capture", json=body).status_code == 422
    stale = {**target, "connection_version": "stale"}
    assert studio.client.get(f"{API}/devices", params=stale).status_code == 409
    run.assert_not_called()


def test_ssh_device_scope_and_identity(remote):
    studio, target, run = remote
    second = add_target(studio, "second.invalid")
    body = select(studio, target)
    assert select(studio, second)["device_id"] != body["device_id"]
    run.return_value = reply(DATA)
    assert studio.client.post(f"{API}/capture", json={**body, **second}).status_code == 409
    run.return_value = reply({**DATA, "device": {**DEVICE, "location": "240:3:18:0000"}})
    assert studio.client.post(f"{API}/capture", json=body).status_code == 409
    run.return_value = reply({**DATA, "buffers": ["00" * 4096, "00" * 512]})
    assert studio.client.post(f"{API}/capture", json=body).status_code == 409
    assert studio.client.get(API).json() == {"profiles": []}


def test_ssh_capture_revalidates_target_after_io(remote):
    studio, target, run = remote
    body = select(studio, target)

    def change_host(*args, **kwargs):
        studio.services.environments.update_ssh_host(
            target["environment_id"].removeprefix("ssh:"),
            SshHostSpec(name="new", host="different.invalid"),
        )
        return reply(DATA)

    run.side_effect = change_host
    response = studio.client.post(f"{API}/capture", json=body)
    assert response.status_code == 409 and response.json()["error"]["code"] == "environment_changed"
    assert studio.client.get(API).json() == {"profiles": []}


def test_ssh_capture_invalid_replies_never_create_profiles(remote):
    studio, target, run = remote
    body = select(studio, target)
    for response in [
        reply(DATA, truncated=True),
        reply(DATA, timed_out=True),
        reply(DATA, exit_code=255),
        reply(DATA, exit_code=21),
        reply({**DATA, "buffers": [IDENTIFY.hex(), "aa"]}),
        reply({**DATA, "rules": []}),
        reply({**DATA, "device": {**DEVICE, "path": "/dev/sda"}}),
    ]:
        run.return_value = response
        failed = studio.client.post(f"{API}/capture", json=body)
        assert failed.status_code == 503
        assert "sensitive" not in failed.text and IDENTIFY.hex() not in failed.text
    assert studio.client.get(API).json() == {"profiles": []}


def snapshot(*records: bytes, dropped=0, magic=b"SSDTRC03"):
    return struct.pack(
        "<8s6QI16s", magic, 123, 5, 18, 8, dropped, 0, len(records), b"X" * 16
    ) + b"".join(records)


def record(opcode, cdw10, data, *, metadata=False):
    sqe = struct.pack("<BxHI32xI20x", opcode, 3, 0xFFFFFFFF, cdw10)
    cqe = struct.pack("<I8xHH", 17, 3, 0)
    length = 1 << 31 if metadata else len(data)
    return struct.pack("<64s16sI", sqe, cqe, length) + data


@pytest.fixture
def collector(remote, monkeypatch):
    studio, target, run = remote
    body = dict(
        **target,
        bdf="0000:01:00.0",
        session_id="58" * 16,
        stopped=False,
        confirmed=True,
        include_vendor=False,
        base=[],
    )
    pipe = Mock(read=AsyncMock(), write=AsyncMock(), wait=AsyncMock(return_value=0))

    @asynccontextmanager
    async def channel(spec):
        pipe.spec = spec
        yield pipe

    launch = Mock(side_effect=channel)
    monkeypatch.setattr(studio.services.exec, "open_pipe", launch)
    yield studio.client, body, launch, pipe
    run.assert_not_called()


def test_ssh_collector_binary_and_latest_preview(collector):
    client, body, launch, pipe = collector
    data = snapshot(
        record(2, 127 << 16 | 2, b"a" * 512),
        record(2, 127 << 16 | 2, b"b" * 512),
    )
    pipe.read.side_effect = [data[:4], data[4:], b""]
    response = client.post(f"{API}/collector", json=body)
    assert response.status_code == 200, response.text
    preview = response.json()
    assert [preview[k] for k in ("reads", "writes", "other_io", "skipped")] == [123, 5, 18, 8]
    (rule,) = preview["rules"]
    assert rule["source"] == "defined" and rule["data"] == "62" * 512
    assert rule["result"] == 17
    assert pipe.spec.argv[-1] == f"exec python3 -I - 0000:01:00.0 N {'58' * 16} N {MAX_BYTES}"
    pipe.write.assert_awaited_once_with(_READ_SNAPSHOT)
    pipe.finish_input.assert_called_once()
    launch.assert_called_once()
    assert client.get(API).json() == {"profiles": []}


def test_ssh_rejects_another_session_even_at_same_bdf(collector):
    client, body, _, pipe = collector
    body["session_id"] = "ab" * 16
    pipe.read.side_effect = [snapshot(record(0x0A, 2, b"", metadata=True)), b""]
    assert client.post(f"{API}/collector", json=body).status_code == 409


def test_ssh_collector_metadata_only(collector):
    client, body, _, pipe = collector
    pipe.read.side_effect = [snapshot(record(0x0A, 2, b"", metadata=True)), b""]
    response = client.post(f"{API}/collector", json=body)
    assert response.status_code == 200, response.text
    preview = response.json()
    assert preview["rules"] == []
    (observation,) = preview["observations"]
    assert observation["opcode"] == 0x0A and observation["count"] == 1


def test_ssh_vendor_send_requires_opt_in_and_exact_input(collector):
    client, body, _, pipe = collector
    original = b"\x00input\xff"
    blob = snapshot(record(0xC1, 42, original), magic=b"SSDTRC04")
    pipe.read.side_effect = [blob, b""]
    refused = client.post(f"{API}/collector", json=body)
    assert refused.status_code == 422 and original.hex() not in refused.text
    body["include_vendor"] = True
    pipe.read.side_effect = [blob[:-2], blob[-2:], b""]
    response = client.post(f"{API}/collector", json=body)
    assert response.status_code == 200, response.text
    (rule,) = response.json()["rules"]
    assert rule["payload"] == original.hex() and rule["data"] == ""
    saved = client.post(API, json=dict(name="vendor", rules=[rule])).json()
    url = f"{API}/{saved['id']}/replay"
    command = {k: rule[k] for k in ("opcode", "nsid", "cdw", "offset", "length", "payload")}
    assert client.post(url, json=command).json()["result"] == 17
    command["payload"] = "00" * len(original)
    assert client.post(url, json=command).json()["action"] == "abort"


def test_ssh_collector_explicit_vendor_and_base_merge(collector):
    client, body, launch, pipe = collector
    body["include_vendor"] = True
    body["base"] = [
        dict(
            opcode=0xC2,
            nsid=0xFFFFFFFF,
            cdw=[selector, 0, 0, 0, 0, 0],
            offset=0,
            length=1,
            payload="",
            status=0,
            data="01",
        )
        for selector in (1, 2)
    ]
    pipe.read.side_effect = [snapshot(record(0xC2, 1, b"\x02")), b""]
    response = client.post(f"{API}/collector", json=body)
    assert response.status_code == 200, response.text
    assert [(r["cdw"][0], r["data"]) for r in response.json()["rules"]] == [(2, "01"), (1, "02")]
    assert pipe.spec.argv[-1] == f"exec python3 -I - 0000:01:00.0 Y {'58' * 16} N {MAX_BYTES}"
    body["base"].append(body["base"][0])
    assert client.post(f"{API}/collector", json=body).status_code == 422
    launch.assert_called_once()


def test_ssh_collector_confirmation_and_target_checked_before_open(collector):
    client, body, launch, _ = collector
    for updates in [
        dict(confirmed=1),
        dict(confirmed=False),
        dict(include_vendor=1),
        dict(bdf="0000:01:00.0;id"),
        dict(bdf="0000:01:20.0"),
        dict(path="/tmp/trace"),
        dict(base=[{}]),
    ]:
        assert client.post(f"{API}/collector", json={**body, **updates}).status_code == 422
    stale = {**body, "connection_version": "stale"}
    assert client.post(f"{API}/collector", json=stale).status_code == 409
    launch.assert_not_called()


def test_ssh_collector_rejects_incomplete_or_unapproved_snapshots(collector):
    client, body, launch, pipe = collector
    entry = record(2, 127 << 16 | 2, b"a" * 512)
    for data in [
        snapshot(entry, dropped=1),
        snapshot(entry)[:-1],
        snapshot(record(0xC2, 3, b"secret")),
    ]:
        pipe.read.side_effect = [data, b""]
        response = client.post(f"{API}/collector", json=body)
        assert response.status_code == 422
        assert "secret" not in response.text
    for code in [22, 24]:
        pipe.read.side_effect = [b""]
        pipe.wait.return_value = code
        response = client.post(f"{API}/collector", json=body)
        assert response.status_code == 409
        if code == 24:
            assert "--allow-incomplete" in response.text
    pipe.read.side_effect = [bytes(MAX_BYTES + 1)]
    assert client.post(f"{API}/collector", json=body).status_code == 503
    pipe.read.side_effect = TimeoutError
    assert client.post(f"{API}/collector", json=body).status_code == 503
    assert launch.call_count == 7
    assert client.get(API).json() == {"profiles": []}


def test_remote_snapshot_reader_checks_settings_before_first_read(tmp_path):
    # Run the exact helper against regular files, including the SSH stdin/EOF framing.
    script = (
        b"import os, sys\nsys.platform='linux'\nos.O_NONBLOCK=0\nos.O_NOFOLLOW=0\n"
        + _READ_SNAPSHOT.replace(b"/sys/kernel/debug/ssd_capture", b"snapshot").replace(
            b"/sys/module/ssd_capture/parameters", b"."
        )
    )
    (tmp_path / "snapshot").write_bytes(b"test")
    (tmp_path / "bdf").write_text("0000:01:00.0\n", encoding="ascii")
    (tmp_path / "vendor").write_text("Y\n", encoding="ascii")
    (tmp_path / "session_id").write_text("58" * 16, encoding="ascii")
    (tmp_path / "stopped").write_text("N", encoding="ascii")
    for bdf, vendor, oversize, expected in [
        ("0000:01:00.0", "N", 0, 22),
        ("0000:02:00.0", "Y", 0, 22),
        ("0000:01:00.0", "Y", 1, 24),
        ("0000:01:00.0", "Y", 0, 0),
    ]:
        (tmp_path / "oversize_count").write_text(str(oversize), encoding="ascii")
        result = subprocess.run(
            [sys.executable, "-I", "-", bdf, vendor, "58" * 16, "N", str(MAX_BYTES)],
            cwd=tmp_path,
            input=script,
            capture_output=True,
            timeout=10,
        )
        assert result.returncode == expected, result.stderr
        assert result.stdout == (b"test" if not expected else b"")
