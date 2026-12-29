"""로컬 및 SSH Linux에서 실행하는 고정 읽기 전용 NVMe 수집기. 표준 라이브러리만 쓴다."""

from __future__ import annotations

import ctypes
import hashlib
import json
import os
import re
import stat
import struct
import sys
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from dataclasses import asdict, dataclass
from pathlib import Path

_SYSFS = Path("/sys/class/nvme")


class DeviceChanged(Exception):
    pass


@dataclass(frozen=True)
class Command:
    opcode: int
    nsid: int
    selector: int  # Identify CNS 또는 Log Page ID
    length: int


IDENTIFY = Command(6, 0, 1, 4096)
SMART = Command(2, 0xFFFFFFFF, 2, 512)
FIRMWARE = Command(2, 0xFFFFFFFF, 3, 512)
RAE = 1 << 15


@dataclass(frozen=True)
class Controller:
    path: str
    model: str
    serial: str
    location: str

    def __post_init__(self) -> None:
        if (
            not re.fullmatch(r"/dev/nvme[0-9]{1,10}", self.path)
            or not re.fullmatch(r"[ -~]{1,40}", self.model)
            or not re.fullmatch(r"[ -~]{1,20}", self.serial)
            or not re.fullmatch(r"[0-9a-f:-]{1,96}", self.location)
        ):
            raise ValueError("invalid NVMe identity")

    def key(self, scope: str) -> str:
        identity = "\0".join((scope, self.path, self.model, self.serial, self.location))
        return hashlib.sha256(identity.encode("ascii")).hexdigest()

    def check_identify(self, data: bytes) -> None:
        if len(data) != IDENTIFY.length:
            raise ValueError
        serial = data[4:24].decode("ascii").strip(" \0")
        model = data[24:64].decode("ascii").strip(" \0")
        if (serial, model) != (self.serial, self.model):
            raise DeviceChanged


def _info(path: str, fd: int | None = None) -> Controller | None:
    root = _SYSFS / Path(path).name
    if sys.platform != "linux":
        return _read_info(root, path, fd)
    # Pin the sysfs directory across all reads, even if the controller is rebound.
    directory = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        return _read_info(Path(f"/proc/self/fd/{directory}"), path, fd)
    finally:
        os.close(directory)


def _read_info(root: Path, path: str, fd: int | None) -> Controller | None:
    def field(name: str) -> str:
        return (root / name).read_text(encoding="ascii").strip()

    if field("transport") != "pcie" or field("state") != "live":
        return None
    dev = field("dev")
    boot = ""
    if sys.platform == "linux":
        boot = Path("/proc/sys/kernel/random/boot_id").read_text(encoding="ascii").strip()
        if fd is not None:
            info = os.fstat(fd)
            if (
                not stat.S_ISCHR(info.st_mode)
                or f"{os.major(info.st_rdev)}:{os.minor(info.st_rdev)}" != dev
            ):
                raise DeviceChanged
    return Controller(path, field("model"), field("serial"), f"{dev}:{root.stat().st_ino}:{boot}")


def controllers() -> tuple[list[Controller], bool]:
    devices = []
    omitted = False
    for entry in sorted(_SYSFS.glob("nvme*")):
        if re.fullmatch(r"nvme[0-9]+", entry.name):
            try:
                device = _info(f"/dev/{entry.name}")
                if device:
                    devices.append(device)
            except (OSError, ValueError):
                omitted = True
    return devices, omitted


def _ioctl(fd: int, command: bytearray) -> int:
    if sys.platform != "linux":
        raise OSError
    import fcntl

    # linux/nvme_ioctl.h: _IOWR('N', 0x41, struct nvme_passthru_cmd)
    return fcntl.ioctl(fd, 0xC0484E41, command, True)


@contextmanager
def _open(path: str) -> Iterator[int]:
    if sys.platform != "linux":
        raise OSError
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        yield fd
    finally:
        os.close(fd)


def _read(fd: int, cmd: Command) -> bytes:
    data = ctypes.create_string_buffer(cmd.length)
    packet = bytearray(72)
    struct.pack_into("=B3xI", packet, 0, cmd.opcode, cmd.nsid)
    struct.pack_into("=Q", packet, 24, ctypes.addressof(data))
    cdw10 = cmd.selector
    if cmd.opcode == 2:
        # NUMDL과 RAE(비동기 알림 유지)
        cdw10 |= ((cmd.length // 4 - 1) << 16) | RAE
    struct.pack_into("=II", packet, 36, cmd.length, cdw10)
    struct.pack_into("=I", packet, 64, 5000)  # timeout_ms
    if _ioctl(fd, packet) != 0:
        raise OSError("NVMe completion failure")
    return data.raw


def capture(scope: str, device_id: str) -> tuple[Controller, list[bytes]]:
    device = next((d for d in controllers()[0] if d.key(scope) == device_id), None)
    if device is None:
        raise DeviceChanged
    with _open(device.path) as fd:
        if _info(device.path, fd) != device:
            raise DeviceChanged
        identify = _read(fd, IDENTIFY)
        device.check_identify(identify)
        buffers = [identify, _read(fd, SMART)]
        if identify[256] & 4:
            with suppress(OSError):
                buffers.append(_read(fd, FIRMWARE))
        return device, buffers


def main() -> None:
    if sys.platform != "linux":
        sys.exit(1)
    scope, *selection = sys.argv[1:]
    if not selection:
        devices, omitted = controllers()
        print(json.dumps(dict(devices=[asdict(d) for d in devices], omitted=omitted)))
        return
    try:
        device, buffers = capture(scope, selection[0])
    except DeviceChanged:
        sys.exit(20)
    except (OSError, ValueError):
        sys.exit(21)
    print(json.dumps(dict(device=asdict(device), buffers=[b.hex() for b in buffers])))


if __name__ == "__main__":
    main()
