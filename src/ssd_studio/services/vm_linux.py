"""Linux / WSL2 host adapter. Appended to the standalone VM controller."""

import fcntl
import hashlib
import json
import os
import re
import select
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import time
import uuid
from contextlib import ExitStack, contextmanager, suppress
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ssd_studio.services.vm_host import (
        BASE,
        IMAGES,
        ISOS,
        PFLASH_FDSETS,
        RECORD,
        Conflict,
        cd_options,
        check_blocks,
        check_qcow,
        command,
        disk_options,
        guest_options,
        machine,
        machine_dir,
        media,
        monitor,
        physical_options,
        profile_device,
        read_json,
        resolve_physical_disks,
        resume_physical,
        runtime_file,
    )

if TYPE_CHECKING and sys.platform == "linux":
    from ssd_studio.services.vm_win11 import verify_win11, win11_files

assert sys.platform != "win32"
QEMU = "qemu-system-x86_64"
SSD_QEMU = "qemu-system-x86_64-ssd"
QEMU_IMG = "qemu-img"
_BLOCK_CLASS = Path("/sys/class/block")
_NVME_CLASS = Path("/sys/class/nvme")
_BLOCK_NUMBERS = Path("/sys/dev/block")
_SYS_DEVICES = Path("/sys/devices")
_DEVICES = Path("/dev")
_UDEV = Path("/run/udev/data")
_PROC = Path("/proc")
_BOOT_ID = Path("/proc/sys/kernel/random/boot_id")
_MOUNTS = Path("/proc/self/mountinfo")
_SWAPS = Path("/proc/swaps")
_FSTAB = Path("/etc/fstab")
_BOOT_MOUNTS = {"/boot", "/boot/efi", "/efi"}
_SYSTEM_MOUNTS = _BOOT_MOUNTS | {"/"}
_BOOT_PARTITION_TYPES = {
    "c12a7328-f81f-11d2-ba4b-00a0c93ec93b",  # EFI system
    "21686148-6449-6e6f-744e-656564454649",  # BIOS boot
    "9e1a2d38-c612-4316-aa26-8b49521e5a8b",  # PReP boot
    "bc13c2ff-59e6-4262-a352-b275fd6f7172",  # Extended Boot Loader Partition
}


def _physical_set(index):
    # 5-8 are reserved for VFIO, its guard and pflash.
    return 4 if index == 0 else 8 + index


def _physical_paths(disks):
    # Only the first len(disks) fdsets back guest drives. The rest hold O_EXCL.
    return [*disks, *(p for disk in disks for p in disk.get("alternate_paths", []))]


# Linux UAPI (linux/fs.h), for x86-64: _IOR(0x12, 128, __u64).
_BLKGETDISKSEQ = 0x80081280
_UNKNOWN_USE = "호스트 시스템 디스크 또는 사용 상태를 확인할 수 없습니다."


def _device_number(info):
    return f"{os.major(info.st_rdev)}:{os.minor(info.st_rdev)}"


def _unescape(text):
    return re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), text)


def _device_source(text):
    path = Path(_unescape(text))
    if _DEVICES not in path.parents:
        return None
    try:
        info = path.stat()
    except FileNotFoundError:
        return None
    return _device_number(info) if stat.S_ISBLK(info.st_mode) else None


def _lsblk_partition_info():
    output = subprocess.check_output(
        [
            "lsblk",
            "-J",
            "-l",
            "-o",
            "MAJ:MIN,TYPE,PARTTYPE,PARTFLAGS,UUID,LABEL,PARTUUID,PARTLABEL",
        ],
        timeout=4,
    )
    rows = json.loads(output)["blockdevices"]
    return {row["maj:min"]: row for row in rows}


def _partition_boot_use(row):
    parttype = row.get("parttype")
    if row.get("type") != "part" or not isinstance(parttype, str):
        return "부팅 파티션 유형을 확인할 수 없습니다."
    # util-linux omits PARTFLAGS when its value is zero.
    flags = int(row["partflags"] or "0", 16)
    if parttype.lower().startswith("0x"):
        boot = int(parttype, 16) in (0x41, 0xEA, 0xEF) or bool(flags & 0x80)
    else:
        parttype = str(uuid.UUID(parttype))
        boot = parttype in _BOOT_PARTITION_TYPES or bool(flags & 0x5)
    return "EFI 또는 BIOS 부팅 파티션이 있는 디스크입니다." if boot else None


def _fstab_boot_use(rows):
    try:
        entries = _FSTAB.read_text(encoding="utf-8", errors="surrogateescape").splitlines()
    except FileNotFoundError:
        return set()
    used = set()
    for line in entries:
        fields = line.split()
        if (
            len(fields) < 2
            or fields[0].startswith("#")
            or _unescape(fields[1]).rstrip("/") not in _BOOT_MOUNTS
        ):
            continue
        source = fields[0]
        key, _, value = source.partition("=")
        if key in ("UUID", "LABEL", "PARTUUID", "PARTLABEL"):
            value = _unescape(value.strip("\"'"))
            matches = {
                number for number, row in rows.items() if value and row.get(key.lower()) == value
            }
        else:
            number = _device_source(source)
            matches = {number} if number else set()
        if not matches:
            raise ValueError
        used.update(matches)
    return used


def _open_block_devices():
    own_pid = str(os.getpid())
    used = set()
    for process in _PROC.iterdir():
        if not process.name.isdecimal() or process.name == own_pid:
            continue
        try:
            descriptors = list((process / "fd").iterdir())
        except OSError:
            continue
        for descriptor in descriptors:
            try:
                info = descriptor.stat()
            except OSError:
                continue
            if stat.S_ISBLK(info.st_mode):
                used.add(_device_number(info))
    return used


def _physical_use():
    used: dict[str, str] = {}
    root_known = False
    for line in _MOUNTS.read_text(encoding="utf-8", errors="surrogateescape").splitlines():
        fields = line.split()
        if len(fields) < 10:
            raise ValueError
        separator = fields.index("-", 6)
        # btrfs and FUSE can publish an anonymous major:minor; resolve the block source too.
        numbers = {fields[2]}
        if source := _device_source(fields[separator + 2]):
            numbers.add(source)
        mount = fields[4]
        if mount in _SYSTEM_MOUNTS:
            if not any((_BLOCK_NUMBERS / n).exists() for n in numbers):
                raise ValueError
            root_known |= mount == "/"
        for number in numbers:
            if mount in _SYSTEM_MOUNTS:
                used[number] = "호스트 시스템 디스크입니다."
            else:
                used.setdefault(number, "호스트에 마운트된 디스크입니다.")
    header, *rows = _SWAPS.read_text(encoding="utf-8", errors="surrogateescape").splitlines()
    if not root_known or header.split()[:2] != ["Filename", "Type"]:
        raise ValueError
    for row in rows:
        source, kind, *_ = row.split()
        if kind == "partition":
            number = _device_source(source)
            if not number:
                raise ValueError
            used[number] = "호스트 스왑 디스크입니다."
    partitions = _lsblk_partition_info()
    for number in _fstab_boot_use(partitions):
        used[number] = "호스트의 fstab에 등록된 부팅 디스크입니다."
    for number in _open_block_devices():
        used.setdefault(number, "다른 호스트 프로세스가 열어 둔 디스크입니다.")
    return used, partitions


def _scan_physical_use():
    try:
        used, partitions = _physical_use()
        return used, partitions, str(uuid.UUID(_BOOT_ID.read_text().strip())), None
    except (OSError, ValueError, IndexError, KeyError, TypeError, subprocess.SubprocessError):
        return {}, {}, "", _UNKNOWN_USE


def _sysfs_label(device, label):
    try:
        return (device / label).read_text(errors="replace").strip()[:256]
    except OSError:
        return ""


def _udev_disk_labels(number):
    try:
        lines = (_UDEV / f"b{number}").read_text(errors="replace").splitlines()
    except OSError:
        return {}
    labels = {}
    for line in lines:
        key, _, value = line.partition("=")
        if key in ("E:ID_MODEL", "E:ID_SERIAL_SHORT"):
            labels[key] = value.strip()[:256]
    return labels


def _namespace_controllers(device):
    parent = device.parent
    if re.fullmatch(r"nvme\d+", parent.name):
        return [parent.name]
    if re.fullmatch(r"nvme-subsys\d+", parent.name):
        # A multipath head is named after the subsystem, not the controller.
        members = sorted(
            p.resolve(strict=True) for p in parent.iterdir() if re.fullmatch(r"nvme\d+", p.name)
        )
        owners = []
        for c in members:
            if any(re.sub(r"c\d+n", "n", p.name) == device.name for p in c.iterdir()):
                owners.append(c.name)
        if owners:
            return owners
    raise ValueError("NVMe 네임스페이스의 컨트롤러를 확인할 수 없습니다.")


def _disk_snapshot(entry, used, partitions, boot_id, scan_error):
    device = entry.resolve(strict=True)
    virtual = _SYS_DEVICES / "virtual"
    # Native NVMe multipath publishes its whole namespace under this virtual directory.
    multipath = virtual / "nvme-subsystem" in device.parents and re.fullmatch(
        r"nvme\d+n\d+", entry.name
    )
    if _SYS_DEVICES not in device.parents or (virtual in device.parents and not multipath):
        return None
    settings = (device / "uevent").read_text().splitlines()
    path = _DEVICES / entry.name
    if (
        "DEVTYPE=disk" not in settings
        or f"DEVNAME={entry.name}" not in settings
        or _sysfs_label(device / "device", "type") in ("4", "5")
    ):
        return None
    number, sequence, size, inode, filesystem = "", 0, 0, 0, 0
    reason = scan_error
    try:
        if re.fullmatch(r"nvme\d+c\d+n\d+|mmcblk\d+(?:boot\d+|rpmb|gp\d+)", entry.name) or (
            (device / "hidden").is_file() and (device / "hidden").read_text().strip() != "0"
        ):
            reason = "호스트의 보조 또는 숨겨진 블록 장치입니다."
        number = (device / "dev").read_text().strip()
        size = max(0, int((device / "size").read_text()) * 512)
        sequence = int((device / "diskseq").read_text())
        info = path.lstat()
        inode, filesystem = info.st_ino, info.st_dev
        if not stat.S_ISBLK(info.st_mode) or _device_number(info) != number or sequence <= 0:
            raise ValueError
        members = [device, *(p for p in device.iterdir() if (p / "partition").is_file())]
        for member in members:
            member_number = (member / "dev").read_text().strip()
            if member_number in used:
                reason = used[member_number]
                break
            if any((member / "holders").iterdir()):
                reason = "호스트가 사용 중인 하위 블록 장치가 있습니다."
                break
            if reason is None and member != device:
                reason = _partition_boot_use(partitions.get(member_number, {}))
        if reason is None and (
            size < 512 or (device / "queue" / "logical_block_size").read_text().strip() != "512"
        ):
            reason = "논리 섹터가 512바이트인 디스크만 연결할 수 있습니다."
        if reason is None and (
            (device / "ro").read_text().strip() != "0" or not os.access(path, os.R_OK | os.W_OK)
        ):
            reason = "호스트 실행 계정에 장치 읽기·쓰기 권한이 없습니다."
    except (OSError, ValueError, KeyError, TypeError):
        reason = reason or _UNKNOWN_USE

    labels = _udev_disk_labels(number) if number else {}
    model = _sysfs_label(device / "device", "model") or labels.get("E:ID_MODEL", "")
    serial = _sysfs_label(device / "device", "serial") or labels.get("E:ID_SERIAL_SHORT", "")
    owners = []
    namespace = None
    wwid = ""
    if re.fullmatch(r"nvme\d+n\d+", entry.name):
        try:
            owners = [str(_DEVICES / name) for name in _namespace_controllers(device)]
            nqn = (device.parent / "subsysnqn").read_text().strip()
            nsid = int((device / "nsid").read_text())
            if not nqn or nsid < 1:
                raise ValueError
            namespace = (nqn, nsid)
            # Required only when reconciling multiple block paths.
            with suppress(OSError):
                wwid = (device / "wwid").read_text().strip()
        except (OSError, ValueError):
            reason = reason or "NVMe 컨트롤러, 서브시스템 또는 NSID를 확인할 수 없습니다."
    identity = json.dumps(
        [
            boot_id,
            str(path),
            number,
            sequence,
            inode,
            filesystem,
            size,
            model,
            serial,
            owners,
            namespace,
            wwid,
        ]
    )
    disk = {
        "id": hashlib.sha256(identity.encode()).hexdigest(),
        "path": str(path),
        "size": size,
        "model": model,
        "serial": serial,
    }
    if owners:
        disk["owners"] = owners
        disk["namespace"] = namespace
        disk["wwid"] = wwid
    if not reason:
        try:
            if int((device / "diskseq").read_text()) != sequence:
                reason = _UNKNOWN_USE
        except (OSError, ValueError):
            reason = _UNKNOWN_USE
    if reason:
        disk["blocked_reason"] = reason
    return disk, sequence


def _subsystem_paths(subsystem):
    paths: dict[int, set[Path]] = {}
    try:
        for member in subsystem.iterdir():
            # Native multipath exposes the block device on the subsystem itself.
            if re.fullmatch(r"nvme\d+n\d+", member.name):
                nsid = int((member / "nsid").read_text())
                paths.setdefault(nsid, set()).add(member)
                continue
            if not re.fullmatch(r"nvme\d+", member.name):
                continue
            controller = member.resolve(strict=True)
            for node in controller.iterdir():
                if re.fullmatch(r"nvme\d+n\d+", node.name):
                    nsid = int((node / "nsid").read_text())
                    paths.setdefault(nsid, set()).add(node)
    except (OSError, ValueError, RuntimeError):
        return {}
    return paths


def _direct_nvme_paths():
    # Independently enumerate direct paths, including peers absent from class/block.
    subsystems = {}
    try:
        for subsystem in (_SYS_DEVICES / "virtual" / "nvme-subsystem").iterdir():
            if re.fullmatch(r"nvme-subsys\d+", subsystem.name):
                nqn = (subsystem / "subsysnqn").read_text().strip()
                # Never fold paths across two kernel subsystems reporting the same NQN.
                subsystems[nqn] = {} if nqn in subsystems else _subsystem_paths(subsystem)
    except OSError:
        return {}
    return subsystems


def _namespace_path_error(paths, expected):
    # Even a single visible block device can have a missing peer.
    if not expected or len({p.parent for p in expected}) != len(paths):
        return "서브시스템의 컨트롤러별 경로를 확인할 수 없습니다."
    if len(paths) > 1:
        if not all(re.fullmatch(r"nvme\d+", p.parent.name) for p in expected):
            return "서브시스템과 컨트롤러의 블록 경로가 혼재합니다."
        if not all(d["wwid"] for d in paths):
            return "WWID를 확인할 수 없습니다."
        if len({(d["wwid"], d["size"], d["serial"], d["model"]) for d in paths}) != 1:
            return "WWID, 크기, 일련번호 또는 모델이 서로 다릅니다."
    try:
        if {(_BLOCK_CLASS / Path(d["path"]).name).resolve(strict=True) for d in paths} == expected:
            return None
    except (OSError, RuntimeError):
        pass
    return "서브시스템 경로와 블록 장치 목록이 다릅니다."


def _check_controller_members(owner, disks):
    # Check the original paths before folding shared namespaces into one disk.
    try:
        controller_name = Path(owner).name
        expected = set()
        for parent in {
            (_BLOCK_CLASS / Path(d["path"]).name).resolve(strict=True).parent for d in disks
        }:
            for p in parent.iterdir():
                if re.fullmatch(
                    r"nvme\d+n\d+", p.name
                ) and controller_name in _namespace_controllers(p):
                    expected.add(p.name)
        complete = expected == {Path(d["path"]).name for d in disks}
    except (ValueError, OSError):
        complete = False
    if not complete:
        for d in disks:
            d.setdefault("blocked_reason", "컨트롤러의 모든 네임스페이스를 확인할 수 없습니다.")


def unmapped_controllers(disks):
    # Display only. A controller character device cannot back a QEMU block drive.
    mapped = {c["path"] for disk in disks for c in disk.get("controllers", [])}
    try:
        controllers = sorted(_NVME_CLASS.iterdir())
    except OSError:
        return []
    result = []
    for controller in controllers:
        path = str(_DEVICES / controller.name)
        if path in mapped or not re.fullmatch(r"nvme\d+", controller.name):
            continue
        reason = "네임스페이스의 블록 장치를 확인할 수 없습니다."
        try:
            if not any(
                re.fullmatch(r"nvme\d+(?:c\d+)?n\d+", node.name) for node in controller.iterdir()
            ):
                reason = "호스트에 공개된 네임스페이스가 없어 블록 디스크로 연결할 수 없습니다."
        except FileNotFoundError:
            continue
        except OSError:
            pass
        result.append(
            {
                "path": path,
                "model": _sysfs_label(controller, "model"),
                "serial": _sysfs_label(controller, "serial"),
                "blocked_reason": reason,
            }
        )
    return result


def physical_disks():
    used, partitions, boot_id, scan_error = _scan_physical_use()
    result = []
    groups: dict[str, list] = {}
    namespaces: dict[tuple[str, int], list] = {}
    for entry in sorted(_BLOCK_CLASS.iterdir()):
        try:
            snapshot = _disk_snapshot(entry, used, partitions, boot_id, scan_error)
        except FileNotFoundError:
            # A device can disappear during enumeration. Start always checks again.
            continue
        if snapshot is not None:
            disk = snapshot[0]
            result.append(disk)
            if namespace := disk.pop("namespace", None):
                namespaces.setdefault(namespace, []).append(disk)
            for owner in disk.get("owners", []):
                groups.setdefault(owner, []).append(disk)
    for owner, disks in groups.items():
        _check_controller_members(owner, disks)

    direct = _direct_nvme_paths() if namespaces else {}
    folded = set()
    for (nqn, nsid), paths in namespaces.items():
        expected = direct.get(nqn, {}).get(nsid, set())
        if error := _namespace_path_error(paths, expected):
            reason = f"NSID {nsid} · {error}"
            if len(paths) > 1 or len(expected) > 1:
                reason = f"NSID {nsid}에 여러 블록 경로가 있습니다. {error}"
            for disk in paths:
                disk.setdefault("blocked_reason", reason)
            continue
        if len(paths) == 1:
            continue
        primary, *others = paths
        primary["alternate_paths"] = [{"id": d["id"], "path": d["path"]} for d in others]
        for d in others:
            folded.add(d["id"])
            primary["owners"].extend(d["owners"])
            if d.get("blocked_reason"):
                primary.setdefault("blocked_reason", f"{d['path']} · {d['blocked_reason']}")

    result = [d for d in result if d["id"] not in folded]
    groups.clear()
    for disk in result:
        disk.pop("wwid", None)
        for owner in disk.pop("owners", []):
            groups.setdefault(owner, []).append(disk)
    for owner, disks in groups.items():
        members = [[d["id"], *[p["id"] for p in d.get("alternate_paths", [])]] for d in disks]
        token = hashlib.sha256(json.dumps([owner, members]).encode()).hexdigest()
        for d in disks:
            d.setdefault("controllers", []).append({"id": token, "path": owner})
    return result


@contextmanager
def _claim_physical(disk, scan=None):
    path = Path(disk["path"])
    with ExitStack() as stack:
        try:
            pin = os.open(path, os.O_PATH | os.O_NOFOLLOW)
            stack.callback(os.close, pin)
            before = os.fstat(pin)
            if not stat.S_ISBLK(before.st_mode):
                raise ValueError
            # A whole-disk O_EXCL claim also rejects kernel users of its partitions.
            # QEMU inherits this open file description and holds the claim until exit.
            fd = os.open(f"/proc/self/fd/{pin}", os.O_RDWR | os.O_EXCL)
            stack.callback(os.close, fd)
            after = os.fstat(fd)
            if (after.st_dev, after.st_ino, after.st_rdev) != (
                before.st_dev,
                before.st_ino,
                before.st_rdev,
            ) or not stat.S_ISBLK(after.st_mode):
                raise ValueError
            sequence = int.from_bytes(fcntl.ioctl(fd, _BLKGETDISKSEQ, bytes(8)), sys.byteorder)
            snapshot = _disk_snapshot(_BLOCK_CLASS / path.name, *(scan or _scan_physical_use()))
            if snapshot is None:
                raise ValueError
            current, current_sequence = snapshot
            node = path.lstat()
            if (
                current.get("blocked_reason")
                or current["id"] != disk["id"]
                or sequence != current_sequence
                or (node.st_dev, node.st_ino, node.st_rdev)
                != (after.st_dev, after.st_ino, after.st_rdev)
                or not stat.S_ISBLK(node.st_mode)
            ):
                raise ValueError
        except (OSError, ValueError) as exc:
            raise Conflict(
                "실제 디스크가 변경되었거나 호스트에서 배타적으로 열 수 없습니다."
            ) from exc
        yield fd


def new_disk(path):
    return path.open("xb+")


def check_directory(path, private=False):
    info = path.lstat()
    forbidden = 0o077 if private else 0o022
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & forbidden:
        raise ValueError(f"소유자와 권한을 확인하세요 (권장 0700): {path}")


def enter_run_dir():
    os.umask(0o077)
    root = Path.home()
    for part in (".local", "share", "ssd-studio", "vm"):
        root /= part
        root.mkdir(mode=0o700, exist_ok=True)
        check_directory(root)
    for part in ("images", "iso", "machines", "run"):
        path = root / part
        path.mkdir(mode=0o700, exist_ok=True)
        check_directory(path, private=part == "run")
    os.chdir(root / "run")


def owned(info):
    return stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and info.st_nlink == 1


@contextmanager
def checked_file(path, writable=False, minimum=0):
    # O_PATH로 장치·FIFO를 작동시키지 않고 검증한 뒤 같은 inode만 연다.
    fd = os.open(path, os.O_PATH | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        if not owned(info) or info.st_size < minimum or (writable and info.st_mode & 0o022):
            raise Conflict(f"파일 종류·소유권·링크·권한을 확인하세요: {path.name}")
        with open(f"/proc/self/fd/{fd}", "r+b" if writable else "rb") as handle:
            yield handle
    finally:
        os.close(fd)


def write_json(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        try:
            tmp.write(json.dumps(data).encode())
            tmp.flush()
            os.fsync(tmp.fileno())
            os.replace(tmp.name, path)
        finally:
            Path(tmp.name).unlink(missing_ok=True)


def reclaim_staging(folder):
    for path in folder.glob("*.part"):
        if len(path.stem) != 32 or not all(c in "0123456789abcdef" for c in path.stem):
            continue
        try:
            with checked_file(path) as old:
                fcntl.flock(old, fcntl.LOCK_EX | fcntl.LOCK_NB)
                path.unlink()
        except (FileNotFoundError, BlockingIOError, Conflict):
            continue


@contextmanager
def staging_file():
    # O_TMPFILE에서는 전송 중 SSH나 헬퍼가 강제 종료되어도 파일이 남지 않는다.
    try:
        fd = os.open(ISOS, os.O_TMPFILE | os.O_WRONLY, 0o600)
    except OSError:
        # 익명 파일을 지원하지 않는 볼륨에서는 전송마다 잠금을 유지한다.
        # 생성 직후 잠그기 전까지 다른 전송이 파일을 정리하지 못하게 한다.
        with ExitStack() as stack:
            with runtime_file("staging.lock") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                folder = ISOS / ".uploads"
                folder.mkdir(mode=0o700, exist_ok=True)
                check_directory(folder, private=True)
                reclaim_staging(folder)
                path = folder / f"{uuid.uuid4().hex}.part"
                tmp = stack.enter_context(path.open("xb"))
                stack.callback(path.unlink, missing_ok=True)
                fcntl.flock(tmp, fcntl.LOCK_EX)
            yield tmp
    else:
        with os.fdopen(fd, "wb") as tmp:
            yield tmp


def file_id(handle):
    return os.fstat(handle.fileno()).st_ino


def available(*args, binary=QEMU):
    # -accel help에는 장치 접근 권한이 없는 KVM도 나온다. 실제 초기화를 확인한다.
    try:
        result = subprocess.run(
            [binary, *BASE, *args, "-S", "-qmp", "stdio"],
            input=b'{"execute":"qmp_capabilities"}\n{"execute":"quit"}\n',
            capture_output=True,
            timeout=4,
        )
        return result.returncode == 0 and b'"return"' in result.stdout
    except subprocess.TimeoutExpired:
        return False


def _profile_qemu():
    return shutil.which(SSD_QEMU) or QEMU


def _supports_profiles():
    try:
        result = subprocess.run(
            [_profile_qemu(), "-no-user-config", "-device", "nvme,help"],
            capture_output=True,
            timeout=3,
        )
        return (
            result.returncode == 0
            and b"ssd-profile=<str>" in result.stdout
            and b"ssd-profile-v2-1m=<bool>" in result.stdout
            and b"ssd-profile-v3=<bool>" in result.stdout
        )
    except (OSError, subprocess.TimeoutExpired):
        return False


def profile_capabilities(caps):
    binary = _profile_qemu()
    selected = probe(binary) if binary != QEMU else caps.copy()
    if not selected["accelerator"] or not selected["freeze_dry"]:
        raise Conflict("최신 동결건조용 QEMU(SSDFDR03)와 가속 설정을 확인하세요.")
    return selected


def probe(binary=QEMU):
    installed = bool(shutil.which(binary))
    kvm = installed and available("-machine", "none", "-accel", "kvm", binary=binary)
    tcg = installed and available("-machine", "none", "-accel", "tcg", binary=binary)
    accel = "kvm" if kvm else "tcg" if tcg else None
    version = None
    graphics = False
    if installed:
        result = subprocess.run([binary, "--version"], capture_output=True, timeout=3)
        version = result.stdout.decode(errors="replace").partition("\n")[0][:160]
    if accel:
        with tempfile.TemporaryDirectory(dir=".") as tmp:
            # Unix 소켓 길이 제한을 피하도록 실제 실행과 마찬가지로 상대 경로를 사용한다.
            graphics = available(
                "-accel",
                accel,
                "-vga",
                "std",
                "-vnc",
                f"unix:{Path(tmp).name}/probe",
                binary=binary,
            )
    return {
        "qemu": installed,
        "freeze_dry": bool(accel) and _supports_profiles(),
        "qemu_version": version,
        "qemu_img": bool(shutil.which("qemu-img")),
        "accelerator": accel,
        "kvm": kvm,
        "tcg": tcg,
        "graphics": graphics,
    }


@contextmanager
def connect(name):
    with socket.socket(socket.AF_UNIX) as conn:
        conn.settimeout(2)
        conn.connect(name)
        yield conn


def current(folder):
    # VM 프로세스가 상속한 잠금은 SSH와 요청 수명에 무관하며 비정상 종료 시에도 풀린다.
    if (folder / RECORD).exists() and not (folder / "live.lock").exists():
        raise ValueError("실행 기록의 생존 잠금 파일이 없습니다.")
    with runtime_file(folder / "live.lock") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            record = read_json(folder / RECORD)
            if (
                not record.get("vm_id")
                or bool(record.get("image")) == bool(record.get("machine_id"))
                or record.get("accelerator") not in ("kvm", "tcg")
            ):
                raise ValueError("실행 중인 가상 머신의 식별 정보를 읽을 수 없습니다.") from None
            return record
    # 잠금 파일이 사라져도 살아 있는 QMP를 덮어쓰지 않는다.
    with socket.socket(socket.AF_UNIX) as conn:
        conn.settimeout(1)
        try:
            conn.connect(str(folder / "qmp.sock"))
        except (ConnectionRefusedError, FileNotFoundError):
            return None
        raise ValueError("잠금이 없는 QMP 연결을 발견했습니다.")


def drives(stack, image, config, *, direct=False, approved_cd=None):
    if not config:
        raw = stack.enter_context(media(image, IMAGES))
        return [raw.fileno()], [
            "-add-fd",
            f"fd={raw.fileno()},set=1",
            "-drive",
            "file=/dev/fdset/1,if=virtio,format=raw,snapshot=on",
        ]
    folder = machine_dir(config["machine_id"])
    handle = stack.enter_context(checked_file(folder / "disk.qcow2", writable=True))
    check_qcow(handle, config)
    fd = handle.fileno()
    args = [
        "-add-fd",
        f"fd={fd},set=1,opaque={config['machine_id']}",
        *disk_options(config, "/dev/fdset/1", direct=direct),
    ]
    fds = [fd]
    if config["iso"]:
        cd = approved_cd or stack.enter_context(media(config["iso"], ISOS))
        fds.append(cd.fileno())
        args.extend(
            [
                "-add-fd",
                f"fd={cd.fileno()},set=3,opaque={hashlib.sha256(config['iso'].encode()).hexdigest()}",
                *cd_options(config, "/dev/fdset/3"),
            ]
        )
    return fds, args


_VFIO_STATE = Path("/var/lib/ssd-studio-vfio")
_VFIO_SOCKET = "/run/ssd-studio-vfio.sock"


@contextmanager
def _broker(action, **request):
    with socket.socket(socket.AF_UNIX) as conn:
        conn.settimeout(15)
        try:
            conn.connect(_VFIO_SOCKET)
            conn.sendall(json.dumps(dict(request, action=action)).encode() + b"\n")
            with conn.makefile("rb") as stream:
                reply = json.loads(stream.readline(1 << 20))
        except (OSError, ValueError) as exc:
            raise OSError("호스트 VFIO 서비스와 접근 권한을 확인하세요.") from exc
        if "error" in reply:
            raise Conflict(reply["error"])
        yield conn, reply


def nvme_inventory():
    with _broker("list") as (_, reply):
        reason = None
        if not probe()["kvm"]:
            reason = "KVM을 사용할 수 없습니다."
        elif not os.access("/dev/vfio/vfio", os.R_OK | os.W_OK):
            reason = "VFIO 접근 권한이 없습니다."
        if reason:
            for item in reply["controllers"]:
                item["blocked_reason"] = item.get("blocked_reason") or reason
        return reply


def nvme_recovery(folder):
    if not (folder / RECORD).exists():
        return None
    record = read_json(folder / RECORD)
    failure = ""
    if sys.platform == "linux" and record.get("win11"):
        try:
            win11_files(machine(record["machine_id"]))
        except (Conflict, OSError, ValueError, KeyError, TypeError):
            failure = "UEFI·TPM 종료 기록 확인 실패. 관리자에게 VM 전체 상태 점검을 요청하세요."
    if (record.get("win11") or {}).get("direct") and not record.get("nvme_controller_id"):
        raise Conflict("NVMe 실행 기록이 누락되었습니다.")
    if not record.get("nvme_controller_id"):
        if failure:
            raise Conflict(failure)
        return None
    vm_id = record["vm_id"]
    if folder.name != "vm-" + vm_id:
        raise Conflict("NVMe 실행 기록이 일치하지 않습니다.")
    try:
        with _broker("status", vm_id=vm_id) as (_, reply):
            if reply["state"] == "released":
                if not failure:
                    return None
                reply = dict(state=None, message="NVMe 회수 완료")
            elif reply["state"] not in ("restoring", "failed"):
                raise Conflict("NVMe 회수 상태가 불명확합니다.")
    except (Conflict, OSError) as exc:
        reply = {"state": "failed", "message": str(exc)}
    return dict(
        state="unknown",
        vm_id=vm_id,
        machine_id=record["machine_id"],
        nvme_controller=record.get("nvme_controller"),
        nvme_controllers=record.get("nvme_controllers", []),
        nvme_recovery=reply["state"],
        message=" ".join(filter(None, (reply["message"], failure))),
    )


def _raw_guard(stack, fds, args):
    try:
        fd = os.open(_VFIO_STATE, os.O_DIRECTORY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return  # No administrator-installed VFIO service on this host.
    stack.callback(os.close, fd)
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        os.stat("active.json", dir_fd=fd)
    except FileNotFoundError:
        fds.append(fd)
        args.extend(["-add-fd", f"fd={fd},set=6"])
        return
    except BlockingIOError:
        pass
    raise Conflict("호스트의 NVMe 할당 또는 복구가 진행 중입니다.")


def _controller_record(item):
    result: dict = dict(item, driver="vfio-pci")
    result["namespaces"] = [
        {key: row[key] for key in ("name", "nsid", "size")} for row in item["namespaces"]
    ]
    return result


def _lease_args(record):
    selection = record["nvme_controller_id"]
    key = "ids" if isinstance(selection, list) else "id"
    return {key: selection, "machine_id": record["machine_id"], "vm_id": record["vm_id"]}


def _lease_tag(selection):
    return (
        hashlib.sha256("".join(selection).encode()).hexdigest()
        if isinstance(selection, list)
        else selection
    )


def _nvme_name(index):
    return "ssnvme" if index == 0 else f"ssnvme-{index + 1}"


def _attach_nvme(stack, record, folder, fds, args, secure=None):
    selection = record["nvme_controller_id"]
    if not os.access("/dev/vfio/vfio", os.R_OK | os.W_OK):
        raise Conflict("VFIO 제어 노드 접근 권한이 없습니다.")
    multi = isinstance(selection, list)
    ids = selection if multi else [selection]
    expected = None
    if multi or record.get("win11"):
        with _broker("list") as (_, inventory_reply):
            if inventory_reply.get("partitions_checked") is not True or (
                multi and inventory_reply.get("multi") is not True
            ):
                raise Conflict("관리자에게 VFIO 서비스 업데이트를 요청하세요.")
            matches = [
                r
                for r in inventory_reply["controllers"]
                if r["id"] in ids and not r["blocked_reason"] and r["namespaces"]
            ]
            by_id = {r["id"]: r for r in matches}
            if len(matches) != len(ids) or len(by_id) != len(ids):
                raise Conflict("NVMe 상태가 변경되었습니다. 다시 선택하세요.")
            expected = [by_id[i] for i in ids]
    if record.get("win11"):
        if not secure or secure["tpm"].poll() is not None:
            raise Conflict("swtpm이 종료되었습니다.")
        secure["recheck"]()
    write_json(folder / RECORD, record)
    lease, reply = stack.enter_context(_broker("claim", **_lease_args(record)))
    items = reply["controllers"] if multi else [reply["controller"]]
    if (
        [item["id"] for item in items] != ids
        or (expected is not None and items != expected)
        or len({item["bdf"] for item in items}) != len(items)
        or len({item["group"] for item in items}) != len(items)
    ):
        raise Conflict("선택한 NVMe 구성과 임대가 일치하지 않습니다.")
    for item in items:
        if (
            not re.fullmatch(r"[\da-f]{4}:[\da-f]{2}:[01][\da-f]\.0", item["bdf"])
            or item.get("blocked_reason")
            or not item["group"].isdigit()
            or not os.access("/dev/vfio/" + item["group"], os.R_OK | os.W_OK)
        ):
            raise Conflict("NVMe 신원 또는 VFIO 그룹 접근 권한을 확인하세요.")
    controllers = [_controller_record(item) for item in items]
    record["nvme_controller"] = controllers[0]
    if multi:
        record["nvme_controllers"] = controllers
    fd = lease.fileno()
    fds.append(fd)
    if not record.get("win11"):
        args.append("-S")
    args.extend(["-add-fd", f"fd={fd},set=5,opaque={_lease_tag(selection)}"])
    for i, item in enumerate(items):
        args.extend(["-device", f"vfio-pci,id={_nvme_name(i)},host={item['bdf']},rombar=0"])


def _verify_nvme(stream, record, fdsets):
    tags = [fd.get("opaque") for s in fdsets if s["fdset-id"] == 5 for fd in s["fds"]]
    item = record.get("nvme_controller")
    if not item:
        if (
            tags
            or record.get("nvme_controllers")
            or record.get("nvme_controller_id")
            or (record.get("win11") or {}).get("direct")
        ):
            raise ValueError("NVMe 실행 기록이 누락되었습니다.")
        return
    items = record.get("nvme_controllers", [item])
    selection = record.get("nvme_controller_id")
    if (
        not items
        or items[0] != item
        or not selection
        or [r["id"] for r in items] != (selection if isinstance(selection, list) else [selection])
        or tags != [_lease_tag(selection)]
        or record.get("physical_disk")
        or record.get("iso")
        or record["accelerator"] != "kvm"
    ):
        raise ValueError("할당된 NVMe PCI 장치가 실행 기록과 다릅니다.")
    names = [_nvme_name(i) for i in range(len(items))]
    devices = [dev for bus in command(stream, "query-pci") for dev in bus["devices"]]
    if record.get("win11"):
        # Fixed q35 host bridge, LPC, SATA, SMBus and standard VGA only.
        onboard = {
            (0x8086, 0x29C0),
            (0x8086, 0x2918),
            (0x8086, 0x2922),
            (0x8086, 0x2930),
            (0x1234, 0x1111),
        }
        others = [
            (d["id"]["vendor"], d["id"]["device"]) for d in devices if d.get("qdev_id") not in names
        ]
        if len(others) != len(onboard) or set(others) != onboard:
            raise ValueError("Windows 11 PCI 장치 구성이 다릅니다.")
    if sorted(
        d["qdev_id"] for d in devices if (d.get("qdev_id") or "").startswith("ssnvme")
    ) != sorted(names):
        raise ValueError("NVMe PCI 장치 수가 다릅니다.")
    for name, item in zip(names, items, strict=True):
        path = command(stream, "qom-get", path="/machine/peripheral/" + name, property="sysfsdev")
        pci = next(d["id"] for d in devices if d.get("qdev_id") == name)
        if path != "/sys/bus/pci/devices/" + item["bdf"] or any(
            pci[k] != int(item[k], 16) for k in ("vendor", "device")
        ):
            raise ValueError("할당된 NVMe PCI 장치가 실행 기록과 다릅니다.")


def verify_nvme_lease(record):
    with _broker("verify", **_lease_args(record)) as (_, reply):
        if reply.get("verified") is not True:
            raise Conflict("NVMe 임대를 확인할 수 없습니다.")
        multi = isinstance(record["nvme_controller_id"], list)
        if multi or record.get("win11"):
            items = reply["controllers"] if multi else [reply["controller"]]
            if [_controller_record(r) for r in items] != record.get(
                "nvme_controllers", [record["nvme_controller"]]
            ):
                raise Conflict("NVMe 임대 장치가 실행 기록과 다릅니다.")


def launch_nvme(config, caps, folder, record):
    # Keep the inherited control lock until QMP validation finishes even if SSH dies.
    # This standalone Linux helper is single threaded. Only the parent writes stdout.
    pid = os.fork()
    if pid == 0:
        try:
            os.setsid()
            with open(os.devnull, "r+b") as sink:
                for fd in range(3):
                    os.dup2(sink.fileno(), fd)
            launch(None, config, caps, None, folder, record)
        except Exception as exc:
            try:
                write_json(folder / "failure.json", {"message": str(exc)[:512]})
            finally:
                os._exit(1)
        os._exit(0)
    if os.waitpid(pid, 0)[1]:
        if (folder / "failure.json").exists():
            raise Conflict(read_json(folder / "failure.json")["message"])
        raise Conflict("NVMe 시작이 중단되었습니다. 호스트 상태를 다시 조회하세요.")


def _attach_profile(stack, record, fds, args):
    profile = record["ssd_profile"]
    if not re.fullmatch("[0-9a-f]{32}", profile["id"]) or not re.fullmatch(
        "[0-9a-f]{64}", profile["revision"]
    ):
        raise Conflict("잘못된 SSD 프로파일 식별자입니다.")
    # No profile file in the VM folder. Only the child inherits the anonymous fd.
    handle = stack.enter_context(tempfile.TemporaryFile(dir="."))  # noqa: SIM115
    handle.write(record.pop("profile_bytes"))
    handle.flush()
    handle.seek(0)
    fd = handle.fileno()
    fds.append(fd)
    record["profile_fd"] = fd
    args.extend(
        [
            "-S",
            "-blockdev",
            "driver=null-co,node-name=ssfreeze,size=1073741824,read-zeroes=on",
            "-device",
            f"nvme,id={profile_device(profile)},drive=ssfreeze,"
            f"serial=SSD-STUDIO-FROZEN,ssd-profile=/proc/self/fd/{fd}",
        ]
    )


def launch(image, config, caps, physical_disk_id, folder, record, secure=None):
    vm_id = record["vm_id"]
    with ExitStack() as stack:
        direct = record.get("nvme_controller_id") is not None
        frozen = bool(record.get("ssd_profile"))
        paused = bool(secure or direct or physical_disk_id is not None or frozen)
        fds, args = drives(stack, image, config, direct=direct, approved_cd=secure and secure["cd"])
        if secure:
            fds.extend(secure["fds"])
            args.extend(secure["args"])
        lock = secure["lock"] if secure else stack.enter_context(runtime_file(folder / "live.lock"))
        log = stack.enter_context(runtime_file(folder / "launch.log"))
        log.truncate(0)
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if frozen:
            _attach_profile(stack, record, fds, args)
        elif direct:
            _attach_nvme(stack, record, folder, fds, args, secure)
        elif physical_disk_id is not None:
            _raw_guard(stack, fds, args)
            disks = resolve_physical_disks(physical_disk_id)
            filenames = []
            paths = _physical_paths(disks)
            scan = _scan_physical_use() if len(paths) > 1 else None
            for i, path in enumerate(paths):
                fd = stack.enter_context(_claim_physical(path, scan))
                number = _physical_set(i)
                fds.append(fd)
                args.extend(["-add-fd", f"fd={fd},set={number},opaque={path['id']}"])
                if i < len(disks):
                    filename = f"/dev/fdset/{number}"
                    filenames.append(filename)
                    args.extend(physical_options(config, filename, i))
            if (len(disks) > 1 or disks[0].get("controllers")) and resolve_physical_disks(
                physical_disk_id
            ) != disks:
                raise Conflict("열기 전후 NVMe 네임스페이스 구성이 바뀌었습니다.")
            record.update(
                physical_disk=disks[0],
                physical_filename=filenames[0],
                physical_disks=disks,
                physical_filenames=filenames,
            )
        write_json(folder / RECORD, record)
        if caps["graphics"]:
            args.extend(["-vga", "std", "-vnc", f"unix:{folder}/vnc.sock"])
        # 새 세션과 상속된 잠금은 SSH 단절과 ExecService의 프로세스 그룹 정리를 견딘다.
        observing = secure and secure.get("observe")
        proc = subprocess.Popen(
            [
                _profile_qemu() if frozen else QEMU,
                *BASE,
                "-accel",
                caps["accelerator"],
                *guest_options(config, caps["accelerator"]),
                "-m",
                str(config["memory_mb"] if config else 1024),
                "-smp",
                str(config["cpus"] if config else 1),
                "-uuid",
                vm_id,
                "-add-fd",
                f"fd={lock.fileno()},set=2",
                *args,
                "-qmp",
                f"unix:{folder}/qmp.sock,server=on,wait=off",
                "-serial",
                f"unix:{folder}/serial.sock,server=on,wait=off",
            ],
            pass_fds=(*fds, lock.fileno()),
            start_new_session=True,
            stdin=subprocess.PIPE if observing else subprocess.DEVNULL,
            stdout=subprocess.PIPE if observing else subprocess.DEVNULL,
            stderr=subprocess.DEVNULL if secure else log,
        )
    started = False
    try:
        for _ in range(100):
            if proc.poll() is not None:
                with checked_file(folder / "launch.log") as output:
                    detail = output.read(512).decode(errors="replace")
                raise Conflict(f"QEMU가 종료되었습니다. {detail}")
            try:
                with monitor(vm_id, folder) as stream:
                    if paused:
                        resume_physical(stream, record)
                    else:
                        command(stream, "query-status")
                    started = True
                    return proc if secure else record
            except (FileNotFoundError, ConnectionRefusedError):
                time.sleep(0.05)
        raise TimeoutError("QMP 시작 대기 시간 초과")
    finally:
        if paused and not started and proc.poll() is None:
            proc.kill()
            proc.wait(timeout=2)


def mounted_iso(stream, record):
    # UUID는 실행을 식별한다. fdset 태그로 영구 VM과 미디어도 실행 기록에 대조한다.
    fdsets = command(stream, "query-fdsets")
    if (
        record.get("win11")
        and record.get("nvme_controller")
        and (
            sorted(s["fdset-id"] for s in fdsets) != [1, 2, 5, 7, 8]
            or any(len(s["fds"]) != 1 for s in fdsets)
            or any(s["fds"][0].get("opaque") is not None for s in fdsets if s["fdset-id"] == 2)
        )
    ):
        raise ValueError("Windows 11 NVMe fdset 구성이 다릅니다.")
    _verify_nvme(stream, record, fdsets)
    if record.get("ssd_profile"):
        path = "/machine/peripheral/" + profile_device(record["ssd_profile"])
        profile_file = command(stream, "qom-get", path=path, property="ssd-profile")
        if profile_file != f"/proc/self/fd/{record['profile_fd']}":
            raise ValueError("실행 중인 SSD 프로파일이 다릅니다.")
    if record.get("win11"):
        verify_win11(stream, record, fdsets)
    elif any(s["fdset-id"] in PFLASH_FDSETS for s in fdsets):
        raise ValueError("실행 기록에 없는 pflash를 발견했습니다.")
    tags = {item["fdset-id"]: fd.get("opaque") for item in fdsets for fd in item["fds"]}
    physical_tags = sorted(
        (item["fdset-id"], fd.get("opaque"))
        for item in fdsets
        if item["fdset-id"] == 4 or item["fdset-id"] >= 9
        for fd in item["fds"]
    )
    disk = record.get("physical_disk")
    if disk is not None:
        physical = record.get("physical_disks", [disk])
        expected = [(_physical_set(i), d["id"]) for i, d in enumerate(_physical_paths(physical))]
        if (
            not physical
            or physical[0] != disk
            or physical_tags != expected
            or record.get("physical_filenames", [record.get("physical_filename")])
            != [f"/dev/fdset/{_physical_set(i)}" for i in range(len(physical))]
        ):
            raise ValueError("실행 중인 실제 디스크 식별자가 다릅니다.")
    elif physical_tags or record.get("physical_disks"):
        raise ValueError("실행 기록에 없는 실제 디스크를 발견했습니다.")
    if tags.get(1) != record.get("machine_id"):
        raise ValueError("실행 중인 디스크의 가상 머신 ID가 다릅니다.")
    if not record.get("machine_id"):
        # Snapshot mode presents a writable temporary overlay over the raw fd.
        blocks = [b["inserted"] for b in command(stream, "query-block") if b.get("inserted")]
        node = blocks[0] if len(blocks) == 1 else {}
        base = node.get("image", {}).get("backing-image", {})
        if (
            1 not in tags
            or node.get("drv") != "qcow2"
            or node.get("ro") is not False
            or node.get("backing_file_depth") != 1
            or base.get("format") != "raw"
            or base.get("filename") != "/dev/fdset/1"
        ):
            raise ValueError("임시 이미지의 스냅샷 구성이 다릅니다.")
        return None
    iso = check_blocks(stream, record, "/dev/fdset/1", "/dev/fdset/3")
    if iso and tags.get(3) != hashlib.sha256(iso.encode()).hexdigest():
        raise ValueError("실행 중인 ISO 식별자가 다릅니다.")
    if record.get("nvme_controller"):
        verify_nvme_lease(record)
    return iso


def relay(serial):
    serial.settimeout(10)  # 입력을 읽지 않는 게스트에 재연결이 영구히 막히지 않게 한다.
    while True:
        readable, _, _ = select.select([0, serial], [], [])
        if 0 in readable:
            data = os.read(0, 16384)
            if not data:
                return
            serial.sendall(data)
        if serial in readable:
            data = serial.recv(16384)
            if not data:
                return
            sys.stdout.buffer.write(data)
            sys.stdout.buffer.flush()


def control_lock_file(handle, release=False):
    fcntl.flock(handle, fcntl.LOCK_UN if release else fcntl.LOCK_EX)


def publish_iso(tmp, target):
    name = target.name
    # linkat(AT_SYMLINK_FOLLOW)로 열린 inode만 공개하며, 기존 경로를 교체하지 않는다.
    folder = os.open(ISOS, os.O_DIRECTORY)
    try:
        os.link(f"/proc/self/fd/{tmp.fileno()}", name, dst_dir_fd=folder, follow_symlinks=True)
        if isinstance(tmp.name, str):
            os.unlink(tmp.name)
        os.fsync(folder)
    except FileExistsError:
        raise Conflict("같은 이름의 파일이 있습니다.") from None
    finally:
        os.close(folder)
