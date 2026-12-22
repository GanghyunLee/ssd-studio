"""외부 NVMe 큐 기록의 정규화, 출처, 크기와 오류 메시지 검증."""

import struct

import pytest
from pydantic import ValidationError

from ssd_studio.errors import InvalidRequestError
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
        _entry(130, 0, 65537, status=1, buffer=""),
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
    with pytest.raises(InvalidRequestError, match="1 MiB"):
        _convert(*entries, _entry())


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
