"""대상에서 OS별 어댑터와 함께 독립 실행하는 공통 VM 제어. 표준 라이브러리만 사용한다."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
import uuid
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import TYPE_CHECKING

# Each isolated host receives exactly one OS adapter, executed in this namespace.
if TYPE_CHECKING and sys.platform == "win32":
    from ssd_studio.services.vm_win_storage import (
        check_directory,
        checked_file,
        enter_run_dir,
        file_id,
        new_disk,
        owned,
        staging_file,
        write_json,
    )
    from ssd_studio.services.vm_windows import (
        QEMU_IMG,
        connect,
        control_lock_file,
        current,
        launch,
        mounted_iso,
        physical_disks,
        probe,
        publish_iso,
        relay,
    )
elif TYPE_CHECKING:
    from ssd_studio.services.vm_linux import (
        QEMU_IMG,
        check_directory,
        checked_file,
        connect,
        control_lock_file,
        current,
        enter_run_dir,
        file_id,
        launch,
        launch_nvme,
        mounted_iso,
        new_disk,
        nvme_inventory,
        nvme_recovery,
        owned,
        physical_disks,
        probe,
        profile_capabilities,
        publish_iso,
        relay,
        staging_file,
        unmapped_controllers,
        write_json,
    )

if TYPE_CHECKING and sys.platform == "linux":
    from ssd_studio.services.vm_win11 import (
        check_win11,
        create_win11,
        launch_win11,
        native_win11,
        require_win11_assignment,
        win11_assignment,
        win11_files,
        win11_support,
    )

SERVER = "windows-server-2025"
WIN10 = "windows-10"
WIN11 = "windows-11"
WINDOWS_GUESTS = (SERVER, WIN10, WIN11)
PFLASH_FDSETS = {7: "sscode", 8: "ssvars"}  # fdset 6 holds the legacy raw disk guard.
BASE = ["-no-user-config", "-nodefaults", "-display", "none", "-monitor", "none", "-nic", "none"]
IMAGES = Path("../images")
MACHINES = Path("../machines")
ISOS = Path("../iso")
GIB = 1024**3
RECORD = Path("instance.json")


class Conflict(Exception):
    pass


@contextmanager
def runtime_file(name):
    path = Path(name)
    with suppress(FileExistsError):
        path.touch(mode=0o600, exist_ok=False)
    with checked_file(path, writable=True) as handle:
        yield handle


def read_json(path):
    with checked_file(path) as handle:
        data = json.loads(handle.read(1 << 20) if path.name == RECORD.name else handle.read(16384))
        if not isinstance(data, dict):
            raise ValueError("가상 머신 설정 형식이 잘못되었습니다.")
        return data


def valid_filename(name):
    return (
        isinstance(name, str)
        and name.isprintable()
        and "/" not in name
        and "\\" not in name
        and len(name.encode()) <= 255
    )


def iso_name(name):
    return (
        valid_filename(name)
        and not name.startswith(".")
        and name.lower().endswith(".iso")
        and (sys.platform != "win32" or name.isascii())
    )


def images(folder=IMAGES):
    if sys.platform == "win32" and folder == IMAGES:
        return []
    result = []
    for path in folder.iterdir():
        if folder == ISOS:
            if not iso_name(path.name):
                continue
        elif not valid_filename(path.name) or path.suffix not in (".raw", ".img"):
            continue
        try:
            info = path.lstat()
            if owned(info) and info.st_size >= 512:
                if sys.platform == "win32":
                    with checked_file(path, minimum=512):
                        pass
                result.append(path.name)
        except (Conflict, OSError):
            continue
    return sorted(result)


def media(name, folder):
    if name not in images(folder):
        raise Conflict("전용 폴더의 이미지를 다시 선택하세요.")
    return checked_file(folder / name, minimum=512)


def free_bytes():
    return shutil.disk_usage(MACHINES).free


def upload(value):
    name, size = value["name"], value["size"]
    if not iso_name(name) or not 512 <= size <= 64 * GIB:
        raise Conflict("올바른 ISO 파일을 선택하세요 (최대 64 GiB).")
    target = ISOS / name
    if os.path.lexists(target):
        raise Conflict("같은 이름의 파일이 있습니다.")
    # 장시간 전송은 제어 잠금을 잡지 않는다. 완성 전에는 ISO 목록에 노출되지 않는다.
    with staging_file() as tmp:
        if size > shutil.disk_usage(ISOS).free:
            raise Conflict("ISO를 저장할 공간이 부족합니다.")
        digest = hashlib.sha256()
        remaining = size
        while remaining:
            chunk = sys.stdin.buffer.read(min(remaining, 1024 * 1024))
            if not chunk:
                raise Conflict("ISO 전송이 중단되었습니다.")
            tmp.write(chunk)
            digest.update(chunk)
            remaining -= len(chunk)
        if sys.stdin.buffer.read(32) != digest.digest():
            raise Conflict("ISO SHA-256 검증에 실패했습니다.")
        tmp.flush()
        os.fsync(tmp.fileno())
        publish_iso(tmp, target)
    return {"name": name, "sha256": digest.hexdigest()}


def machine_dir(machine_id):
    if not isinstance(machine_id, str) or str(uuid.UUID(machine_id)) != machine_id:
        raise Conflict("올바른 가상 머신 ID가 필요합니다.")
    return MACHINES / machine_id


def settings(value):
    name, iso, boot = value["name"], value["iso"], value["boot"]
    memory, cpus = value["memory_mb"], value["cpus"]
    guest = value.get("guest", "linux")
    force_tcg = value.get("force_tcg", False)
    if (
        not isinstance(name, str)
        or not name.strip()
        or not name.isprintable()
        or len(name) > 64
        or (iso is not None and not iso_name(iso))
        or boot not in ("disk", "iso")
        or (boot == "iso" and not iso)
        or type(memory) is not int
        or not 256 <= memory <= 65536
        or type(cpus) is not int
        or not 1 <= cpus <= 32
        or guest not in ("linux", *WINDOWS_GUESTS)
        or type(force_tcg) is not bool
    ):
        raise Conflict("가상 머신 설정을 확인하세요.")
    if guest == WIN11 and (cpus < 2 or memory < 4096 or value["disk_gb"] < 64 or force_tcg):
        raise Conflict("Windows 11에는 KVM, 2 vCPU, 4096 MiB 및 64 GiB 이상이 필요합니다.")
    if guest in WINDOWS_GUESTS and (memory < 4096 or value.get("disk_gb", 32) < 32):
        raise Conflict("Windows에는 메모리 4096 MiB와 디스크 32 GiB 이상이 필요합니다.")
    return dict(
        name=name.strip(),
        iso=iso,
        boot=boot,
        memory_mb=memory,
        cpus=cpus,
        guest=guest,
        force_tcg=force_tcg,
    )


def machine(machine_id):
    folder = machine_dir(machine_id)
    check_directory(folder, private=True)
    info = read_json(folder / "machine.json")
    with checked_file(folder / "disk.qcow2") as handle:
        identity = file_id(handle)
    if (
        info["machine_id"] != machine_id
        or type(info["disk_gb"]) is not int
        or not 1 <= info["disk_gb"] <= 2048
        or identity != info["inode"]
    ):
        raise Conflict("가상 머신 설정 또는 전용 디스크가 변경되었습니다.")
    result = dict(settings(info), machine_id=machine_id, disk_gb=info["disk_gb"], inode=identity)
    if result["guest"] == WIN11:
        result["firmware"] = info["firmware"]
    elif "firmware" in info or (
        sys.platform == "linux"
        and any((folder / p).exists() for p in ("vars.fd", "tpm.bin", "state.json"))
    ):
        raise Conflict("기존 펌웨어 설정을 변경할 수 없습니다.")
    return result


def inventory():
    result = []
    for folder in MACHINES.iterdir():
        try:
            if not folder.name.startswith("."):
                item = machine(folder.name)
                if sys.platform == "linux" and item["guest"] == WIN11:
                    item.update(win11_assignment(item))
                del item["inode"]
                item.pop("firmware", None)
                result.append(item)
        except (OSError, ValueError, TypeError, KeyError, Conflict):
            # 손상된 디렉터리 하나 때문에 다른 VM의 제어까지 막지 않는다.
            continue
    return sorted(result, key=lambda m: (m["name"], m["machine_id"]))


def save_machine(value, create=False, *, eject=False):
    saved = None if create else machine(value["machine_id"])
    if saved is not None:
        value = {**saved, **value, "guest": saved["guest"], "disk_gb": saved["disk_gb"]}
    info = settings(value)
    if info["iso"] and info["iso"] not in images(ISOS):
        raise Conflict("설치 ISO를 다시 선택하세요.")
    firmware = None
    if info["guest"] == WIN11 and not eject:
        if sys.platform != "linux":
            raise Conflict("Windows 11에는 네이티브 Linux KVM이 필요합니다.")
        native_win11()
        firmware = check_win11(probe(), info, saved)
    if saved is not None:
        folder = machine_dir(value["machine_id"])
        write_json(folder / "machine.json", {**saved, **info})
        return
    size = value["disk_gb"]
    if not info["iso"] or type(size) is not int or not 1 <= size <= 2048:
        raise Conflict("설치 ISO와 디스크 용량을 확인하세요.")
    if not QEMU_IMG or not shutil.which(QEMU_IMG):
        raise Conflict("실행 대상에 qemu-img를 설치하세요.")
    if size * GIB > free_bytes():
        raise Conflict("디스크 용량보다 호스트의 여유 공간이 작습니다.")
    machine_id = str(uuid.uuid4())
    folder = machine_dir(machine_id)
    # On Windows inherit the parent SID-only ACL. Python's special 0700 also grants administrators.
    if sys.platform == "win32":
        folder.mkdir()
    else:
        folder.mkdir(mode=0o700)
    # 새 전용 폴더의 배타적으로 생성한 파일만 qemu-img에 전달한다.
    disk = folder / "disk.qcow2"
    created = {}
    try:
        with new_disk(disk) as handle:
            created[disk] = os.fstat(handle.fileno()).st_ino
            fd = handle.fileno()
            result = subprocess.run(
                [
                    QEMU_IMG,
                    "create",
                    "-f",
                    "qcow2",
                    "-o",
                    "compat=1.1",
                    str(disk) if sys.platform == "win32" else f"/proc/self/fd/{fd}",
                    f"{size}G",
                ],
                pass_fds=() if sys.platform == "win32" else (fd,),
                creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
                capture_output=True,
                timeout=10,
            )
            if result.returncode:
                raise Conflict("qcow2 디스크를 만들지 못했습니다.")
            info.update(machine_id=machine_id, disk_gb=size, inode=file_id(handle))
            check_qcow(handle, info)
            if sys.platform == "linux" and firmware is not None:
                info["firmware"] = create_win11(folder, firmware, created)
            write_json(folder / "machine.json", info)
    except Exception:
        for path, inode in created.items():
            with suppress(OSError):
                if path.lstat().st_ino == inode:
                    path.unlink()
        with suppress(OSError):
            folder.rmdir()
        raise


def check_qcow(handle, info):
    # qemu-img info 등 경로를 따라갈 수 있는 판독기를 먼저 호출하지 않는다.
    # Studio가 생성한 v3 전용. backing offset/size, 외부 데이터 파일(bit 2) 등 금지.
    handle.seek(0)
    header = handle.read(104)
    handle.seek(0)
    if (
        file_id(handle) != info["inode"]
        or len(header) != 104
        or header[:8] != b"QFI\xfb\x00\x00\x00\x03"
        or any(header[8:20])
        or int.from_bytes(header[24:32], "big") != info["disk_gb"] * GIB
        or int.from_bytes(header[72:80], "big") & ~1
    ):
        raise Conflict("전용 qcow2 디스크의 형식 또는 참조 정보가 잘못되었습니다.")


def delete_machine(value):
    machine_id = value["machine_id"]
    folder = machine_dir(machine_id)
    config = machine(machine_id)
    extra = []
    if sys.platform == "linux" and config["guest"] == WIN11:
        extra = win11_files(config)
    if value["confirmed"] is not True or {p.name for p in folder.iterdir()} != {
        "disk.qcow2",
        "machine.json",
        *extra,
    }:
        raise Conflict("삭제 확인과 전용 폴더 내용을 확인하세요.")
    # 재귀 삭제 금지. 두 관리 파일의 소유권·종류·링크는 machine()에서 확인한다.
    for name in extra:
        (folder / name).unlink()
    (folder / "disk.qcow2").unlink()
    (folder / "machine.json").unlink()
    folder.rmdir()


def delete_iso(value, records):
    name = value["name"]
    if value["confirmed"] is not True or name not in images(ISOS):
        raise Conflict("삭제할 ISO를 다시 확인하세요.")
    # Do not silently skip unreadable settings here as the display inventory does.
    if any(r.get("iso") == name for r in records) or any(
        machine(folder.name)["iso"] == name
        for folder in MACHINES.iterdir()
        if not folder.name.startswith(".")
    ):
        raise Conflict("먼저 가상 머신에서 ISO를 분리하세요.")
    (ISOS / name).unlink()


def acceleration_note(caps):
    if not caps["qemu"]:
        return "실행 대상에 qemu-system-x86_64를 설치하세요."
    native = "WHPX" if sys.platform == "win32" else "KVM"
    if caps["accelerator"] == "tcg":
        return f"{native} 대신 TCG로 실행합니다. 속도가 느릴 수 있습니다."
    if not caps["accelerator"]:
        return f"{native}·TCG 및 콘솔 초기화에 실패했습니다. QEMU 설치와 권한을 확인하세요."
    return f"{native} 가속을 사용합니다."


def command(stream, name, **arguments):
    stream.write(json.dumps({"execute": name, "arguments": arguments}).encode() + b"\r\n")
    stream.flush()
    while True:
        reply = json.loads(stream.readline(1 << 20))
        if "event" not in reply:
            if "return" not in reply:
                raise ValueError(f"QMP {name} 실패")
            return reply["return"]


@contextmanager
def monitor(vm_id, folder):
    with connect((folder / "qmp.sock").as_posix()) as conn, conn.makefile("rwb") as stream:
        if "QMP" not in json.loads(stream.readline(1 << 20)):
            raise ValueError("QMP 인사말 오류")
        command(stream, "qmp_capabilities")
        if command(stream, "query-uuid")["UUID"].lower() != vm_id:
            raise ValueError("QMP의 가상 머신 ID가 다릅니다.")
        yield stream


def guest_options(config, accelerator):
    if config and config["guest"] == WIN11:
        if accelerator != "kvm":
            raise Conflict("Windows 11에는 KVM이 필요합니다.")
        return [
            "-machine",
            "q35,smm=on,pflash0=sscode,pflash1=ssvars",
            "-global",
            "driver=cfi.pflash01,property=secure,value=on",
            "-cpu",
            "host",
            "-S",
        ]
    if config and config["guest"] in WINDOWS_GUESTS:
        cpu = {"kvm": "host", "whpx": "Westmere", "tcg": "max"}[accelerator]
        return ["-machine", "q35", "-cpu", cpu]
    return []


def disk_options(config, filename, *, direct=False):
    block = {
        "driver": "qcow2",
        "node-name": "ssdisk",
        "backing": None,
        "file": {"driver": "file", "filename": filename},
    }
    # q35의 ide.0은 ICH9 AHCI의 첫 SATA 포트다.
    controller = "ide-hd,bus=ide.0" if config["guest"] in WINDOWS_GUESTS else "virtio-blk-pci"
    if config["guest"] == WIN11:
        if direct and (config["iso"] or config["boot"] != "disk"):
            raise Conflict("Windows 11 직접 연결에는 ISO 없는 디스크 부팅이 필요합니다.")
        order = 2 if config["boot"] == "iso" else 1
        return [
            "-blockdev",
            json.dumps(block),
            "-device",
            f"{controller},drive=ssdisk,id=system,bootindex={order}",
        ]
    return [
        "-blockdev",
        json.dumps(block),
        "-device",
        f"{controller},drive=ssdisk,id=system" + (",bootindex=1" if direct else ""),
        "-boot",
        "strict=on" if direct else ("order=c,once=d" if config["boot"] == "iso" else "order=cd"),
    ]


def selection_ids(value, key):
    one, many = value.get(key), value.get(key + "s")
    if one is None and many is None:
        return None
    ids = [one] if many is None else many
    limit = 64 if key == "physical_disk_id" else 16
    if (
        (one is not None and many is not None)
        or not isinstance(ids, list)
        or not 1 <= len(ids) <= limit
        or any(
            not isinstance(i, str) or len(i) != 64 or any(c not in "0123456789abcdef" for c in i)
            for i in ids
        )
        or len(ids) != len(set(ids))
    ):
        raise Conflict(f"중복 없이 장치 1~{limit}개를 선택하세요.")
    return ids[0] if len(ids) == 1 else ids


def resolve_physical_disks(selection):
    # Resolve the entire selection from one fresh inventory, including group membership.
    ids = selection if isinstance(selection, list) else [selection]
    inventory = physical_disks()
    choices: dict[str, list] = {}
    for disk in inventory:
        if disk.get("controllers"):
            for c in disk["controllers"]:
                choices.setdefault(c["id"], []).append(disk)
        elif disk["id"] in choices:
            raise Conflict("실제 디스크 식별자가 중복되었습니다.")
        else:
            choices[disk["id"]] = [disk]
    selected: dict[str, dict] = {}
    for token in ids:
        if token not in choices:
            raise Conflict("실제 디스크가 변경되었거나 사용할 수 없습니다. 다시 선택하세요.")
        for disk in choices[token]:
            if disk.get("blocked_reason") is not None:
                raise Conflict("선택한 장치에 연결할 수 없는 디스크가 있습니다.")
            selected[disk["id"]] = disk
    if not 1 <= len(selected) <= 128 or len({d["path"] for d in selected.values()}) != len(
        selected
    ):
        raise Conflict("중복 없이 최대 128개의 블록 디스크를 연결할 수 있습니다.")
    return list(selected.values())


def physical_options(config, filename, index=0):
    # Explicit raw over host_device, as for libvirt's <disk type='block'>.
    # The Windows system disk and installer already use SATA ports 0 and 2.
    suffix = f"-{index + 1}" if index else ""
    block = {
        "driver": "raw",
        "node-name": "ssphysical" + suffix,
        "read-only": False,
        "file": {"driver": "host_device", "filename": filename},
    }
    extra = []
    if config["guest"] in WINDOWS_GUESTS:
        if index < 4:
            bus = f"ide-hd,bus=ide.{(1, 3, 4, 5)[index]}"
        else:
            controller, port = divmod(index - 4, 6)
            if not port:
                extra = ["-device", f"ich9-ahci,id=ssata{controller}"]
            bus = f"ide-hd,bus=ssata{controller}.{port}"
    elif index >= 16:
        if index == 16:
            extra = ["-device", "virtio-scsi-pci,id=ssscsi"]
        bus = f"scsi-hd,bus=ssscsi.0,scsi-id={index - 16},lun=0"
    else:
        bus = "virtio-blk-pci"
    return [
        *([] if index else ["-S"]),
        *extra,
        "-blockdev",
        json.dumps(block),
        "-device",
        f"{bus},drive=ssphysical{suffix},id=physical{suffix},serial=SSD-STUDIO-DATA{suffix}",
    ]


def resume_physical(stream, record):
    # The guest must not run until the *opened* devices have been checked.
    try:
        if command(stream, "query-status")["status"] != "prelaunch":
            raise Conflict("실제 디스크 확인 전 게스트 정지 상태를 확인할 수 없습니다.")
        if mounted_iso(stream, record) != record["iso"]:
            raise Conflict("시작 전 설치 ISO가 바뀌었습니다.")
        if record.get("physical_disk") and sys.platform == "win32":
            selected = record.get("physical_disks", [record["physical_disk"]])
            if resolve_physical_disks([d["id"] for d in selected]) != selected:
                raise Conflict("시작 전 Windows 실제 디스크가 바뀌었습니다.")
        command(stream, "cont")
    except Exception:
        with suppress(OSError, ValueError):
            command(stream, "quit")
        raise


def cd_options(config, filename):
    if config["guest"] == WIN11:
        order = 1 if config["boot"] == "iso" else 2
        return [
            "-drive",
            f"file={filename},if=none,id=ssiso,media=cdrom,format=raw,readonly=on",
            "-device",
            f"ide-cd,bus=ide.2,drive=ssiso,bootindex={order}",
        ]
    port = ",index=2" if config["guest"] in WINDOWS_GUESTS else ""
    return [
        "-drive",
        f"file={filename},if=ide{port},id=ssiso,media=cdrom,format=raw,readonly=on",
    ]


def new_record(image, config, caps):
    vm_id = str(uuid.uuid4())
    return dict(
        caps,
        vm_id=vm_id,
        image=image,
        machine_id=config and config["machine_id"],
        iso=config and config["iso"],
    )


def profile_device(profile):
    # The QOM id binds this specific snapshot to the instance, even after a rename.
    return "ssd-" + profile["id"] + "-" + profile["revision"]


def check_blocks(stream, record, disk_name, iso_name):
    blocks = command(stream, "query-block")
    # Multiple -blockdev frontends can share the empty QMP device name.
    if record.get("nvme_controller") and any(
        not b.get("inserted") or b["device"] == "ssiso" for b in blocks
    ):
        raise ValueError("직접 연결에 추가 블록 장치를 사용할 수 없습니다.")
    nodes = [b["inserted"] for b in blocks if b.get("inserted") and b["device"] != "ssiso"]
    disks = {node.get("node-name"): node for node in nodes}
    physical = record.get("physical_disks") or (
        [record["physical_disk"]] if record.get("physical_disk") else []
    )
    names = ["ssphysical" + (f"-{i + 1}" if i else "") for i in range(len(physical))]
    expected = {"ssdisk", *names}
    if record.get("ssd_profile"):
        expected.add("ssfreeze")
        ssd = disks.get("ssfreeze", {})
        controllers = [b.get("qdev") for b in blocks if b.get("inserted") is ssd]
        if (
            physical
            or controllers != [profile_device(record["ssd_profile"])]
            or record.get("nvme_controller")
            or record.get("win11")
            or ssd.get("drv") != "null-co"
            or ssd.get("ro") is not False
            or ssd.get("image", {}).get("virtual-size") != GIB
        ):
            raise ValueError("동결건조 가상 디스크 구성이 다릅니다.")
    if record.get("win11"):
        expected.update(PFLASH_FDSETS.values())
        for number, name in PFLASH_FDSETS.items():
            readonly = name == "sscode"
            flash = disks.get(name, {})
            if (
                flash.get("file") != f"/dev/fdset/{number}"
                or flash.get("drv") != "raw"
                or flash.get("ro") is not readonly
                or flash.get("backing_file_depth") != 0
                or flash.get("image", {}).get("virtual-size") != record["win11"][name]["size"]
            ):
                raise ValueError("UEFI pflash 구성이 다릅니다.")
        if len([b for b in blocks if b["device"] == "ssiso"]) > 1:
            raise ValueError("추가 CD-ROM을 발견했습니다.")
    if len(nodes) != len(expected) or disks.keys() != expected:
        raise ValueError("실행 중인 디스크 구성이 다릅니다.")
    root = disks["ssdisk"]
    if (
        root.get("node-name") != "ssdisk"
        or root.get("drv") != "qcow2"
        or (
            record.get("win11")
            and record.get("nvme_controller")
            and root.get("image", {}).get("virtual-size") != record["win11"]["disk_size"]
        )
        or root.get("file") != disk_name
        or root.get("ro") is not False
        or root.get("backing_file_depth") != 0
    ):
        raise ValueError("실행 중인 가상 디스크를 확인할 수 없습니다.")
    if physical and (physical[0] != record.get("physical_disk") or record.get("nvme_controller")):
        raise ValueError("실제 디스크 기록이 다릅니다.")
    filenames = record.get(
        "physical_filenames", [record.get("physical_filename")] if physical else []
    )
    if len(filenames) != len(physical) or (
        physical and filenames[0] != record["physical_filename"]
    ):
        raise ValueError("실제 디스크 경로 기록이 다릅니다.")
    for name, disk, filename in zip(names, physical, filenames, strict=True):
        data = disks[name]
        if (
            data.get("drv") != "raw"
            or data.get("file") != filename
            or data.get("ro") is not False
            or data.get("backing_file_depth") != 0
            or data.get("image", {}).get("virtual-size") != disk["size"]
        ):
            raise ValueError("실행 중인 실제 디스크를 확인할 수 없습니다.")
    cd = next((b.get("inserted") for b in blocks if b["device"] == "ssiso"), None)
    if not cd:
        return None
    if (
        cd.get("file") != iso_name
        or cd.get("drv") != "raw"
        or cd.get("ro") is not True
        or not record.get("iso")
    ):
        raise ValueError("실행 중인 광학 드라이브를 확인할 수 없습니다.")
    return record["iso"]


def power(stream, record, value, folder=Path(".")):
    action = value["action"]
    if action in ("force", "reset") and value.get("confirmed") is not True:
        raise Conflict("데이터가 손상될 수 있습니다. 작업을 확인하세요.")
    if action == "eject":
        if not record.get("machine_id"):
            raise Conflict("설치 ISO가 없습니다.")
        config = machine(record["machine_id"])
        if mounted_iso(stream, record):
            try:
                command(stream, "eject", device="ssiso")
            except ValueError as exc:
                raise Conflict("게스트에서 ISO 사용을 해제하거나 종료 후 분리하세요.") from exc
            if mounted_iso(stream, record):
                raise Conflict("게스트가 ISO를 사용 중입니다. 종료 후 분리하세요.")
        save_machine(dict(config, iso=None, boot="disk"), eject=True)
        record["iso"] = None
        write_json(folder / RECORD, record)
    else:
        command(
            stream,
            {"force": "quit", "reset": "system_reset", "shutdown": "system_powerdown"}[action],
        )
    return action == "force"


LEGACY = Path(".")
VERIFY_ERRORS = (Conflict, OSError, TypeError, ValueError, KeyError, AttributeError)


def run_folder(vm_id):
    if str(uuid.UUID(vm_id)) != vm_id:
        raise ValueError("잘못된 실행 UUID입니다.")
    return Path(f"vm-{vm_id}")


def retire(folder):
    # Only after the live lock and QMP have both gone. Never recurse.
    if folder != LEGACY:
        with suppress(OSError):
            for name in (
                "tpm.sock",
                "qmp.sock",
                "vnc.sock",
                "serial.sock",
                "launch.log",
                "live.lock",
                "failure.json",
                "instance.json",
                "pending.json",
                "manager.py",
            ):
                (folder / name).unlink(missing_ok=True)
            folder.rmdir()


def inspect_runs():
    runs = {}
    # glob suppresses directory scan errors, which could hide a live instance.
    folders = sorted(p for p in Path(".").iterdir() if p.name.startswith("vm-"))
    for folder in [LEGACY, *folders]:
        try:
            if folder != LEGACY:
                if run_folder(folder.name[3:]) != folder:
                    raise ValueError("잘못된 실행 경로입니다.")
                check_directory(folder, private=True)
            record = current(folder)
            if record is None:
                if sys.platform == "linux" and folder != LEGACY:
                    recovery = nvme_recovery(folder)
                    if recovery:
                        runs[folder] = recovery
                        continue
                retire(folder)
                continue
            expected = run_folder(record["vm_id"])
            if folder != LEGACY and folder != expected:
                raise ValueError("실행 기록의 UUID가 다릅니다.")
            if record.get("machine_id"):
                machine_dir(record["machine_id"])
            with monitor(record["vm_id"], folder) as stream:
                state = command(stream, "query-status")
                iso = mounted_iso(stream, record)
            note = acceleration_note(record) if "qemu" in record else "이전 버전 임시 VM"
            if not state["running"]:
                note = f"QEMU 상태: {state['status']}. {note}"
            runs[folder] = dict(
                vm_id=record["vm_id"],
                machine_id=record.get("machine_id"),
                image=record.get("image"),
                state="running",
                iso=iso,
                physical_disk=record.get("physical_disk"),
                physical_disks=record.get("physical_disks", []),
                nvme_controllers=record.get("nvme_controllers", []),
                ssd_profile=record.get("ssd_profile"),
                nvme_controller=record.get("nvme_controller"),
                accelerator=record["accelerator"],
                graphics=record.get("graphics", False),
                serial=True,
                legacy=folder == LEGACY,
                message=note,
            )
        except VERIFY_ERRORS as exc:
            # Do not trust machine IDs or disk reservations from unverified metadata.
            runs[folder] = dict(state="unknown", vm_id=None, message=f"{folder}: {exc}"[:512])
    return runs


def status(runs, caps=None, started=None):
    caps = caps or probe()
    data: dict = dict(caps, vm_id=None, image=None, machine_id=None, iso=None)
    if sys.platform == "linux":
        data["windows11"] = win11_support(caps)
    instances = list(runs.values())
    unknown = any(r["state"] == "unknown" for r in instances)
    note = acceleration_note(caps)
    if len(instances) == 1 and not unknown:
        run = instances[0]
        # Only project instance fields. Capabilities at launch can be stale.
        data.update(run)
        note = run["message"]
    if unknown:
        note = "일부 실행 상태가 불명확합니다. 호스트 연결과 실행 기록을 확인하고 다시 조회하세요."
    if unknown and all(r.get("nvme_recovery") for r in instances if r["state"] == "unknown"):
        note = "NVMe 회수 상태를 확인한 후 가상 머신을 변경할 수 있습니다."
    data.update(
        state="unknown" if unknown else "running" if instances else "stopped",
        instances=instances,
        started_vm_id=started,
        host_accelerator=caps["accelerator"],
        host_graphics=caps["graphics"],
        images=images(),
        machines=inventory(),
        isos=images(ISOS),
        free_bytes=free_bytes(),
        message=note,
    )
    return data


def manage(action, value, records):
    if action == "iso_delete":
        delete_iso(value, records)
    elif action == "create":
        save_machine(value, create=True)
    elif action in ("delete", "update"):
        if any(r.get("machine_id") == value["machine_id"] for r in records):
            raise Conflict("실행 중인 가상 머신을 변경하거나 삭제할 수 없습니다.")
        if action == "delete":
            delete_machine(value)
        else:
            save_machine(value)


def start(action, value, runs, disk_id, control_lock=None):
    config = machine(value["machine_id"]) if action == "machine_start" else None
    image = None if config else value
    selection = selection_ids(value, "nvme_controller_id") if config else None
    acceptance = value.get("win11_acceptance") if config else None
    if acceptance is not None and (not selection or not config or config["guest"] != WIN11):
        raise Conflict("Windows 11 직접 연결만 인수를 확인할 수 있습니다.")
    if LEGACY in runs:
        raise Conflict("이전 버전 가상 머신을 먼저 종료하세요.")
    for run in runs.values():
        if (config and run.get("machine_id") == config["machine_id"]) or (
            image and run.get("image") == image
        ):
            raise Conflict("이미 실행 중인 가상 머신입니다. 상태를 다시 조회하세요.")
        if (disk_id or selection) and (run.get("physical_disk") or run.get("nvme_controller")):
            raise Conflict("이 계정에서 이미 실제 디스크를 사용 중입니다.")
    if config and config["guest"] == WIN11:
        if sys.platform != "linux" or disk_id is not None:
            raise Conflict("Windows 11에는 Linux KVM과 가상 디스크만 허용됩니다.")
        native_win11()
    caps = probe()
    if not caps["accelerator"]:
        raise Conflict(acceleration_note(caps))
    selected = caps.copy()
    if config and value.get("ssd_profile_id"):
        if (
            not caps.get("freeze_dry")
            or sys.platform != "linux"
            or config["guest"] == WIN11
            or selection is not None
            or disk_id is not None
            or value.get("confirmed") is not True
        ):
            raise Conflict("SSD 프로파일과 호스트의 QEMU 확장 지원 여부를 확인하세요.")
        if sys.platform == "linux":
            selected = profile_capabilities(caps)
    if config and config["force_tcg"]:
        if not selected["tcg"]:
            raise Conflict("이 VM에서 선택한 TCG를 초기화할 수 없습니다.")
        selected["accelerator"] = "tcg"
    if config and config["guest"] in WINDOWS_GUESTS and not selected["graphics"]:
        raise Conflict("Windows 설치에는 그래픽 콘솔이 필요합니다.")
    firmware = None
    if sys.platform == "linux" and config and config["guest"] == WIN11:
        firmware = check_win11(caps, config, config, starting=True)
    record: dict = new_record(image, config, selected)
    if config and value.get("ssd_profile_id"):
        record["ssd_profile"] = dict(
            id=value["ssd_profile_id"],
            name=value["profile_name"],
            revision=value["ssd_profile_revision"],
        )
        record["profile_bytes"] = value["profile_bytes"]
    if selection is not None:
        if (
            not config
            or config["guest"] not in (WIN10, WIN11)
            or disk_id is not None
            or config["iso"] is not None
            or config["boot"] != "disk"
            or selected["accelerator"] != "kvm"
            or not caps["kvm"]
        ):
            raise Conflict("Windows 10·11, KVM, ISO가 분리된 디스크 부팅이 필요합니다.")
        if sys.platform == "linux" and config["guest"] == WIN11:
            require_win11_assignment(config, acceptance)
            record["win11_acceptance"] = acceptance
        record["nvme_controller_id"] = selection
    folder = run_folder(record["vm_id"])
    if sys.platform == "win32":
        folder.mkdir()
    else:
        folder.mkdir(mode=0o700)
    check_directory(folder, private=True)
    if sys.platform == "linux" and firmware is not None:
        launch_win11(config, selected, folder, record, firmware, control_lock)
    elif sys.platform == "linux" and selection:
        launch_nvme(config, selected, folder, record)
    else:
        launch(image, config, selected, disk_id, folder, record)
    refreshed = inspect_runs()
    if folder not in refreshed:
        raise Conflict("시작한 가상 머신이 종료되었습니다. 상태를 다시 조회하세요.")
    return status(refreshed, caps, refreshed[folder]["vm_id"])


def operate(action, value, runs, control_lock):
    expected = value["vm_id"] if action == "power" else value
    matches = [folder for folder, run in runs.items() if run["vm_id"] == expected]
    if len(matches) != 1:
        raise Conflict("가상 머신이 바뀌었거나 종료되었습니다. 상태를 다시 조회하세요.")
    folder = matches[0]
    record = current(folder)
    if not record or record["vm_id"] != expected:
        raise Conflict("실행이 변경되었습니다. 다시 조회하세요.")
    wait = False
    with monitor(expected, folder) as stream:
        command(stream, "query-status")
        mounted_iso(stream, record)
        if action in ("console", "graphics"):
            if action == "graphics" and not record.get("graphics"):
                raise Conflict("그래픽 콘솔을 사용할 수 없습니다.")
        elif action == "stop":
            if record.get("machine_id"):
                raise Conflict("영구 VM의 강제 종료는 확인이 필요합니다.")
            command(stream, "quit")
        else:
            wait = power(stream, record, value, folder)
    if action in ("console", "graphics"):
        channel = "vnc.sock" if action == "graphics" else "serial.sock"
        with connect((folder / channel).as_posix()) as conn:
            control_lock_file(control_lock, release=True)
            return relay(conn)
    if action == "stop" or wait:
        for _ in range(100):
            if current(folder) is None:
                break
            time.sleep(0.05)
        else:
            raise TimeoutError("가상 머신 종료 대기 시간 초과")
    return status(inspect_runs())


def control(action, value):
    if action == "upload":
        return upload(value)
    disk_id = selection_ids(value, "physical_disk_id") if action == "machine_start" else None
    selection = selection_ids(value, "nvme_controller_id") if action == "machine_start" else None
    if action == "nvme_controllers" or selection is not None:
        if (
            sys.platform != "linux"
            or any(name in os.uname().release.lower() for name in ("microsoft", "wsl"))
            or os.uname().machine != "x86_64"
            or os.geteuid() == 0
        ):
            raise Conflict("일반 계정의 네이티브 Linux에서만 NVMe 직접 연결이 가능합니다.")
        if action == "nvme_controllers":
            return nvme_inventory()
        if disk_id is not None or value.get("confirmed") is not True:
            raise Conflict("선택한 NVMe 컨트롤러의 직접 연결을 확인하세요.")
    if action == "physical_disks" or disk_id is not None:
        if sys.platform == "linux" and any(
            name in os.uname().release.lower() for name in ("microsoft", "wsl")
        ):
            raise Conflict("WSL에서는 실제 디스크를 연결할 수 없습니다.")
        if action == "physical_disks":
            disks = physical_disks()
            if sys.platform == "linux":
                return {"disks": disks, "unmapped_controllers": unmapped_controllers(disks)}
            return {"disks": disks}
        if value.get("confirmed") is not True:
            raise Conflict("실제 디스크에 쓰는 작업을 확인하세요.")
    with runtime_file("control.lock") as control_lock:
        control_lock_file(control_lock)
        runs = inspect_runs()
        if action in ("stop", "power", "console", "graphics"):
            return operate(action, value, runs, control_lock)
        if action == "status" or any(r["state"] == "unknown" for r in runs.values()):
            return status(runs)
        if action in ("start", "machine_start"):
            return start(action, value, runs, disk_id, control_lock)
        manage(action, value, runs.values())
        return status(runs)


def main():
    action, value, wsl = json.loads(base64.b64decode(sys.argv[1]))
    try:
        if sys.platform == "win32":
            if wsl or sys.version_info < (3, 12):
                raise ValueError("Windows Python 3.12 이상이 필요합니다.")
        elif sys.platform != "linux" or (wsl and "wsl2" not in os.uname().release.lower()):
            raise ValueError("Linux 또는 WSL2에서만 실행할 수 있습니다.")
        if action == "machine_start" and value.get("ssd_profile_id"):
            size = value["profile_size"]
            if not 68 <= size <= 12 + 16384 * 60 + 64 * 1024**2:
                raise Conflict("SSD 프로파일 크기가 올바르지 않습니다.")
            data = sys.stdin.buffer.read(size)
            if len(data) != size or hashlib.sha256(data).hexdigest() != value["profile_digest"]:
                raise Conflict("SSD 프로파일 전송이 불완전합니다.")
            value["profile_bytes"] = data
        enter_run_dir()
        result = control(action, value)
    except Conflict as exc:
        result = {"conflict": str(exc)}
    except (OSError, TypeError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        result = {"error": str(exc)}
    if action in ("console", "graphics"):
        if result:
            print(next(iter(result.values())), file=sys.stderr)
            sys.exit(1)
    else:
        print(json.dumps(result))
