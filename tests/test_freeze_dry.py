"""프로파일 수집 경계, 출처, 재생 및 QEMU 파일 계약."""

from __future__ import annotations

import struct
from unittest.mock import Mock

import pytest
from pydantic import ValidationError

from ssd_studio.services import nvme_capture
from ssd_studio.services.freeze_dry import ProfileDraft, ProfileService, Rule

API = "/api/studio/ssd-profiles"
LOG = dict(opcode=2, nsid=0xFFFFFFFF, cdw=[2, 0, 0, 0, 0, 0], offset=0, length=4, payload="")
RULE = dict(**LOG, status=0, data="ABCD00ff")
SEND = dict(opcode=129, nsid=0, cdw=[0x1000000, 0, 0, 0, 0, 0], offset=0, length=2, payload="1122")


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
        "status": 0,
        "source": "defined",
        "data": "abcd00ff",
    }
    assert replay(SEND)["status"] == 0x4002
    for command in (
        dict(LOG, nsid=1),
        dict(LOG, length=8),
        dict(LOG, offset=4),
        dict(LOG, cdw=[2, 0, 0, 0, 0, 1]),
        dict(SEND, payload="1123"),
        dict(LOG, opcode=0xFF),
    ):
        assert replay(command) == {"action": "abort", "status": 7, "source": None, "data": ""}
    for opcode in (0, 1, 4, 5, 6, 8, 9, 10, 12):
        assert replay(dict(LOG, opcode=opcode, length=4096))["action"] == "emulate"
    edit = dict(body, name="수정", revision=saved["revision"])
    changed = client.put(url, json=edit).json()
    assert changed["revision"] != saved["revision"]
    assert client.put(url, json=edit).status_code == 409
    assert client.delete(url, params={"revision": saved["revision"]}).status_code == 409
    assert client.delete(url, params={"revision": changed["revision"]}).status_code == 204
    assert client.get(url).status_code == 404
    assert client.get(API).json() == {"profiles": []}


def test_trace_conversion_is_a_preview(make_studio) -> None:
    client = make_studio().client
    sqe = struct.pack("<BBHI32x6I", 129, 0, 11, 0, 0x1000000, 2, 0, 0, 0, 0)
    cqe = struct.pack("<12xHH", 11, 15)
    entry = {"sqe": sqe.hex(), "cqe": cqe.hex(), "buffer": "1122"}
    preview = client.post(API + "/trace", json={"entries": [entry]})
    assert preview.json() == {"rules": [dict(SEND, status=7, data="", source="defined")]}
    assert client.get(API).json() == {"profiles": []}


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
        {"length": 65540},
        {"status": 0x8000, "data": ""},
    ],
)
def test_reject_invalid_rules(bad) -> None:
    with pytest.raises(ValidationError):
        Rule.model_validate({**RULE, **bad})


def test_duplicate_and_total_limit() -> None:
    with pytest.raises(ValidationError):
        ProfileDraft(
            name="dup",
            rules=[Rule.model_validate(RULE), Rule.model_validate(dict(RULE, data="00000000"))],
        )
    receive = Rule.model_validate(dict(RULE, opcode=130, length=65536, data="00" * 65536))
    rules = [receive.model_copy(update={"nsid": n}) for n in range(17)]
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
