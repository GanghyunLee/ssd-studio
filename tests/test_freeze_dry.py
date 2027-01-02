"""프로파일 수집 경계, 출처, 재생 및 QEMU 파일 계약."""

from __future__ import annotations

import struct
from unittest.mock import AsyncMock, Mock

import pytest
from pydantic import ValidationError

from ssd_studio.services import freeze_dry, nvme_capture
from ssd_studio.services.freeze_dry import ProfileDraft, ProfileService, ProfileUpdate, Rule
from ssd_studio.services.nvme_ssh import SshCapture

API = "/api/studio/ssd-profiles"
LOG = dict(opcode=2, nsid=0xFFFFFFFF, cdw=[2, 0, 0, 0, 0, 0], offset=0, length=4, payload="")
RULE = dict(**LOG, status=0, data="ABCD00ff")
SEND = dict(opcode=129, nsid=0, cdw=[0x1000000, 0, 0, 0, 0, 0], offset=0, length=2, payload="1122")


@pytest.mark.parametrize("remote", [False, True])
def test_capture_into_profile_preserves_unrelated_rules(make_studio, monkeypatch, remote):
    studio = make_studio()
    service = studio.services.profiles
    smart = Rule.model_validate(RULE)
    previous = smart.model_copy(update={"offset": 4})
    send = Rule.model_validate(dict(SEND, status=2, data=""))
    original = service.create(
        ProfileDraft(name="SSD", serial="LAB", rules=[smart, previous]), captured=True
    )
    original = service.update(
        original.id,
        ProfileUpdate(
            revision=original.revision, name="SSD", serial="LAB", rules=[*original.rules, send]
        ),
    )
    fresh = smart.model_copy(update={"data": "01020304"})
    extra = fresh.model_copy(update={"offset": 8})
    body = {"device_id": "a" * 64, "confirmed": True, "revision": original.revision}
    local = Mock(return_value=[fresh, extra])
    ssh = AsyncMock(return_value=[fresh, extra])
    monkeypatch.setattr(nvme_capture, "capture", local)
    monkeypatch.setattr(SshCapture, "capture", ssh)
    if remote:
        body.update(environment_id="ssh:test", connection_version="version")

    url = f"{API}/{original.id}/capture"
    assert studio.client.post(url, json=dict(body, confirmed=False)).status_code == 422
    stale = studio.client.post(url, json=dict(body, revision="0" * 64))
    assert stale.status_code == 409
    assert stale.json()["error"]["code"] == "profile_revision_conflict"
    local.assert_not_called()
    ssh.assert_not_called()

    response = studio.client.post(url, json=body)
    assert response.status_code == 200, response.text
    saved = service.get(original.id)
    assert saved.model_dump() == response.json()
    assert (saved.name, saved.serial) == (original.name, original.serial)
    assert saved.revision != original.revision
    assert saved.rules == [
        fresh.model_copy(update={"source": "captured"}),
        original.rules[1],
        send,
        extra.model_copy(update={"source": "captured"}),
    ]
    if remote:
        ssh.assert_awaited_once_with(body["device_id"])
        local.assert_not_called()
    else:
        local.assert_called_once_with(body["device_id"])
        ssh.assert_not_called()


def test_capture_into_profile_rechecks_revision_and_limits(make_studio, monkeypatch):
    studio = make_studio()
    service = studio.services.profiles
    rule = Rule.model_validate(RULE)
    original = service.create(ProfileDraft(name="SSD", rules=[rule]))
    url = f"{API}/{original.id}/capture"
    body = {"device_id": "a" * 64, "confirmed": True, "revision": original.revision}
    extra = rule.model_copy(update={"offset": 4})

    def capture_during_update(_device_id):
        service.update(
            original.id, ProfileUpdate(name="Renamed", revision=original.revision, rules=[rule])
        )
        return [extra]

    monkeypatch.setattr(nvme_capture, "capture", capture_during_update)
    assert studio.client.post(url, json=body).status_code == 409
    renamed = service.get(original.id)
    assert renamed.name == "Renamed"
    assert renamed.rules == original.rules

    monkeypatch.setattr(freeze_dry, "MAX_PROFILE_BYTES", 4)
    monkeypatch.setattr(nvme_capture, "capture", Mock(return_value=[extra]))
    assert studio.client.post(url, json=dict(body, revision=renamed.revision)).status_code == 422
    assert service.get(original.id) == renamed


def test_lifecycle_and_replay(make_studio) -> None:
    studio = make_studio()
    client = studio.client
    send = dict(**SEND, status=0x4002, data="")
    body = {"name": "  첫 시험  ", "rules": [dict(RULE, source="captured"), send]}
    response = client.post(API, json=body)
    assert response.status_code == 200, response.text
    saved = response.json()
    assert saved["name"] == "첫 시험"
    assert saved["rules"][0]["source"] == "defined"
    assert saved["rules"][0]["data"] == "abcd00ff"
    url = f"{API}/{saved['id']}"
    assert client.get(url).json() == saved
    assert ProfileService(studio.services.data_dir).get(saved["id"]).model_dump() == saved
    summary = client.get(API).json()["profiles"][0]
    assert summary["rule_count"] == 2 and summary["captured_count"] == 0
    assert "rules" not in summary

    def replay(cmd):
        response = client.post(url + "/replay", json=cmd)
        assert response.status_code == 200, response.text
        return response.json()

    assert replay(LOG) == {
        "action": "respond",
        "result": 0,
        "next_state": 0,
        "status": 0,
        "source": "defined",
        "data": "abcd00ff",
    }
    assert replay(SEND)["status"] == 0x4002
    for command in (
        dict(LOG, offset=512),
        dict(LOG, cdw=[2, 0, 0, 0, 0, 1]),
        dict(SEND, payload="1123"),
        dict(LOG, opcode=0xFF),
    ):
        assert replay(command) == {
            "action": "abort",
            "next_state": 0,
            "result": 0,
            "status": 7,
            "source": None,
            "data": "",
        }
    for command in (
        dict(LOG, nsid=1),
        dict(LOG, length=8),
        dict(LOG, offset=4),
        dict(LOG, cdw=[4, 0, 0, 0, 0, 0]),
        dict(LOG, cdw=[5, 0, 0, 0, 0, 0]),
    ):
        assert replay(command)["action"] == "emulate"
    for opcode in (0, 1, 4, 5, 6, 8, 9, 10, 12, 0x0D, 0x15):
        assert replay(dict(LOG, opcode=opcode, length=4096))["action"] == "emulate"
    edit = dict(body, name="수정", revision=saved["revision"])
    changed = client.put(url, json=edit).json()
    assert changed["revision"] != saved["revision"]
    for revision, status in [(saved["revision"], 409), (changed["revision"], 200), ("bad", 422)]:
        response = client.post(url + "/replay", params={"revision": revision}, json=LOG)
        assert response.status_code == status
    assert client.put(url, json=edit).status_code == 409
    assert client.delete(url, params={"revision": saved["revision"]}).status_code == 409
    assert client.delete(url, params={"revision": changed["revision"]}).status_code == 204
    assert client.get(url).status_code == 404
    assert client.get(API).json() == {
        "profiles": [],
        "storage_path": str(studio.services.data_dir / "ssd-profiles.sqlite3"),
    }


def test_command_effects_preview(tmp_path):
    effects = dict(RULE, cdw=[5, 0, 0, 0, 0, 0])
    rules = [Rule.model_validate(dict(effects, offset=4 * op)) for op in (0x0D, 0x15, 0x80, 0xC0)]
    profile = ProfileService(tmp_path).create(ProfileDraft(name="effects", rules=rules))
    for rule in rules[:3]:
        assert profile.replay(rule).action == "emulate"
    assert profile.replay(rules[3]).action == "respond"


def test_serial_override_preserves_original_and_applies_only_to_controller(make_studio):
    studio = make_studio()
    client = studio.client
    service = ProfileService(studio.services.data_dir)
    cmd = dict(LOG, opcode=6, nsid=0, cdw=[1, 0, 0, 0, 0, 0], length=4096)
    data = bytes(range(256)) * 16
    rule = Rule.model_validate(dict(cmd, status=0, data=data.hex()))
    error = rule.model_copy(update={"nsid": 1, "data": "", "status": 2})
    original = service.create(ProfileDraft(name="test", rules=[rule, error]), captured=True)
    url = f"{API}/{original.id}"
    body = original.model_dump(exclude={"id"})
    for invalid in ("", "   ", "a" * 21, "한글", "a\nb", "a\x7f", 42):
        assert client.put(url, json=dict(body, serial=invalid)).status_code == 422
    for serial in ("A" * 20, "LAB-7", None):
        saved = client.put(url, json=dict(body, serial=serial)).json()
        assert saved["revision"] != body["revision"]
        assert saved["serial"] == serial
        assert saved["rules"] == body["rules"]
        assert client.get(url).json() == saved
        profile = service.get(original.id)
        if serial:
            sn = serial.encode("ascii").ljust(20)
            assert profile.binary()[:32] == struct.pack("<8sI20s", b"SSDFDR03", 2, sn)
            expected = data[:4] + sn + data[24:]
        else:
            assert profile.binary() == original.binary()
            expected = data
        assert client.post(url + "/replay", json=cmd).json()["data"] == expected.hex()
        assert client.post(url + "/replay", json=dict(cmd, nsid=1)).json()["status"] == 2
        body["revision"] = saved["revision"]


def test_trace_conversion_is_a_preview(make_studio) -> None:
    client = make_studio().client
    sqe = struct.pack("<BBHI32x6I", 129, 0, 11, 0, 0x1000000, 2, 0, 0, 0, 0)
    cqe = struct.pack("<12xHH", 11, 15)
    entry = {"sqe": sqe.hex(), "cqe": cqe.hex(), "buffer": "1122"}
    preview = client.post(API + "/trace", json={"entries": [entry]})
    assert preview.json() == {
        "preserved": 0,
        "rules": [
            dict(
                SEND,
                smart_base="",
                result=0,
                state=None,
                next_state=None,
                status=7,
                data="",
                source="defined",
            )
        ],
    }
    assert client.get(API).json()["profiles"] == []


def test_capture_and_provenance(make_studio, monkeypatch: pytest.MonkeyPatch) -> None:
    client = make_studio().client
    capture = Mock(
        return_value=[Rule.model_validate(RULE), Rule.model_validate(dict(RULE, offset=4))]
    )
    monkeypatch.setattr(nvme_capture, "capture", capture)
    monkeypatch.setattr(
        nvme_capture,
        "list_devices",
        lambda: nvme_capture.CaptureDevices(devices=[], message="empty"),
    )
    assert client.get(API + "/devices").json() == {"devices": [], "message": "empty"}
    body = {"name": "capture", "device_id": "a" * 64, "confirmed": True}
    for invalid in (
        dict(body, confirmed=1),
        dict(body, confirmed=False),
        dict(body, device_id="/dev/nvme0"),
        dict(body, opcode=129),
        dict(body, name=" "),
    ):
        assert client.post(API + "/capture", json=invalid).status_code == 422
    capture.assert_not_called()
    profile = client.post(API + "/capture", json=body).json()
    capture.assert_called_once_with(body["device_id"])
    assert [rule["source"] for rule in profile["rules"]] == ["captured"] * 2
    url = f"{API}/{profile.pop('id')}"
    profile["rules"][0]["data"] = "1234ABCD"
    profile["rules"].reverse()
    new = client.put(url, json=profile).json()
    assert [rule["source"] for rule in new["rules"]] == ["captured", "defined"]
    assert client.get(API).json()["profiles"][0]["captured_count"] == 1


@pytest.mark.parametrize(
    "bad",
    [
        {"data": "aabb"},
        {"data": "ff00zz00"},
        {"payload": "00"},
        {"status": 1},
        {"opcode": 1},
        {"nsid": -1},
        {"nsid": True},
        {"length": "4"},
        {"cdw": [0]},
        {"cdw": [1 << 16, 0, 0, 0, 0, 0]},
        {"cdw": [2, 0, 0, 1, 0, 0]},
        {"offset": 2},
        {"offset": 2**53},
        {"source": "fake"},
        {"path": "x"},
        {"length": 1048580},
        {"status": 0x8000, "data": ""},
    ],
)
def test_reject_invalid_rules(bad) -> None:
    with pytest.raises(ValidationError):
        Rule.model_validate({**RULE, **bad})


def test_vendor_state_and_namespace_replay(make_studio):
    client = make_studio().client
    change = dict(LOG, opcode=0xC0, length=0)
    read = dict(LOG, opcode=0xC2)
    ns = dict(LOG, opcode=6, nsid=1, cdw=[0] * 6, length=4096)
    rules = [
        dict(change, data="", status=0, state=0, next_state=1),
        dict(read, status=0, state=0, data="abcd0000"),
        dict(read, status=0, state=1, data="abcd0001"),
        dict(ns, status=0, data="00" * 4096),
    ]
    saved = client.post(API, json=dict(name="transition", rules=rules)).json()
    url = f"{API}/{saved['id']}/replay"
    assert client.post(url, json=read).json()["data"] == "abcd0000"
    assert client.post(url, json=change).json()["next_state"] == 1
    assert client.post(url, json=dict(read, state=1)).json()["data"] == "abcd0001"
    assert client.post(url, json=dict(change, state=1)).json()["action"] == "abort"
    assert client.post(url, json=ns).json()["action"] == "emulate"
    assert client.post(url, json=dict(change, opcode=0x80)).json()["action"] == "emulate"
    with pytest.raises(ValidationError):
        ProfileDraft.model_validate(
            dict(name="conflict", rules=[*rules, dict(rules[1], state=None)])
        )
    with pytest.raises(ValidationError):
        Rule.model_validate(dict(rules[0], status=2))


def test_duplicate_and_total_limit() -> None:
    with pytest.raises(ValidationError):
        ProfileDraft(
            name="dup",
            rules=[Rule.model_validate(RULE), Rule.model_validate(dict(RULE, data="00000000"))],
        )
    receive = Rule.model_validate(dict(RULE, opcode=130, length=1024**2, data="00" * (1024**2)))
    rules = [receive.model_copy(update={"nsid": n}) for n in range(65)]
    assert len(ProfileDraft(name="full", rules=rules[:-1]).rules) == 64
    with pytest.raises(ValidationError):
        ProfileDraft(name="large", rules=rules)


def test_binary_contract(tmp_path) -> None:
    rules = [
        Rule.model_validate(dict(RULE, offset=2**32)),
        Rule.model_validate(dict(SEND, status=7, data="")),
    ]
    profile = ProfileService(tmp_path).create(ProfileDraft(name="binary", rules=rules))
    assert profile.binary() == (
        b"SSDFDR01\x02\0\0\0"
        + struct.pack("<8IQ4I", 2, 0xFFFFFFFF, 2, 0, 0, 0, 0, 0, 2**32, 4, 0, 0, 4)
        + bytes.fromhex("abcd00ff")
        + struct.pack("<8IQ4I", 129, 0, 0x1000000, 0, 0, 0, 0, 0, 0, 2, 7, 2, 0)
        + bytes.fromhex("1122")
    )
