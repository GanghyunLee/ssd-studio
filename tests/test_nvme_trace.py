"""외부 NVMe 큐 기록의 정규화, 출처, 크기와 오류 메시지 검증."""

import struct

import pytest
from pydantic import ValidationError

from ssd_studio.errors import InvalidRequestError
from ssd_studio.services.freeze_dry import ProfileDraft, ProfileService
from ssd_studio.services.nvme_trace import TraceRequest


def _entry(
    opcode=2,
    *cdw,
    nsid=0xFFFFFFFF,
    cid=0xBEEF,
    sqid=0,
    status=0,
    phase=1,
    buffer="ABCDEF01",
):
    # 실제 주소나 SQ head, CID, phase는 규칙의 일부가 아니다.
    sqe = struct.pack(
        "<BBHIQQQQ6I", opcode, 0, cid, nsid, 0, 0, 0x1234, 0x5678, *cdw, *([0] * (6 - len(cdw)))
    )
    cqe = struct.pack("<IIHHHH", 0, 0, 32, sqid, cid, status << 1 | phase)
    return dict(sqe=sqe.hex().upper(), cqe=cqe.hex(), buffer=buffer)


def _convert(*entries):
    return TraceRequest.model_validate({"entries": list(entries)}).convert().rules


@pytest.mark.parametrize("field", ["dropped", "missed"])
def test_incomplete_trace_requires_explicit_acceptance(field):
    body = {"entries": [_entry(2, 2)], "latest": True, field: 1}
    with pytest.raises(ValidationError, match="누락"):
        TraceRequest.model_validate(body)
    with pytest.raises(ValidationError):
        TraceRequest.model_validate(dict(body, accept_incomplete=1))
    body["accept_incomplete"] = True
    assert TraceRequest.model_validate(body).convert().rules == _convert(_entry(2, 2))
    for invalid in (-1, 2**64, True):
        with pytest.raises(ValidationError):
            TraceRequest.model_validate({**body, field: invalid})


def test_latest_uses_completion_order_after_validation():
    base = _convert(_entry(2, 2), _entry(2, 3))
    entries = [_entry(2, 2, cid=i) for i in range(256)]
    entries.append(_entry(2, 2, cid=0, phase=0, buffer="11223344"))
    request = TraceRequest.model_validate(dict(entries=entries, latest=True, base=base))
    assert request.convert().rules == [base[1], *_convert(entries[-1])]
    entries[0]["buffer"] = ""
    with pytest.raises(InvalidRequestError, match="1번째"):
        TraceRequest.model_validate(dict(entries=entries, latest=True)).convert()


def test_latest_smart_order_across_rae_variants():
    entries = [
        _entry(2, 0x007F0002, buffer="11" * 512),
        _entry(2, 0x007F8002, buffer="22" * 512),
        _entry(2, 0x007F0002, buffer="33" * 512),
    ]
    preview = TraceRequest.model_validate(dict(entries=entries, latest=True)).convert()
    assert [r.data for r in preview.rules] == ["22" * 512, "33" * 512]


def test_smart_retry_preserves_prior_baseline_and_exact_failure(tmp_path):
    reads = [
        _entry(2, 0x007F8002, buffer="11" * 512),
        _entry(2, 0x007F0002, buffer="22" * 512),
    ]
    failure = _entry(2, 0x007F0002, status=2, buffer="")
    rules = (
        TraceRequest.model_validate(dict(entries=[*reads, failure], latest=True)).convert().rules
    )
    assert rules[-1].smart_base == "22" * 512
    assert rules[-1].status == 2 and not rules[-1].data
    profile = ProfileService(tmp_path).create(ProfileDraft(name="SMART", rules=rules))
    assert profile.binary().startswith(b"SSDFDR02")
    assert profile.binary().endswith(bytes.fromhex("22" * 512))
    assert profile.replay(rules[-1]).status == 2
    retry = TraceRequest.model_validate(dict(entries=[reads[0], failure], base=rules, latest=True))
    assert retry.convert().rules[-1].data == "11" * 512
    with pytest.raises(ValidationError):
        ProfileDraft.model_validate(
            dict(name="bad", rules=[dict(rules[0].model_dump(), smart_base="00" * 512)])
        )


def test_vendor_result_and_transfer_direction(tmp_path):
    send = _entry(0xC1, 1)
    response = _entry(0xC2, 2)
    response["cqe"] = "78563412" + response["cqe"][8:]
    failed = dict(_entry(0xC2, 3, status=2, buffer=""), length=512)
    entries = [send, dict(send, buffer="01020304"), response, failed, _entry(0xC0, buffer="")]
    rules = TraceRequest.model_validate(dict(entries=entries, latest=True)).convert().rules
    assert len(rules) == 5
    assert rules[0].payload == rules[2].data == "abcdef01"
    assert rules[3].status == 2 and rules[3].length == 512
    profile = ProfileService(tmp_path).create(ProfileDraft(name="v2", rules=rules))
    assert profile.replay(rules[2]).result == 0x12345678
    wire = profile.binary()
    assert wire[:12] == struct.pack("<8sI", b"SSDFDR02", 5)
    assert struct.unpack_from("<I", wire, 12 + 64 * 2 + 56)[0] == 0x12345678
    with pytest.raises(ValidationError):
        ProfileDraft(name="ambiguous", rules=[rules[2], *_convert(_entry(0xC2, 2, buffer="FF"))])
    with pytest.raises(InvalidRequestError):
        _convert(_entry(0xC2, 3, buffer="", status=1))
    with pytest.raises(InvalidRequestError):
        _convert(_entry(0xC0))


def test_identify_and_log():
    data = "AE" * 4096
    identify, log = _convert(
        _entry(6, 1, nsid=0, buffer=data),
        _entry(2, 0x00018002, 0xA0000000, 4, 1, 0x11223344, 0x1234, buffer="F0" * 8),
    )
    assert identify.key() == (6, 0, (1, 0, 0, 0, 0, 0), 0, 4096, "")
    assert identify.data == data.lower()
    assert log.key() == (
        2,
        0xFFFFFFFF,
        (0x8002, 0xA0000000, 0, 0, 0x11223344, 0x1234),
        2**32 + 4,
        8,
        "",
    )
    assert log.status == 0 and log.data == "f0" * 8
    assert identify.source == log.source == "defined"


@pytest.mark.parametrize("phase", [0, 1])
def test_security_payload_status_and_zero_transfer(phase):
    send, receive, failed, empty = _convert(
        _entry(129, 0xABCD0000, 4, nsid=8, status=0x4102, phase=phase),
        _entry(130, 0xABCD0000, 4, nsid=8, phase=phase),
        _entry(130, 0xABCD0000, 20, status=0x7FFF, phase=phase, buffer=""),
        _entry(129, 0, 0, buffer=""),
    )
    assert send.key() == (129, 8, (0xABCD0000, 0, 0, 0, 0, 0), 0, 4, "abcdef01")
    assert send.data == "" and send.status == 0x4102
    assert receive.payload == "" and receive.data == "abcdef01" and receive.status == 0
    assert failed.status == 0x7FFF and failed.length == 20 and not failed.data
    assert empty.length == 0 and empty.payload == ""


@pytest.mark.parametrize(
    "entry",
    [
        _entry(sqid=1),
        {**_entry(), "cqe": _entry(cid=0)["cqe"]},
        _entry(0xFF, buffer=""),
        _entry(2, 2, 1),  # NUMDU 1
        _entry(2, 2, 0, 3),
        _entry(2, 2, 0, 0, 2**21),
        _entry(6, 1),
        _entry(129, 0, 2),
        _entry(130, 0, 4, status=1),
        _entry(130, 0, 1048577, status=1, buffer=""),
        {**_entry(), "sqe": "0201" + _entry()["sqe"][4:]},
    ],
)
def test_invalid_entry_excludes_raw_data(entry):
    with pytest.raises(InvalidRequestError) as error:
        _convert(_entry(2, 8), entry)
    message = str(error.value).lower()
    assert "2번째" in message
    assert "abcdef01" not in message and entry["sqe"].lower() not in message


def test_duplicate_key_and_total_size():
    with pytest.raises(InvalidRequestError, match="중복"):
        _convert(_entry(2, 2, cid=1), _entry(2, 2, cid=2, phase=0, buffer="01020304"))
    entries = [_entry(130, i, 65536, buffer="0f" * 65536) for i in range(16)]
    assert len(_convert(*entries)) == 16
    assert len(_convert(*entries, _entry())) == 17


def test_full_mebibyte_log_uses_extended_format(tmp_path):
    # NUMD is 0x3ffff, split across CDW10 and CDW11.
    data = "12" * (1024**2)
    rules = _convert(_entry(2, 0xFFFF0007, 3, buffer=data))
    assert rules[0].length == 1024**2
    profile = ProfileService(tmp_path).create(ProfileDraft(name="large", rules=rules))
    assert profile.binary() == (
        struct.pack(
            "<8sI8IQ5I",
            b"SSDFDR02",
            1,
            2,
            0xFFFFFFFF,
            7,
            0,
            0,
            0,
            0,
            0,
            0,
            1024**2,
            0,
            0,
            1024**2,
            0,
        )
        + bytes.fromhex(data)
    )


def test_bulk_telemetry_preserves_user_transitions(tmp_path):
    entries = [_entry(0xC2, page) for page in range(16384)]
    converted = TraceRequest.model_validate(dict(entries=entries, latest=True)).convert()
    assert len(converted.rules) == 16384
    converted.rules[0].next_state = 1
    updated = TraceRequest.model_validate(
        dict(
            entries=[_entry(0xC2, i, buffer="ffffffff") for i in (0, 1)],
            latest=True,
            base=converted.rules,
        )
    ).convert()
    assert updated.preserved == 1
    assert updated.rules[0].data == "abcdef01"
    assert updated.rules[0].next_state == 1
    assert updated.rules[-1].data == "ffffffff"
    service = ProfileService(tmp_path)
    saved = service.create(ProfileDraft(name="bulk", rules=updated.rules))
    assert service.get(saved.id).binary()[:12] == struct.pack("<8sI", b"SSDFDR02", 16384)


@pytest.mark.parametrize(
    "entries",
    [
        [],
        [_entry()] * 129,
        [{**_entry(), "sqe": "00" * 63}],
        [{**_entry(), "cqe": "00" * 17}],
        [{**_entry(), "cqe": "XX" * 16}],
        [{**_entry(), "source": "captured"}],
        [_entry(buffer="FFF")],
    ],
)
def test_bad_shape(entries):
    with pytest.raises(ValidationError):
        _convert(*entries)
