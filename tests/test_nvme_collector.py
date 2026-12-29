"""The standalone Linux collector decoder is tested without touching a device."""

import json
import os
import runpy
import stat
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from ssd_studio.services.nvme_snapshot import IncompleteSnapshot, decode
from ssd_studio.services.nvme_trace import TraceRequest

SCRIPT = Path(__file__).resolve().parents[1] / "packaging" / "nvme-collector" / "convert.py"


def _record(
    opcode: int = 2,
    data: bytes = b"",
    *,
    cid: int = 1,
    status: int = 0,
    nsid: int = 0xFFFFFFFF,
    result: int = 123,
    length: int = 512,
    cdw10: int = (127 << 16) | 2,
    cdw11: int = 0,
    cdw12: int = 0,
    flags: int = 0,
) -> bytes:
    sqe = struct.pack("<BBHI32x3I12x", opcode, flags, cid, nsid, cdw10, cdw11, cdw12)
    cqe = struct.pack("<I8xHH", result, cid, status << 1)
    return struct.pack("<64s16sI", sqe, cqe, length) + data


def _snapshot(*records: bytes, dropped: int = 0, missed: int = 0) -> bytes:
    return struct.pack(
        "<8s6QI", b"SSDTRC01", 321, 5, 9, 4, dropped, missed, len(records)
    ) + b"".join(records)


def _session(*records: bytes) -> bytes:
    return b"SSDTRC02" + _snapshot(*records)[8:]


def _convert(path: Path, blob: bytes, *args: str) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        [sys.executable, "-I", str(SCRIPT), str(path), *args],
        input=blob,
        capture_output=True,
        timeout=15,
    )


def test_collector_trace_roundtrip(tmp_path: Path) -> None:
    path = tmp_path / "trace.json"
    blob = _snapshot(
        _record(data=b"A" * 512),
        _record(6, b"C" * 4096, length=4096, cdw10=1),
        _record(data=b"B" * 512, cid=3),
        _record(0xC2, length=256, status=2),
        _record(0xC1, b"hello", length=5, status=7),
    )
    proc = _convert(path, blob)
    assert proc.returncode == 0, proc.stderr
    assert not proc.stdout
    assert b"read=321 write=5 other_io=9 captured=4 skipped=4" in proc.stderr
    if os.name == "posix":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    document = json.loads(path.read_bytes())
    (send,) = document.pop("observations")
    assert send["opcode"] == 0xC1 and send["status"] == 7
    assert b"hello".hex() not in path.read_text()
    request = TraceRequest.model_validate(document)
    assert request.latest
    rules = {r.opcode: r for r in request.convert().rules}
    assert rules[2].data == "42" * 512
    assert rules[6].data == "43" * 4096
    assert rules[0xC2].result == 123 and rules[0xC2].length == 256 and rules[0xC2].status == 2
    assert 0xC1 not in rules


@pytest.mark.parametrize(
    "blob",
    [
        b"",
        _snapshot(),
        _snapshot(_record(data=b"X" * 511)),
        _snapshot(_record(data=b"X" * 513)),
        _snapshot(_record(0x81, b"X" * 512)),
        _snapshot(_record(0xC3, b"X" * 512)),
        _snapshot(_record(0xC2, status=3, length=1024**2 + 1)),
        _snapshot(_record(0xC2, flags=1, status=3)),
        _snapshot(_record(0xC2, flags=2, status=3)),
        _snapshot(_record(status=2, cdw10=1)),
    ],
)
def test_collector_rejects_invalid_snapshot(tmp_path: Path, blob: bytes) -> None:
    path = tmp_path / "trace.json"
    assert _convert(path, blob, "--allow-incomplete").returncode != 0
    assert not path.exists()


@pytest.mark.parametrize(("dropped", "missed"), [(2, 3), (2, 0), (0, 3)])
def test_collector_loss_requires_opt_in_and_never_overwrites(
    tmp_path: Path, dropped: int, missed: int
) -> None:
    path = tmp_path / "trace.json"
    blob = _snapshot(_record(data=b"A" * 512), dropped=dropped, missed=missed)
    with pytest.raises(IncompleteSnapshot) as error:
        decode(blob)
    assert (error.value.dropped, error.value.missed) == (dropped, missed)
    proc = _convert(path, blob)
    assert proc.returncode != 0
    assert f"dropped={dropped} missed={missed}".encode() in proc.stderr
    assert not path.exists()
    assert _convert(path, blob, "--allow-incomplete").returncode == 0
    old = path.read_bytes()
    document = json.loads(old)
    assert document["dropped"] == dropped and document["missed"] == missed
    assert "accept_incomplete" not in document
    assert _convert(path, _snapshot(_record(status=7))).returncode != 0
    assert path.read_bytes() == old
    assert list(tmp_path.iterdir()) == [path]


@pytest.mark.parametrize("failure", ["write", "sync", "close"])
def test_private_export_never_publishes_partial_data(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    publish = runpy.run_path(str(SCRIPT))["publish"]
    path = tmp_path / "trace.json"
    document = {"entries": ["private"]}

    def fail_write(data, output, **kwargs):
        output.write('{"entries":[')
        assert not path.exists()
        raise OSError("write")

    def fail_sync(fd):
        assert not path.exists()
        raise OSError("sync")

    original = tempfile.NamedTemporaryFile

    class FailingClose:
        def __init__(self, **kwargs):
            self.temporary = original(**kwargs)
            self.name = self.temporary.name

        def __enter__(self):
            return self.temporary.__enter__()

        def __exit__(self, *args):
            self.temporary.__exit__(*args)
            assert not path.exists()
            raise OSError("close")

    with monkeypatch.context() as patch:
        if failure == "write":
            patch.setattr(json, "dump", fail_write)
        elif failure == "sync":
            patch.setattr(os, "fsync", fail_sync)
        else:
            patch.setattr(tempfile, "NamedTemporaryFile", FailingClose)
        with pytest.raises(OSError, match=failure):
            publish(path, document)
    assert not list(tmp_path.iterdir())
    publish(path, document)
    assert list(tmp_path.iterdir()) == [path]
    assert json.loads(path.read_bytes()) == document


def test_concurrent_export_cannot_replace_destination(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    publish = runpy.run_path(str(SCRIPT))["publish"]
    path = tmp_path / "trace.json"
    link = os.link

    def race(src, dest):
        path.write_bytes(b"existing")
        link(src, dest)

    monkeypatch.setattr(os, "link", race)
    with pytest.raises(FileExistsError):
        publish(path, {"entries": []})
    assert path.read_bytes() == b"existing"
    assert list(tmp_path.iterdir()) == [path]


def test_metadata_latest_per_command_and_file_export(tmp_path: Path) -> None:
    metadata = 1 << 31
    blob = _session(
        _record(0x80, nsid=1, length=metadata, cdw10=4),
        _record(0x80, nsid=1, length=metadata, cdw10=0),
        _record(0x80, nsid=2, length=metadata, cdw10=4),
        _record(9, length=metadata, cdw10=5),
        _record(10, length=metadata, cdw10=5),
        _record(0x84, length=metadata, cdw10=1),
        _record(0x11, length=metadata, cdw10=7),
        _record(0x80, nsid=1, cid=8, length=metadata, cdw10=4, result=9, status=7),
    )
    snapshot = decode(blob, include_vendor=False)
    assert snapshot["captured"] == 0 and snapshot["entries"] == []
    assert len(snapshot["observations"]) == 7
    assert snapshot["observations"][0] == {
        "opcode": 0x80,
        "nsid": 1,
        "cdw": [4, 0, 0, 0, 0, 0],
        "result": 9,
        "status": 7,
        "count": 2,
    }
    path = tmp_path / "format.json"
    assert _convert(path, blob).returncode == 0
    assert json.loads(path.read_bytes()) == {
        "latest": True,
        "entries": [],
        "observations": snapshot["observations"],
    }


def test_mixed_snapshot_never_converts_format_to_replay_rule() -> None:
    snapshot = decode(
        _session(
            _record(0xC2, b"abcd", length=4),
            _record(0x80, length=1 << 31, cdw10=0),
            _record(data=b"A" * 512),
        )
    )
    assert snapshot["captured"] == 2
    assert [r["opcode"] for r in snapshot["observations"]] == [0x80]
    trace = TraceRequest.model_validate({"entries": snapshot["entries"], "latest": True})
    assert [r.opcode for r in trace.convert().rules] == [0xC2, 2]


@pytest.mark.parametrize(
    "record",
    [
        _record(0x81, length=1 << 31),
        _record(0x82, length=1 << 31),
        _record(0xC3, length=1 << 31),
        _record(0x80, b"private", length=1 << 31),
        _record(0x80, length=(1 << 31) | 1),
        _record(9, length=1 << 31, cdw10=0xC1),
        _record(2, b"abcd", length=4, cdw10=0xC0),
    ],
)
def test_reject_sensitive_or_invalid_metadata(record: bytes) -> None:
    with pytest.raises(ValueError):
        decode(_session(record), include_vendor=False)


def _current(*records: bytes, magic: bytes = b"SSDTRC04") -> bytes:
    return struct.pack(
        "<8s6QI16s", magic, 0, 0, 0, 0, 0, 0, len(records), bytes(range(16))
    ) + b"".join(records)


@pytest.mark.parametrize("lid", [7, 8])
def test_telemetry_capture_is_opt_in(lid: int) -> None:
    size = 1024**2
    blob = _current(
        _record(2, b"A" * size, length=size, cdw10=(65535 << 16) | lid, cdw11=3),
        _record(0xC1, length=1 << 31),
    )
    snapshot = decode(blob, include_vendor=True)
    assert snapshot["session_id"] == bytes(range(16)).hex()
    (entry,) = snapshot["entries"]
    assert entry["buffer"] == "41" * size
    (rule,) = TraceRequest.model_validate({"entries": [entry], "latest": True}).convert().rules
    assert rule.length == size and rule.cdw[0] == lid
    assert snapshot["observations"][0]["opcode"] == 0xC1
    with pytest.raises(ValueError):
        decode(_current(_record(cdw10=(127 << 16) | lid, data=b"B" * 512)), include_vendor=False)


def test_old_snapshot_rejects_unverified_send_payload_and_truncation() -> None:
    with pytest.raises(ValueError):
        decode(_current(_record(0xC1, b"input", length=5), magic=b"SSDTRC03"))
    old = decode(_current(_record(0xC1, length=1 << 31), magic=b"SSDTRC03"))
    assert not old["entries"] and old["observations"][0]["opcode"] == 0xC1
    with pytest.raises(ValueError):
        decode(_current(_record(status=3))[:68])
    assert decode(_session(_record(status=3)))["session_id"] == ""


def test_send_snapshot_roundtrip_and_input_specific_latest(tmp_path: Path) -> None:
    first = b"\x00\x10\xff\x00"
    second = b"\x00\x10\xff\x01"
    blob = _current(
        _record(0xC1, first, length=4, cid=1),
        _record(0xC1, second, length=4, cid=2, result=77),
        _record(0xC1, first, length=4, cid=3, result=9, status=0x4102),
        _record(0xFD, length=0, cid=4),
    )
    with pytest.raises(ValueError):
        decode(blob, include_vendor=False)
    path = tmp_path / "vendor.json"
    proc = _convert(path, blob)
    assert proc.returncode == 0, proc.stderr
    assert not proc.stdout and first.hex().encode() not in proc.stderr
    document = json.loads(path.read_bytes())
    assert len(document["entries"]) == 4
    rules = TraceRequest.model_validate(document).convert().rules
    assert [(r.payload, r.status, r.result, r.data) for r in rules] == [
        (second.hex(), 0, 77, ""),
        (first.hex(), 0x4102, 9, ""),
        ("", 0, 123, ""),
    ]


def test_send_snapshot_requires_complete_bounded_input_even_on_failure() -> None:
    size = 1024**2
    data = bytes(range(256)) * 4096
    blob = _current(_record(0xC1, data, length=size, status=2))
    (entry,) = decode(blob)["entries"]
    assert entry["buffer"] == data.hex()
    for invalid in (
        blob[:-1],
        _current(_record(0xC1, data + b"x", length=size + 1)),
        _current(_record(0xC1, length=1, status=7)),
        _current(_record(0xC3, b"x", length=1)),
        _current(_record(0x81, b"x", length=1)),
        _current(_record(0xC1, b"x", length=1, flags=1)),
    ):
        with pytest.raises(ValueError):
            decode(invalid)


def test_snapshot_record_and_payload_limits() -> None:
    records = [_record(0x80, length=1 << 31)] * 16384
    assert decode(_current(*records))["observations"][0]["count"] == 16384
    with pytest.raises(ValueError):
        decode(_current(*records, records[0]))
    size = 1024**2
    chunks = [
        _record(2, bytes(size), length=size, cdw10=0xFFFF0008, cdw11=3, cdw12=i * size)
        for i in range(32)
    ]
    assert decode(_current(*chunks))["captured"] == 32
    with pytest.raises(ValueError):
        decode(_current(*chunks, _record(0xC2, b"z", length=1)))
