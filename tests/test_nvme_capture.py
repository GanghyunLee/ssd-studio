"""로컬 NVMe 수집. 장치 열기와 ioctl 호출은 모두 모의 구현으로 대체한다."""

from __future__ import annotations

import ctypes
import os
import re
import stat
import struct
import sys
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from ssd_studio.errors import ConflictError, InvalidRequestError, UnavailableError, UnsupportedError
from ssd_studio.services import nvme_capture as nvme
from ssd_studio.services import nvme_linux


def _identify(serial=b"SN", *, firmware=True) -> bytes:
    result = bytearray(4096)
    result[4:24] = serial.ljust(20)
    result[24:64] = b"Example".ljust(40)
    result[256] = 4 if firmware else 0
    return bytes(result)


@pytest.fixture
def linux(monkeypatch, tmp_path):
    monkeypatch.setattr(nvme, "_PLATFORM", "linux")
    monkeypatch.setattr(nvme_linux, "_SYSFS", tmp_path)
    monkeypatch.setattr(nvme_linux, "_open", lambda _: nullcontext(99))
    monkeypatch.setattr(nvme_linux, "_ioctl", lambda *_: pytest.fail("unexpected ioctl"))
    if sys.platform == "linux":
        original = os.fstat
        fake = SimpleNamespace(st_mode=stat.S_IFCHR, st_rdev=os.makedev(240, 7))
        monkeypatch.setattr(os, "fstat", lambda fd: fake if fd == 99 else original(fd))
    for name, transport, state in [
        ("nvme7", "pcie", "live"),
        ("nvme8", "tcp", "live"),
        ("nvme9", "pcie", "deleting"),
        ("nvme7n1", "pcie", "live"),
    ]:
        root = tmp_path / name
        root.mkdir()
        for key, value in {
            "serial": "SN",
            "model": "Example",
            "dev": "240:7",
            "transport": transport,
            "state": state,
        }.items():
            (root / key).write_text(value + "\n", encoding="ascii")
    (device,) = nvme.list_devices().devices
    assert (device.path, device.serial, device.model) == ("/dev/nvme7", "SN", "Example")
    assert re.fullmatch("[a-f0-9]{64}", device.id)
    return device


def test_linux_capture_restricts_admin_packets_and_normalizes_log_fields(monkeypatch, linux):
    calls = []

    def ioctl(fd, packet):
        assert fd == 99 and len(packet) == 72
        opcode, nsid, address, length, cdw10, timeout = struct.unpack_from(
            "=II16xQ4xII20xI", packet
        )
        assert timeout == 5000
        calls.append((opcode, nsid, length, cdw10))
        data = _identify() if opcode == 6 else bytes([cdw10 & 255]) * 512
        assert len(data) == length
        ctypes.memmove(address, data, length)
        return 0

    monkeypatch.setattr(nvme_linux, "_ioctl", ioctl)
    rules = nvme.capture(linux.id)
    assert calls == [
        (6, 0, 4096, 1),
        (2, 0xFFFFFFFF, 512, 0x007F8002),
        (2, 0xFFFFFFFF, 512, 0x007F8003),
    ]
    assert [r.data for r in rules] == [
        _identify().hex(),
        "02" * 512,
        "02" * 512,
        "03" * 512,
        "03" * 512,
    ]
    for rule, cdw10, index in zip(rules, [1, 0x8002, 2, 0x8003, 3], [0, 1, 1, 2, 2], strict=True):
        assert rule.source == "captured"
        assert rule.status == rule.offset == 0 and rule.payload == ""
        assert (rule.opcode, rule.nsid, rule.length) == calls[index][:3]
        assert rule.cdw == [cdw10, 0, 0, 0, 0, 0]


def test_linux_device_replaced_before_open_or_on_identify(linux, monkeypatch, tmp_path):
    def replaced(_, cmd):
        assert cmd.opcode == 6
        return _identify(b"replacement")

    monkeypatch.setattr(nvme_linux, "_read", replaced)
    with pytest.raises(ConflictError):
        nvme.capture(linux.id)
    (tmp_path / "nvme7" / "serial").write_text("changed", encoding="ascii")
    monkeypatch.setattr(nvme_linux, "_open", lambda _: pytest.fail("stale selection"))
    with pytest.raises(ConflictError):
        nvme.capture(linux.id)


def test_linux_nonzero_completion_and_insufficient_access_do_not_save_data(linux, monkeypatch):
    monkeypatch.setattr(nvme_linux, "_ioctl", lambda *_: 1)
    with pytest.raises(UnavailableError):
        nvme.capture(linux.id)

    def denied(_):
        raise PermissionError("private detail")

    monkeypatch.setattr(nvme_linux, "_open", denied)
    with pytest.raises(UnavailableError, match="권한") as error:
        nvme.capture(linux.id)
    assert "private detail" not in str(error.value)


def _descriptor(serial=b"SN", bus=17):
    raw = bytearray(80)
    struct.pack_into("<II", raw, 0, 40, len(raw))
    struct.pack_into("<IIII", raw, 16, 40, 0, 60, bus)
    raw[40:47] = b"Example"
    raw[60 : 60 + len(serial)] = serial
    return bytes(raw)


@pytest.fixture
def windows(monkeypatch):
    path = r"\\.\PhysicalDrive10"
    monkeypatch.setattr(nvme, "_PLATFORM", "win32")
    monkeypatch.setattr(nvme, "_win_paths", lambda: [path])
    monkeypatch.setattr(nvme, "_win_open", lambda _: nullcontext(42))
    monkeypatch.setattr(nvme, "_win_query", lambda *_: _descriptor())
    (device,) = nvme.list_devices().devices
    assert (device.path, device.serial, device.model) == (path, "SN", "Example")
    return device


@pytest.mark.parametrize("firmware", [True, False])
def test_windows_capture_uses_only_adapter_queries_and_tolerates_missing_slot_log(
    windows, monkeypatch, firmware
):
    calls = []

    def query(handle, request, size):
        assert handle == 42
        if request == bytes(12):
            return _descriptor()
        args = struct.unpack("<12I", request)
        calls.append(args)
        selector = args[4]
        if selector == 3:
            raise OSError("unsupported")
        data = _identify(firmware=firmware) if selector == 1 else b"\xab" * 512
        assert size == 48 + len(data)
        return struct.pack("<II", 48, 48) + request[8:] + data

    monkeypatch.setattr(nvme, "_win_query", query)
    identify, retained, smart = nvme.capture(windows.id)
    assert identify.data == _identify(firmware=firmware).hex()
    assert retained.data == smart.data == "ab" * 512
    assert retained.cdw[0] == 0x8002 and smart.cdw[0] == 2
    expected = [
        (49, 0, 3, 1, 1, 0, 40, 4096, 0, 0, 0, 0),
        (49, 0, 3, 2, 2, 0, 40, 512, 0, 0, 0, 1),
        (49, 0, 3, 2, 3, 0, 40, 512, 0, 0, 0, 1),
    ]
    assert calls == expected[: 3 if firmware else 2]


def test_windows_rechecks_descriptor_on_opened_handle_before_identify(windows, monkeypatch):
    replies = iter([_descriptor(), _descriptor(b"replacement")])
    monkeypatch.setattr(nvme, "_win_query", lambda *_: next(replies))
    with pytest.raises(ConflictError):
        nvme.capture(windows.id)


@pytest.mark.parametrize("response", [b"", _descriptor(bus=11), _descriptor(b""), bytes(48)])
def test_windows_rejects_non_nvme_and_unidentified_drives(windows, monkeypatch, response):
    monkeypatch.setattr(nvme, "_win_query", lambda *_: response)
    assert nvme.list_devices().devices == []


@pytest.mark.parametrize("offset,length", [(0, 512), (40, 256), (41, 512)])
def test_windows_rejects_incomplete_or_invalid_smart_data(windows, monkeypatch, offset, length):
    def query(handle, request, size):
        if request == bytes(12):
            return _descriptor()
        if size > 4096:
            return struct.pack("<II", 48, 48) + request[8:] + _identify()
        return struct.pack("<4I8x2I16x", 48, 48, 3, 2, offset, length) + bytes(512)

    monkeypatch.setattr(nvme, "_win_query", query)
    with pytest.raises(UnavailableError):
        nvme.capture(windows.id)


def test_unsupported_platform_and_direct_paths_rejected(monkeypatch):
    monkeypatch.setattr(nvme, "_PLATFORM", "darwin")
    assert nvme.list_devices().message
    with pytest.raises(UnsupportedError):
        nvme.capture("a" * 64)
    with pytest.raises(InvalidRequestError):
        nvme.capture("/dev/nvme0")
