"""SSD 동결건조용 컨트롤러 목록과 고정된 읽기 명령(아키텍처 5.5.6)."""

from __future__ import annotations

import ctypes
import hashlib
import re
import struct
import sys
from collections.abc import Iterator
from contextlib import contextmanager, suppress

from pydantic import BaseModel

from ssd_studio.errors import ConflictError, InvalidRequestError, UnavailableError, UnsupportedError
from ssd_studio.services import nvme_linux
from ssd_studio.services.freeze_dry import Rule
from ssd_studio.services.nvme_linux import Command

_PLATFORM = sys.platform
_CHANGED = "NVMe 장치가 변경되었거나 사라졌습니다. 목록을 다시 조회하세요."


class CaptureDevice(BaseModel):
    id: str
    path: str
    model: str
    serial: str


class CaptureDevices(BaseModel):
    devices: list[CaptureDevice]
    message: str | None = None


def _device(path: str, model: str, serial: str, location: str = "") -> CaptureDevice:
    if not model or not serial or not model.isprintable() or not serial.isprintable():
        raise ValueError("missing controller identity")
    identity = "\0".join((path, model, serial, location)).encode()
    return CaptureDevice(
        id=hashlib.sha256(identity).hexdigest(), path=path, model=model, serial=serial
    )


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


def _win_read(handle: int, cmd: Command) -> bytes:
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


def linux_devices(
    scope: str, controllers: list[nvme_linux.Controller], omitted: bool
) -> CaptureDevices:
    return CaptureDevices(
        devices=[
            CaptureDevice(id=d.key(scope), path=d.path, model=d.model, serial=d.serial)
            for d in controllers
        ],
        message="식별 정보나 조회 권한을 확인할 수 없는 장치는 제외했습니다." if omitted else None,
    )


def list_devices() -> CaptureDevices:
    try:
        if _PLATFORM == "linux":
            return linux_devices("", *nvme_linux.controllers())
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
            with _win_open(path) as handle:
                device = _win_info(path, handle)
            if device:
                devices.append(device)
        except (OSError, ValueError):
            message = "식별 정보나 조회 권한을 확인할 수 없는 장치는 제외했습니다."
    return CaptureDevices(devices=devices, message=message)


def _rules(identify: bytes, smart: bytes, firmware: bytes | None = None) -> list[Rule]:
    def collect(cmd: Command, data: bytes) -> Rule:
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

    def log_rules(cmd: Command, data: bytes) -> tuple[Rule, Rule]:
        # RAE=0으로 추가 조회하면 호스트의 알림을 지울 수 있어 같은 응답을 쓴다.
        default = collect(cmd, data)
        retained = default.model_copy(
            update={"cdw": [cmd.selector | nvme_linux.RAE, 0, 0, 0, 0, 0]}
        )
        return retained, default

    rules = [collect(nvme_linux.IDENTIFY, identify), *log_rules(nvme_linux.SMART, smart)]
    if firmware is not None:
        if not identify[256] & 4:
            raise ValueError
        rules.extend(log_rules(nvme_linux.FIRMWARE, firmware))
    return rules


def linux_rules(device: nvme_linux.Controller, buffers: list[bytes]) -> list[Rule]:
    """원격에서 보낸 데이터도 로컬에서 명령 종류, 길이와 Identify 신원을 검증한다."""
    if len(buffers) not in (2, 3):
        raise ValueError
    device.check_identify(buffers[0])
    return _rules(*buffers)


def capture(device_id: str) -> list[Rule]:
    if not re.fullmatch("[0-9a-f]{64}", device_id):
        raise InvalidRequestError("NVMe 장치 ID를 확인하세요.")
    if _PLATFORM not in ("linux", "win32"):
        raise UnsupportedError("Windows와 Linux에서만 수집할 수 있습니다.")
    try:
        if _PLATFORM == "linux":
            return linux_rules(*nvme_linux.capture("", device_id))
        device = next((d for d in list_devices().devices if d.id == device_id), None)
        if device is None:
            raise ConflictError(_CHANGED)
        with _win_open(device.path) as handle:
            if _win_info(device.path, handle) != device:
                raise ConflictError(_CHANGED)
            identify = _win_read(handle, nvme_linux.IDENTIFY)
            # Windows 드라이버는 일련번호를 바꾸기도 하므로 열린 핸들의 설명자로 비교한다.
            serial = identify[4:24].decode("ascii").strip(" \0")
            model = identify[24:64].decode("ascii").strip(" \0")
            if not model or not serial:
                raise ValueError
            smart = _win_read(handle, nvme_linux.SMART)
            firmware = None
            if identify[256] & 4:
                with suppress(OSError, ValueError):
                    firmware = _win_read(handle, nvme_linux.FIRMWARE)
            return _rules(identify, smart, firmware)
    except nvme_linux.DeviceChanged as exc:
        raise ConflictError(_CHANGED) from exc
    except (OSError, ValueError) as exc:
        raise UnavailableError(
            "NVMe 응답을 읽지 못했습니다. 장치 연결, 조회 권한과 드라이버 지원을 확인하세요."
        ) from exc
