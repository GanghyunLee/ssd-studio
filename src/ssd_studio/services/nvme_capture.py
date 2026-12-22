"""SSD 동결건조용 로컬 컨트롤러 목록과 고정된 읽기 명령(아키텍처 5.5.6)."""

from __future__ import annotations

import ctypes
import hashlib
import os
import re
import stat
import struct
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path

from pydantic import BaseModel

from ssd_studio.errors import ConflictError, InvalidRequestError, UnavailableError, UnsupportedError
from ssd_studio.services.freeze_dry import Rule

_PLATFORM = sys.platform
_SYSFS = Path("/sys/class/nvme")
_CHANGED = "NVMe 장치가 변경되었거나 사라졌습니다. 목록을 다시 조회하세요."


class CaptureDevice(BaseModel):
    id: str
    path: str
    model: str
    serial: str


class CaptureDevices(BaseModel):
    devices: list[CaptureDevice]
    message: str | None = None


@dataclass(frozen=True)
class _Command:
    opcode: int
    nsid: int
    selector: int  # Identify CNS 또는 Log Page ID
    length: int


_IDENTIFY = _Command(6, 0, 1, 4096)
_SMART = _Command(2, 0xFFFFFFFF, 2, 512)
_FIRMWARE = _Command(2, 0xFFFFFFFF, 3, 512)
_RAE = 1 << 15


def _device(path: str, model: str, serial: str, location: str = "") -> CaptureDevice:
    if not model or not serial or not model.isprintable() or not serial.isprintable():
        raise ValueError("missing controller identity")
    identity = "\0".join((path, model, serial, location)).encode()
    return CaptureDevice(
        id=hashlib.sha256(identity).hexdigest(), path=path, model=model, serial=serial
    )


def _linux_info(path: str, fd: int | None = None) -> CaptureDevice | None:
    root = _SYSFS / Path(path).name

    def field(name: str) -> str:
        return (root / name).read_text(encoding="ascii").strip()

    if field("transport") != "pcie" or field("state") != "live":
        return None
    dev = field("dev")
    if fd is not None and sys.platform == "linux":
        info = os.fstat(fd)
        if (
            not stat.S_ISCHR(info.st_mode)
            or f"{os.major(info.st_rdev)}:{os.minor(info.st_rdev)}" != dev
        ):
            raise ConflictError(_CHANGED)
    return _device(path, field("model"), field("serial"), f"{dev}:{root.stat().st_ino}")


def _linux_ioctl(fd: int, command: bytearray) -> int:
    if sys.platform != "linux":
        raise OSError
    import fcntl

    # linux/nvme_ioctl.h: _IOWR('N', 0x41, struct nvme_passthru_cmd)
    return fcntl.ioctl(fd, 0xC0484E41, command, True)


@contextmanager
def _linux_open(path: str) -> Iterator[int]:
    if sys.platform != "linux":
        raise OSError
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        yield fd
    finally:
        os.close(fd)


def _linux_read(fd: int, cmd: _Command) -> bytes:
    data = ctypes.create_string_buffer(cmd.length)
    packet = bytearray(72)
    struct.pack_into("=B3xI", packet, 0, cmd.opcode, cmd.nsid)
    struct.pack_into("=Q", packet, 24, ctypes.addressof(data))
    cdw10 = cmd.selector
    if cmd.opcode == 2:
        # NUMDL과 RAE(비동기 알림 유지)
        cdw10 |= ((cmd.length // 4 - 1) << 16) | _RAE
    struct.pack_into("=II", packet, 36, cmd.length, cdw10)
    struct.pack_into("=I", packet, 64, 5000)  # timeout_ms
    if _linux_ioctl(fd, packet) != 0:
        raise OSError("NVMe completion failure")
    return data.raw


if sys.platform == "win32":
    from ctypes import wintypes as W

    _kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    _kernel.QueryDosDeviceW.argtypes = [W.LPCWSTR, W.LPWSTR, W.DWORD]
    _kernel.QueryDosDeviceW.restype = W.DWORD
    _kernel.CreateFileW.argtypes = [
        W.LPCWSTR,
        W.DWORD,
        W.DWORD,
        W.LPVOID,
        W.DWORD,
        W.DWORD,
        W.HANDLE,
    ]
    _kernel.CreateFileW.restype = W.HANDLE
    _kernel.CloseHandle.argtypes = [W.HANDLE]
    _kernel.CloseHandle.restype = W.BOOL
    _kernel.DeviceIoControl.argtypes = [
        W.HANDLE,
        W.DWORD,
        W.LPVOID,
        W.DWORD,
        W.LPVOID,
        W.DWORD,
        ctypes.POINTER(W.DWORD),
        W.LPVOID,
    ]
    _kernel.DeviceIoControl.restype = W.BOOL


def _win_paths() -> list[str]:
    if sys.platform != "win32":
        raise OSError
    names = ctypes.create_unicode_buffer(65536)
    count = _kernel.QueryDosDeviceW(None, names, len(names))
    if not count:
        raise ctypes.WinError(ctypes.get_last_error())
    return [
        rf"\\.\{name}"
        for name in ctypes.wstring_at(names, count).split("\0")
        if re.fullmatch(r"PhysicalDrive[0-9]+", name, re.IGNORECASE)
    ]


@contextmanager
def _win_open(path: str) -> Iterator[int]:
    if sys.platform != "win32":
        raise OSError
    # 원하는 접근 권한 0(속성 조회만), FILE_SHARE_READ | FILE_SHARE_WRITE, OPEN_EXISTING
    handle = _kernel.CreateFileW(path, 0, 3, None, 3, 0, None)
    if handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        yield handle
    finally:
        _kernel.CloseHandle(handle)


def _win_query(handle: int, query: bytes, size: int) -> bytes:
    if sys.platform != "win32":
        raise OSError
    # IOCTL_STORAGE_QUERY_PROPERTY. 입력과 출력은 같은 버퍼를 사용한다.
    buf = ctypes.create_string_buffer(query, size)
    count = W.DWORD()
    if not _kernel.DeviceIoControl(
        handle, 0x002D1400, buf, size, buf, size, ctypes.byref(count), None
    ):
        raise ctypes.WinError(ctypes.get_last_error())
    return buf.raw[: count.value]


def _win_info(path: str, handle: int) -> CaptureDevice | None:
    raw = _win_query(handle, bytes(12), 4096)  # StorageDeviceProperty
    if len(raw) < 36:
        raise ValueError
    size, product, serial, bus = struct.unpack_from("<4xI8xI4xII", raw)
    if bus != 17:  # BusTypeNvme
        return None

    def field(offset: int) -> str:
        if not 36 <= offset < size <= len(raw):
            raise ValueError
        return raw[offset : raw.index(b"\0", offset, size)].decode("ascii").strip()

    return _device(path, field(product), field(serial))


def _win_read(handle: int, cmd: _Command) -> bytes:
    # winioctl.h: STORAGE_PROPERTY_QUERY + STORAGE_PROTOCOL_SPECIFIC_DATA.
    # Adapter(49) 조회는 네임스페이스별 요청과 구분한다. 로그는 RAE=1.
    kind = 1 if cmd.opcode == 6 else 2
    query = struct.pack(
        "<12I", 49, 0, 3, kind, cmd.selector, 0, 40, cmd.length, 0, 0, 0, int(kind == 2)
    )
    raw = _win_query(handle, query, 48 + cmd.length)
    if len(raw) < 48:
        raise ValueError
    version, size, protocol, returned_kind, offset, length = struct.unpack_from("<4I8x2I", raw)
    if (
        (version, size, protocol, returned_kind) != (48, 48, 3, kind)
        or offset < 40
        or length != cmd.length
        or 8 + offset + length > len(raw)
    ):
        raise ValueError
    return raw[8 + offset : 8 + offset + length]


def list_devices() -> CaptureDevices:
    try:
        if _PLATFORM == "linux":
            paths = [
                f"/dev/{entry.name}"
                for entry in _SYSFS.glob("nvme*")
                if re.fullmatch(r"nvme[0-9]+", entry.name)
            ]
        elif _PLATFORM == "win32":
            paths = _win_paths()
        else:
            return CaptureDevices(devices=[], message="Windows와 Linux에서만 수집할 수 있습니다.")
    except OSError:
        return CaptureDevices(devices=[], message="로컬 장치 목록을 조회할 수 없습니다.")
    devices: list[CaptureDevice] = []
    message = None
    for path in sorted(paths):
        try:
            if _PLATFORM == "linux":
                device = _linux_info(path)
            else:
                with _win_open(path) as handle:
                    device = _win_info(path, handle)
            if device:
                devices.append(device)
        except (OSError, ValueError):
            message = "식별 정보나 조회 권한을 확인할 수 없는 장치는 제외했습니다."
    return CaptureDevices(devices=devices, message=message)


def _rules(device: CaptureDevice, read: Callable[[_Command], bytes]) -> list[Rule]:
    def collect(cmd: _Command) -> Rule:
        data = read(cmd)
        if len(data) != cmd.length:
            raise ValueError
        return Rule(
            opcode=cmd.opcode,
            nsid=cmd.nsid,
            cdw=[cmd.selector, 0, 0, 0, 0, 0],
            offset=0,
            length=cmd.length,
            payload="",
            status=0,
            data=data.hex(),
            source="captured",
        )

    def log_rules(cmd: _Command) -> tuple[Rule, Rule]:
        # RAE=0으로 추가 조회하면 호스트의 알림을 지울 수 있어 같은 응답을 쓴다.
        default = collect(cmd)
        retained = default.model_copy(update={"cdw": [cmd.selector | _RAE, 0, 0, 0, 0, 0]})
        return retained, default

    identify = collect(_IDENTIFY)
    raw = bytes.fromhex(identify.data)
    serial = raw[4:24].decode("ascii").strip(" \0")
    model = raw[24:64].decode("ascii").strip(" \0")
    if not model or not serial:
        raise ValueError
    # Linux sysfs에는 Identify의 원래 문자열이 있다. Windows 스토리지 드라이버는
    # 일련번호를 바꾸기도 하므로 같은 열린 핸들에서 대조한 장치 설명자를 사용한다.
    if _PLATFORM == "linux" and (serial, model) != (device.serial, device.model):
        raise ConflictError(_CHANGED)
    rules = [identify, *log_rules(_SMART)]
    # OACS bit 2: Firmware Commit/Download 지원 장치에서만 슬롯 로그를 시도한다.
    if raw[256] & 4:
        with suppress(OSError, ValueError):
            rules.extend(log_rules(_FIRMWARE))
    return rules


def capture(device_id: str) -> list[Rule]:
    if not re.fullmatch("[0-9a-f]{64}", device_id):
        raise InvalidRequestError("NVMe 장치 ID를 확인하세요.")
    if _PLATFORM not in ("linux", "win32"):
        raise UnsupportedError("Windows와 Linux에서만 수집할 수 있습니다.")
    device = next((d for d in list_devices().devices if d.id == device_id), None)
    if device is None:
        raise ConflictError(_CHANGED)
    try:
        if _PLATFORM == "win32":
            with _win_open(device.path) as handle:
                if _win_info(device.path, handle) != device:
                    raise ConflictError(_CHANGED)
                return _rules(device, lambda cmd: _win_read(handle, cmd))
        with _linux_open(device.path) as fd:
            if _linux_info(device.path, fd) != device:
                raise ConflictError(_CHANGED)
            return _rules(device, lambda cmd: _linux_read(fd, cmd))
    except (OSError, ValueError) as exc:
        raise UnavailableError(
            "NVMe 응답을 읽지 못했습니다. 장치 연결, 조회 권한과 드라이버 지원을 확인하세요."
        ) from exc
