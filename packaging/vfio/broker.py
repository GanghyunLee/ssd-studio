"""Linux administrator component. One systemd Accept=yes process per connection.

Never copied into the SSH helper. Install a root-owned copy with python3 -I.
"""

import fcntl
import hashlib
import itertools
import json
import os
import re
import socket
import stat
import struct
import subprocess
import sys
import time
import uuid
from contextlib import ExitStack, contextmanager
from pathlib import Path

PCI = Path("/sys/bus/pci/devices")
SYS = Path("/sys")
PROC = Path("/proc")
DEV = Path("/dev")
STATE = Path("/var/lib/ssd-studio-vfio")
POLICY = Path("/etc/ssd-studio-vfio.json")
FUNCTION = re.compile(r"[\da-f]{4}:[\da-f]{2}:[\da-f]{2}\.[0-7]")
BDF = re.compile(r"[0-9a-f]{4}:[0-9a-f]{2}:[01][0-9a-f]\.0")
VFIO = "vfio-pci"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def read(path):
    return path.read_text().strip()


def driver(p):
    try:
        return (p / "driver").readlink().name
    except FileNotFoundError:
        return ""


def identity(p):
    """Stable across driver changes, invalidated by reboot or PCI re-enumeration."""
    group = (p / "iommu_group").resolve(strict=True)
    require(
        group.name.isdecimal()
        and list((group / "devices").iterdir()) == [group / "devices" / p.name],
        "IOMMU 그룹이 단독이 아닙니다.",
    )
    parent = p.resolve(strict=True).parent
    require(
        FUNCTION.fullmatch(parent.name)
        and read(parent / "class") == "0x060400"
        and [q.name for q in parent.iterdir() if FUNCTION.fullmatch(q.name)] == [p.name],
        "PCI 하위 버스 또는 리셋 범위가 공유됩니다.",
    )
    require(
        BDF.fullmatch(p.name)
        and read(p / "class") == "0x010802"
        and not (p / "physfn").exists()
        and not (p / "sriov_totalvfs").exists()
        and (p / "reset").exists()
        and read(p / "reset_method") == "flr",
        "단독 물리 NVMe와 FLR 전용 리셋이 필요합니다.",
    )
    return dict(
        bdf=p.name,
        vendor=read(p / "vendor"),
        device=read(p / "device"),
        group=group.name,
        inode=p.stat().st_ino,
        bridge=parent.stat().st_ino,
        boot=read(PROC / "sys/kernel/random/boot_id"),
    )


def prerequisites():
    require(
        not any(
            x in read(PROC / "cmdline")
            for x in ("pcie_acs_override", "disable_acs_redir", "iommu=soft")
        ),
        "ACS 또는 IOMMU 우회 설정을 사용할 수 없습니다.",
    )
    for name in (
        "vfio/parameters/enable_unsafe_noiommu_mode",
        "vfio_iommu_type1/parameters/allow_unsafe_interrupts",
        "nvme_core/parameters/multipath",
    ):
        require(
            read(SYS / "module" / name) in ("N", "0"),
            "unsafe 모드 또는 멀티패스 설정을 확인하세요.",
        )
    require(
        (PCI.parent / "drivers" / VFIO).is_dir() and (DEV / "vfio/vfio").is_char_device(),
        "VFIO 모듈이 필요합니다.",
    )


def partition_digest(disk):
    parts = [
        (
            part.name,
            part.stat().st_ino,
            *(read(part / k) for k in ("partition", "dev", "start", "size")),
        )
        for part in sorted(disk.iterdir())
        if (part / "partition").exists()
    ]
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()


def namespaces(p):
    controllers = list((p / "nvme").iterdir())
    require(len(controllers) == 1, "NVMe 컨트롤러를 식별할 수 없습니다.")
    c = controllers[0]
    require(
        re.fullmatch(r"nvme\d+", c.name)
        and read(c / "transport") == "pcie"
        and read(c / "state") == "live",
        "NVMe 상태를 확인하세요.",
    )
    paths = sorted(q for q in c.iterdir() if re.fullmatch(c.name + r"n\d+", q.name))
    require(paths and len(paths) <= 64, "네임스페이스 구성을 확인하세요.")
    rows: list[dict] = [
        dict(
            name=q.name,
            nsid=int(read(q / "nsid")),
            size=512 * int(read(q / "size")),
            seq=int(read(q / "diskseq")),
            partitions=partition_digest(q),
            number=read(q / "dev"),
        )
        for q in paths
    ]
    require(
        all(min(r["size"], r["seq"], r["nsid"]) > 0 for r in rows),
        "네임스페이스 용량을 확인하세요.",
    )
    return c, paths, rows


def processes():
    return (p for p in PROC.iterdir() if p.name.isdigit() and p.name != str(os.getpid()))


def check_processes(numbers, chars):
    roots = False
    for process in processes():
        try:
            mounts = (process / "mountinfo").read_bytes().decode(errors="replace")
            for line in mounts.splitlines():
                fields = line.split()
                number = fields[2]
                require(number not in numbers, "시스템 또는 마운트된 디스크입니다.")
                if process.name == "1" and fields[4] == "/":
                    roots = (SYS / "dev/block" / number).exists()
            descriptors = list((process / "fd").iterdir())
        except FileNotFoundError:
            require(not process.exists(), "프로세스 사용 상태를 확인할 수 없습니다.")
            continue
        for fd in descriptors:
            try:
                info = fd.stat()
            except FileNotFoundError:
                continue
            number = f"{os.major(info.st_rdev)}:{os.minor(info.st_rdev)}"
            require(
                not (
                    (stat.S_ISBLK(info.st_mode) and number in numbers)
                    or (stat.S_ISCHR(info.st_mode) and number in chars)
                ),
                "다른 프로세스가 장치를 사용 중입니다.",
            )
    require(roots, "시스템 디스크를 확인할 수 없습니다.")


def check_storage(c, paths):
    parts = [q for disk in paths for q in disk.iterdir() if (q / "partition").exists()]
    nodes = paths + parts
    require(
        not any(any((q / "holders").iterdir()) for q in nodes),
        "LVM, RAID 또는 다른 장치에서 사용 중입니다.",
    )
    numbers = {read(q / "dev") for q in nodes}
    require(len(numbers) == len(nodes), "하위 장치 구성이 모호합니다.")
    chars = {read(c / "dev")}
    for q in paths:
        generic = DEV / q.name.replace("nvme", "ng")
        if generic.exists():
            dev = generic.stat().st_rdev
            chars.add(f"{os.major(dev)}:{os.minor(dev)}")
    check_processes(numbers, chars)
    swaps = read(PROC / "swaps").splitlines()
    require(swaps[0].startswith("Filename"), "스왑 정보를 확인할 수 없습니다.")
    for line in swaps[1:]:
        name, kind, *_ = line.split()
        if kind == "partition":
            dev = Path(name).stat().st_rdev
            require(f"{os.major(dev)}:{os.minor(dev)}" not in numbers, "스왑 장치입니다.")
    rows = json.loads(
        subprocess.check_output(
            [
                "/usr/bin/lsblk",
                "-Jlo",
                "MAJ:MIN,TYPE,PARTTYPE,PARTFLAGS,FSTYPE,UUID,PARTUUID,LABEL,PARTLABEL",
                *[str(DEV / q.name) for q in paths],
            ],
            timeout=4,
        )
    )["blockdevices"]
    require({r["maj:min"] for r in rows} == numbers, "블록 계층이 일치하지 않습니다.")
    fstab = Path("/etc/fstab").read_text()
    for row in rows:
        require(
            row["type"] in ("disk", "part")
            and row["fstype"] in (None, "ntfs", "exfat")
            and (
                row["type"] == "disk"
                or (
                    row["parttype"] == "ebd0a0a2-b9e5-4433-87c0-68b6b72699c7"
                    and not int(row["partflags"] or "0", 16)
                )
            ),
            "부팅, 복합 또는 미지원 파티션입니다.",
        )
        for key in ("uuid", "partuuid", "label", "partlabel"):
            require(not row[key] or row[key] not in fstab, "fstab에 등록된 장치입니다.")
    for line in fstab.splitlines():
        if line.lstrip().startswith("/dev/"):
            dev = Path(line.split()[0]).stat().st_rdev
            require(f"{os.major(dev)}:{os.minor(dev)}" not in numbers, "fstab 등록 장치입니다.")


def inspect_device(p, policy):
    row = dict(
        bdf=p.name,
        vendor=read(p / "vendor"),
        device=read(p / "device"),
        model="",
        serial="",
        namespaces=[],
        driver=driver(p),
        group="",
        blocked_reason=None,
    )
    try:
        if (p / "iommu_group").exists():
            row["group"] = (p / "iommu_group").resolve(strict=True).name
        require(
            row["driver"] == "nvme", "기존 nvme 드라이버가 필요합니다. 사전 VFIO 연결은 제외합니다."
        )
        c, paths, rows = namespaces(p)
        row.update(
            controller="/dev/" + c.name,
            model=read(c / "model"),
            serial=read(c / "serial"),
            namespaces=rows,
        )
        row.update(subsysnqn=read(c / "subsysnqn"), cntlid=int(read(c / "cntlid")))
        require(row["subsysnqn"], "NVMe 서브시스템을 확인할 수 없습니다.")
        require(row["group"], "IOMMU 그룹이 없습니다.")
        row.update(identity(p))
        prerequisites()
        row["override"] = read(p / "driver_override")
        require(row["override"] in ("(null)", "", "nvme"), "드라이버 지정 상태를 확인하세요.")
        spec: dict = {k: row[k] for k in ("bdf", "vendor", "device", "serial", "model")}
        spec["namespaces"] = {str(n["nsid"]): n["size"] for n in rows}
        require(
            row["serial"]
            and row["model"]
            and len(spec["namespaces"]) == len(rows)
            and spec in policy["devices"],
            "관리자가 승인한 전용 장치 구성이 아닙니다.",
        )
        check_storage(c, paths)
    except (ValueError, OSError, KeyError, IndexError, subprocess.SubprocessError) as exc:
        row["blocked_reason"] = str(exc) or "점유 상태를 확인할 수 없습니다."
    row["id"] = hashlib.sha256(
        json.dumps([policy["uid"], row], sort_keys=True).encode()
    ).hexdigest()
    return row


def check_subsystems(rows):
    # Also account for unapproved or non-PCI peers outside the selectable inventory.
    selected = {r["controller"] for r in rows}
    nqns = {r["subsysnqn"] for r in rows}
    peers = {
        "/dev/" + c.name
        for c in (SYS / "class/nvme").iterdir()
        if re.fullmatch(r"nvme\d+", c.name) and read(c / "subsysnqn") in nqns
    }
    require(peers == selected, "같은 NVMe 서브시스템의 모든 컨트롤러를 함께 선택하세요.")


def inventory(policy):
    return [
        inspect_device(p, policy) for p in sorted(PCI.iterdir()) if read(p / "class") == "0x010802"
    ]


def journal(lock, record, step, error=""):
    record.update(step=step, error=error)
    tmp = STATE / "stage"
    with tmp.open("w") as f:
        json.dump(record, f)
        f.flush()
        os.fsync(f.fileno())
    tmp.replace(STATE / "active.json")
    os.fsync(lock)


@contextmanager
def pinned(row):
    # Keep a reference to this PCI object across unbind, guest use and restoration.
    # Removal of its sysfs directory must not silently retarget later writes.
    p = PCI / row["bdf"]
    fd = os.open(p, os.O_PATH | os.O_DIRECTORY)
    try:
        require(os.fstat(fd).st_ino == row["inode"], "PCI 객체가 변경되었습니다.")
        yield
    finally:
        os.close(fd)


def same(p, row):
    require(
        all(row[k] == v for k, v in identity(p).items()), "PCI 신원 또는 그룹이 변경되었습니다."
    )


def current_device(record):
    # Legacy single-device journals store the controller and intents at top level.
    return record["devices"][record["index"]] if "devices" in record else record


def change(lock, record, step, expected, relative, value):
    row = current_device(record)["controller"]
    p = PCI / row["bdf"]
    same(p, row)
    require(driver(p) == expected, "드라이버 소유권을 확인할 수 없습니다.")
    if step in ("override", "unbind", "bind"):
        current_device(record).setdefault("intents", []).append(step)
    journal(lock, record, step)
    same(p, row)
    require(driver(p) == expected, "전환 중 드라이버 변경")
    expected_override = VFIO if step in ("unbind", "bind", "release", "clear") else row["override"]
    require(read(p / "driver_override") == expected_override, "전환 중 driver_override 변경")
    if step == "unbind":
        c, paths, rows = namespaces(p)
        require(
            rows == row["namespaces"]
            and read(c / "serial") == row["serial"]
            and read(c / "model") == row["model"]
            and read(c / "subsysnqn") == row["subsysnqn"]
            and int(read(c / "cntlid")) == row["cntlid"],
            "분리 전 장치 신원 변경",
        )
        check_storage(c, paths)
        prerequisites()
        same(p, row)
        require(namespaces(p)[2] == rows, "분리 직전 네임스페이스 또는 파티션 변경")
    (p / relative).write_text(value + "\n")


def bind(lock, record):
    row = current_device(record)["controller"]
    p = PCI / row["bdf"]
    _, paths, rows = namespaces(p)
    require(rows == row["namespaces"], "네임스페이스가 변경되었습니다.")
    with ExitStack() as stack:
        for q, item in zip(paths, rows, strict=True):
            fd = os.open(DEV / q.name, os.O_RDONLY | os.O_EXCL | os.O_NOFOLLOW)
            stack.callback(os.close, fd)
            info = os.fstat(fd)
            require(
                stat.S_ISBLK(info.st_mode)
                and f"{os.major(info.st_rdev)}:{os.minor(info.st_rdev)}" == item["number"]
                and struct.unpack("Q", fcntl.ioctl(fd, 0x80081280, bytes(8)))[0] == item["seq"],
                "블록 장치가 변경되었습니다.",
            )
        require(read(p / "driver_override") == row["override"], "driver_override 변경")
        change(lock, record, "override", "nvme", "driver_override", VFIO)
        # Do not hold open namespace fds across nvme_remove.
    change(lock, record, "unbind", "nvme", "driver/unbind", p.name)
    change(lock, record, "bind", "", PCI.parent / "drivers/vfio-pci/bind", p.name)
    same(p, row)
    require(driver(p) == VFIO, "VFIO 연결 실패")
    for _ in range(50):
        if (DEV / "vfio" / row["group"]).is_char_device():
            break
        time.sleep(0.05)
    else:
        raise ValueError("VFIO 그룹 장치가 없습니다.")
    if "devices" not in record:
        journal(lock, record, "leased")


def released(record):
    # Check the exact -uuid argument even after a broker crash and during QEMU teardown.
    for process in processes():
        try:
            args = (process / "cmdline").read_bytes().split(b"\0")
        except FileNotFoundError:
            continue
        if any(
            a == b"-uuid" and b == record["vm_id"].encode() for a, b in itertools.pairwise(args)
        ):
            return False
    return True


def restore_device(lock, record):
    row = current_device(record)["controller"]
    p = PCI / row["bdf"]
    same(p, row)
    override = read(p / "driver_override")
    require(override in (VFIO, row["override"]), "driver_override 소유권 불명")
    intents = current_device(record).get("intents", [])
    require(override != VFIO or "override" in intents, "외부 driver_override 변경")
    require(driver(p) or "unbind" in intents, "외부 드라이버 분리")
    if driver(p) == VFIO:
        require("bind" in intents, "외부 VFIO 연결")
        require(override == VFIO, "VFIO 소유권 불명")
        # Legacy VFIO group is single-open. Also reject a live container.
        with (DEV / "vfio" / row["group"]).open("rb+", buffering=0) as group:
            _, flags = struct.unpack("II", fcntl.ioctl(group, 0x3B67, struct.pack("II", 8, 0)))
            require(flags == 1, "VFIO 그룹 해제를 확인할 수 없습니다.")
        change(lock, record, "release", VFIO, "driver/unbind", p.name)
    original = row["driver"]
    if override == VFIO:
        require(driver(p) in ("", original), "예상하지 않은 드라이버입니다.")
        change(
            lock,
            record,
            "clear",
            driver(p),
            "driver_override",
            "" if row["override"] == "(null)" else row["override"],
        )
    if not driver(p):
        change(lock, record, "reattach", "", PCI.parent / "drivers/nvme/bind", p.name)
    same(p, row)
    require(
        driver(p) == original and read(p / "driver_override") == row["override"],
        "원래 드라이버 복원 실패",
    )
    for _ in range(60):
        try:
            c, _, rows = namespaces(p)
            if (
                read(c / "serial") == row["serial"]
                and read(c / "model") == row["model"]
                and (
                    "subsysnqn" not in row
                    or (
                        read(c / "subsysnqn") == row["subsysnqn"]
                        and int(read(c / "cntlid")) == row["cntlid"]
                    )
                )
                and sorted((n["nsid"], n["size"]) for n in rows)
                == sorted((n["nsid"], n["size"]) for n in row["namespaces"])
            ):
                break
        except (OSError, ValueError):
            pass
        time.sleep(0.1)
    else:
        raise ValueError("복원 후 NVMe 신원·네임스페이스 확인 실패")


def restore(lock, record):
    try:
        journal(lock, record, "restoring")
        for _ in range(50):
            if released(record):
                break
            time.sleep(0.1)
        else:
            raise ValueError("QEMU 종료를 확인할 수 없습니다.")
        if "devices" in record:
            errors = []
            for index in reversed(range(len(record["devices"]))):
                device = record["devices"][index]
                if not device.get("intents") or device.get("restored"):
                    continue
                record["index"] = index
                try:
                    restore_device(lock, record)
                    device["restored"] = True
                    journal(lock, record, "restoring")
                except Exception as exc:
                    errors.append(f"{device['controller']['bdf']} {exc}")
            require(not errors, ", ".join(errors))
        else:
            restore_device(lock, record)
        (STATE / "active.json").unlink()
        os.fsync(lock)
    except Exception as exc:
        journal(lock, record, "failed", str(exc))
        raise


def send(conn, **data):
    conn.sendall(json.dumps(data).encode() + b"\n")


def exclusive(lock):
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    return True


def handle(conn, lock, policy):
    pid, uid, _ = struct.unpack("3i", conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
    require(uid == policy["uid"] and uid > 0, "VFIO 접근 권한이 없습니다.")
    conn.settimeout(10)
    with conn.makefile("rb") as stream:
        req = json.loads(stream.readline(2048))
    active = STATE / "active.json"
    if req["action"] == "list":
        rows = inventory(policy)
        if active.exists():
            for row in rows:
                row["blocked_reason"] = "호스트에 미회수 NVMe 실행이 있습니다."
        send(conn, controllers=rows, partitions_checked=True, multi=True)
        return
    vm_id = req["vm_id"]
    require(str(uuid.UUID(vm_id)) == vm_id, "실행 UUID 오류")
    if req["action"] in ("claim", "verify"):
        ids = req.get("ids", [req.get("id")])
        require(
            isinstance(ids, list)
            and 1 <= len(ids) <= 16
            and all(isinstance(i, str) and re.fullmatch("[0-9a-f]{64}", i) for i in ids)
            and len(set(ids)) == len(ids)
            and not ("ids" in req and "id" in req),
            "NVMe 선택 오류",
        )
    else:
        ids = []
    if req["action"] == "verify":
        record = json.loads(read(active))
        rows = [d["controller"] for d in record.get("devices", [record])]
        require(
            record["step"] == "leased"
            and not exclusive(lock)
            and record["uid"] == uid
            and record["vm_id"] == vm_id
            and record["machine_id"] == req["machine_id"]
            and [r["id"] for r in rows] == ids,
            "NVMe 실행 임대가 일치하지 않습니다.",
        )
        prerequisites()
        for row in rows:
            p = PCI / row["bdf"]
            same(p, row)
            require(
                driver(p) == VFIO and read(p / "driver_override") == VFIO,
                "VFIO 바인딩이 변경되었습니다.",
            )
        send(
            conn,
            verified=True,
            **({"controllers": rows} if "ids" in req else {"controller": rows[0]}),
        )
        return
    if req["action"] == "status":
        try:
            record = json.loads(read(active))
        except FileNotFoundError:
            record = None
        if not record or record["vm_id"] != vm_id:
            send(conn, state="released")
        elif record["error"] or exclusive(lock):
            send(
                conn,
                state="failed",
                message=record["error"] or "회수 서비스 중단. 관리자 확인 필요",
            )
        else:
            send(conn, state="restoring", message="QEMU 종료 및 호스트 드라이버 복구 확인 중")
        return
    require(
        req["action"] == "claim" and str(uuid.UUID(req["machine_id"])) == req["machine_id"],
        "잘못된 VFIO 요청입니다.",
    )
    require(exclusive(lock) and not active.exists(), "다른 실행이 사용 중이거나 복구가 필요합니다.")
    matches = [r for r in inventory(policy) if r["id"] in ids and not r["blocked_reason"]]
    by_id = {r["id"]: r for r in matches}
    require(
        len(matches) == len(by_id) == len(ids),
        "장치 신원 또는 사용 상태가 변경되었습니다. 다시 조회하세요.",
    )
    rows = [by_id[i] for i in ids]
    require(len({r["group"] for r in rows}) == len(rows), "IOMMU 그룹 중복")
    record: dict = dict(launcher=pid, uid=uid, vm_id=vm_id, machine_id=req["machine_id"])
    if "ids" in req:
        record.update(devices=[dict(controller=row) for row in rows], index=0)
    else:
        record["controller"] = rows[0]
    with ExitStack() as stack:
        for row in rows:
            stack.enter_context(pinned(row))
            require(inspect_device(PCI / row["bdf"], policy) == row, "시작 직전 장치 변경")
        check_subsystems(rows)
        journal(lock, record, "prepared")
        try:
            for index in range(len(rows)):
                record["index"] = index
                bind(lock, record)
            if "ids" in req:
                journal(lock, record, "leased")
                send(conn, controllers=rows)
            else:
                send(conn, controller=rows[0])
            conn.settimeout(None)
            while conn.recv(1024):
                pass
        finally:
            restore(lock, record)


def main():
    os.umask(0o077)
    lock = os.open(STATE, os.O_DIRECTORY | os.O_NOFOLLOW)
    info = os.fstat(lock)
    require(info.st_uid == 0 and not info.st_mode & 0o022, "관리자 전용 저장소가 필요합니다.")
    if sys.argv[1:] == ["recover"]:
        require(exclusive(lock), "실행 중입니다.")
        record = json.loads(read(STATE / "active.json"))
        require(not (PROC / str(record["launcher"])).exists(), "시작 프로세스 확인 필요")
        with ExitStack() as stack:
            for device in record.get("devices", [record]):
                if not device.get("restored") and (
                    "devices" not in record or device.get("intents")
                ):
                    stack.enter_context(pinned(device["controller"]))
            restore(lock, record)
        return
    with socket.socket(fileno=0) as conn:
        try:
            handle(conn, lock, json.loads(read(POLICY)))
        except Exception as exc:
            send(conn, error=str(exc)[:500])


if __name__ == "__main__":
    main()
