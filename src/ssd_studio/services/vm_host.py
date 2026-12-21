"""Linux 호스트에서 python3 -I -c로 실행할 독립 모듈. 표준 라이브러리만 사용한다."""

from __future__ import annotations

import base64
import fcntl
import hashlib
import json
import os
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

assert sys.platform != "win32"  # 이 모듈의 소스는 Linux에서만 실행한다.

QEMU = "qemu-system-x86_64"
BASE = ["-no-user-config", "-nodefaults", "-display", "none", "-monitor", "none", "-nic", "none"]
IMAGES = Path("../images")
MACHINES = Path("../machines")
ISOS = Path("../iso")
GIB = 1024**3
RECORD = Path("instance.json")


class Conflict(Exception):
    pass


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


@contextmanager
def runtime_file(name):
    path = Path(name)
    with suppress(FileExistsError):
        path.touch(mode=0o600, exist_ok=False)
    with checked_file(path, writable=True) as handle:
        yield handle


def read_json(path):
    with checked_file(path) as handle:
        data = json.loads(handle.read(16384))
        if not isinstance(data, dict):
            raise ValueError("가상 머신 설정 형식이 잘못되었습니다.")
        return data


def write_json(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        try:
            tmp.write(json.dumps(data).encode())
            tmp.flush()
            os.fsync(tmp.fileno())
            os.replace(tmp.name, path)
        finally:
            Path(tmp.name).unlink(missing_ok=True)


def valid_filename(name):
    return (
        isinstance(name, str)
        and name.isprintable()
        and "/" not in name
        and "\\" not in name
        and len(name.encode()) <= 255
    )


def iso_name(name):
    return valid_filename(name) and not name.startswith(".") and name.lower().endswith(".iso")


def images(folder=IMAGES):
    result = []
    for path in folder.iterdir():
        if folder == ISOS:
            if not iso_name(path.name):
                continue
        elif not valid_filename(path.name) or path.suffix not in (".raw", ".img"):
            continue
        info = path.lstat()
        if owned(info) and info.st_size >= 512:
            result.append(path.name)
    return sorted(result)


def media(name, folder):
    if name not in images(folder):
        raise Conflict("전용 폴더의 이미지를 다시 선택하세요.")
    return checked_file(folder / name, minimum=512)


def free_bytes():
    return shutil.disk_usage(MACHINES).free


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
    return {"name": name, "sha256": digest.hexdigest()}


def machine_dir(machine_id):
    if not isinstance(machine_id, str) or str(uuid.UUID(machine_id)) != machine_id:
        raise Conflict("올바른 가상 머신 ID가 필요합니다.")
    return MACHINES / machine_id


def settings(value):
    name, iso, boot = value["name"], value["iso"], value["boot"]
    memory, cpus = value["memory_mb"], value["cpus"]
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
    ):
        raise Conflict("가상 머신 설정을 확인하세요.")
    return {"name": name.strip(), "iso": iso, "boot": boot, "memory_mb": memory, "cpus": cpus}


def machine(machine_id):
    folder = machine_dir(machine_id)
    check_directory(folder, private=True)
    info = read_json(folder / "machine.json")
    disk = (folder / "disk.qcow2").lstat()
    if (
        info["machine_id"] != machine_id
        or type(info["disk_gb"]) is not int
        or not 1 <= info["disk_gb"] <= 2048
        or not owned(disk)
        or disk.st_ino != info["inode"]
    ):
        raise Conflict("가상 머신 설정 또는 전용 디스크가 변경되었습니다.")
    return dict(settings(info), machine_id=machine_id, disk_gb=info["disk_gb"], inode=disk.st_ino)


def inventory():
    result = []
    for folder in MACHINES.iterdir():
        try:
            if not folder.name.startswith("."):
                item = machine(folder.name)
                del item["inode"]
                result.append(item)
        except (OSError, ValueError, TypeError, KeyError, Conflict):
            # 손상된 디렉터리 하나 때문에 다른 VM의 제어까지 막지 않는다.
            continue
    return sorted(result, key=lambda m: (m["name"], m["machine_id"]))


def save_machine(value, create=False):
    info = settings(value)
    if info["iso"] and info["iso"] not in images(ISOS):
        raise Conflict("설치 ISO를 다시 선택하세요.")
    if not create:
        folder = machine_dir(value["machine_id"])
        write_json(folder / "machine.json", {**machine(value["machine_id"]), **info})
        return
    size = value["disk_gb"]
    if not info["iso"] or type(size) is not int or not 1 <= size <= 2048:
        raise Conflict("설치 ISO와 디스크 용량을 확인하세요.")
    if not shutil.which("qemu-img"):
        raise Conflict("실행 대상에 qemu-img를 설치하세요.")
    if size * GIB > free_bytes():
        raise Conflict("디스크 용량보다 호스트의 여유 공간이 작습니다.")
    machine_id = str(uuid.uuid4())
    folder = machine_dir(machine_id)
    folder.mkdir(mode=0o700)
    # 새 전용 폴더의 배타적으로 생성한 파일만 qemu-img에 전달한다.
    disk = folder / "disk.qcow2"
    try:
        with disk.open("xb+") as handle:
            fd = handle.fileno()
            result = subprocess.run(
                [
                    "qemu-img",
                    "create",
                    "-f",
                    "qcow2",
                    "-o",
                    "compat=1.1",
                    f"/proc/self/fd/{fd}",
                    f"{size}G",
                ],
                pass_fds=(fd,),
                capture_output=True,
                timeout=10,
            )
            if result.returncode:
                raise Conflict("qcow2 디스크를 만들지 못했습니다.")
            info.update(machine_id=machine_id, disk_gb=size, inode=os.fstat(fd).st_ino)
            check_qcow(handle, info)
            write_json(folder / "machine.json", info)
    except Exception:
        disk.unlink(missing_ok=True)
        folder.rmdir()
        raise


def check_qcow(handle, info):
    # qemu-img info 등 경로를 따라갈 수 있는 판독기를 먼저 호출하지 않는다.
    # Studio가 생성한 v3 전용. backing offset/size, 외부 데이터 파일(bit 2) 등 금지.
    header = os.pread(handle.fileno(), 104, 0)
    if (
        os.fstat(handle.fileno()).st_ino != info["inode"]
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
    machine(machine_id)
    if value["confirmed"] is not True or {p.name for p in folder.iterdir()} != {
        "disk.qcow2",
        "machine.json",
    }:
        raise Conflict("삭제 확인과 전용 폴더 내용을 확인하세요.")
    # 재귀 삭제 금지. 두 관리 파일의 소유권·종류·링크는 machine()에서 확인한다.
    (folder / "disk.qcow2").unlink()
    (folder / "machine.json").unlink()
    folder.rmdir()


def delete_iso(value, record):
    name = value["name"]
    if value["confirmed"] is not True or name not in images(ISOS):
        raise Conflict("삭제할 ISO를 다시 확인하세요.")
    if (record and record.get("iso") == name) or any(m["iso"] == name for m in inventory()):
        raise Conflict("먼저 가상 머신에서 ISO를 분리하세요.")
    (ISOS / name).unlink()


def available(*args):
    # -accel help에는 장치 접근 권한이 없는 KVM도 나온다. 실제 초기화를 확인한다.
    try:
        result = subprocess.run(
            [QEMU, *BASE, *args, "-S", "-qmp", "stdio"],
            input=b'{"execute":"qmp_capabilities"}\n{"execute":"quit"}\n',
            capture_output=True,
            timeout=4,
        )
        return result.returncode == 0 and b'"return"' in result.stdout
    except subprocess.TimeoutExpired:
        return False


def probe():
    installed = bool(shutil.which(QEMU))
    kvm = installed and available("-machine", "none", "-accel", "kvm")
    tcg = installed and available("-machine", "none", "-accel", "tcg")
    accel = "kvm" if kvm else "tcg" if tcg else None
    version = None
    graphics = False
    if installed:
        result = subprocess.run([QEMU, "--version"], capture_output=True, timeout=3)
        version = result.stdout.decode(errors="replace").partition("\n")[0][:160]
    if accel:
        with tempfile.TemporaryDirectory(dir=".") as tmp:
            # Unix 소켓 길이 제한을 피하도록 실제 실행과 마찬가지로 상대 경로를 사용한다.
            graphics = available(
                "-accel", accel, "-vga", "std", "-vnc", f"unix:{Path(tmp).name}/probe"
            )
    return {
        "qemu": installed,
        "qemu_version": version,
        "qemu_img": bool(shutil.which("qemu-img")),
        "accelerator": accel,
        "kvm": kvm,
        "tcg": tcg,
        "graphics": graphics,
    }


def acceleration_note(caps):
    if not caps["qemu"]:
        return f"{QEMU}를 실행 대상에 설치하세요."
    if caps["accelerator"] == "tcg":
        return "KVM을 사용할 수 없어 TCG로 실행합니다. 속도가 느릴 수 있습니다."
    if not caps["accelerator"]:
        return "KVM과 TCG를 초기화할 수 없습니다. QEMU 설치와 권한을 확인하세요."
    return "KVM 가속을 사용합니다."


def command(stream, name, **arguments):
    stream.write(json.dumps({"execute": name, "arguments": arguments}).encode() + b"\r\n")
    stream.flush()
    while True:
        reply = json.loads(stream.readline(65536))
        if "event" not in reply:
            if "return" not in reply:
                raise ValueError(f"QMP {name} 실패")
            return reply["return"]


@contextmanager
def monitor(vm_id):
    with socket.socket(socket.AF_UNIX) as conn:
        conn.settimeout(2)
        conn.connect("qmp.sock")
        with conn.makefile("rwb") as stream:
            if "QMP" not in json.loads(stream.readline(65536)):
                raise ValueError("QMP 인사말 오류")
            command(stream, "qmp_capabilities")
            if command(stream, "query-uuid")["UUID"].lower() != vm_id:
                raise ValueError("QMP의 가상 머신 ID가 다릅니다.")
            yield stream


def current():
    # VM 프로세스가 상속한 잠금은 SSH와 요청 수명에 무관하며 비정상 종료 시에도 풀린다.
    with runtime_file("live.lock") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            record = read_json(RECORD)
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
            conn.connect("qmp.sock")
        except (ConnectionRefusedError, FileNotFoundError):
            return None
        raise ValueError("잠금이 없는 QMP 연결을 발견했습니다.")


def drives(stack, image, config):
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
    block = {
        "driver": "qcow2",
        "node-name": "ssdisk",
        "backing": None,
        "file": {"driver": "file", "filename": "/dev/fdset/1"},
    }
    args = [
        "-add-fd",
        f"fd={fd},set=1,opaque={config['machine_id']}",
        "-blockdev",
        json.dumps(block),
        "-device",
        "virtio-blk-pci,drive=ssdisk,id=system",
        "-boot",
        "order=c,once=d" if config["boot"] == "iso" else "order=cd",
    ]
    fds = [fd]
    if config["iso"]:
        cd = stack.enter_context(media(config["iso"], ISOS))
        fds.append(cd.fileno())
        args.extend(
            [
                "-add-fd",
                f"fd={cd.fileno()},set=3,opaque={hashlib.sha256(config['iso'].encode()).hexdigest()}",
                "-drive",
                "file=/dev/fdset/3,if=ide,id=ssiso,media=cdrom,format=raw,readonly=on",
            ]
        )
    return fds, args


def launch(image, config, caps):
    vm_id = str(uuid.uuid4())
    record = dict(
        caps,
        vm_id=vm_id,
        image=image,
        machine_id=config and config["machine_id"],
        iso=config and config["iso"],
    )
    with ExitStack() as stack:
        fds, args = drives(stack, image, config)
        lock = stack.enter_context(runtime_file("live.lock"))
        log = stack.enter_context(runtime_file("launch.log"))
        log.truncate(0)
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        write_json(RECORD, record)
        if caps["graphics"]:
            args.extend(["-vga", "std", "-vnc", "unix:vnc.sock"])
        # 새 세션과 상속된 잠금은 SSH 단절과 ExecService의 프로세스 그룹 정리를 견딘다.
        proc = subprocess.Popen(
            [
                QEMU,
                *BASE,
                "-accel",
                caps["accelerator"],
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
                "unix:qmp.sock,server=on,wait=off",
                "-serial",
                "unix:serial.sock,server=on,wait=off",
            ],
            pass_fds=(*fds, lock.fileno()),
            start_new_session=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=log,
        )
    for _ in range(100):
        if proc.poll() is not None:
            with checked_file(Path("launch.log")) as output:
                detail = output.read(512).decode(errors="replace")
            raise Conflict(f"QEMU가 종료되었습니다. {detail}")
        try:
            with monitor(vm_id) as stream:
                command(stream, "query-status")
                return record
        except (FileNotFoundError, ConnectionRefusedError):
            time.sleep(0.05)
    raise TimeoutError("QMP 시작 대기 시간 초과")


def mounted_iso(stream, record):
    # UUID는 실행을 식별한다. fdset 태그로 영구 VM과 미디어도 실행 기록에 대조한다.
    tags = {
        item["fdset-id"]: fd.get("opaque")
        for item in command(stream, "query-fdsets")
        for fd in item["fds"]
    }
    if tags.get(1) != record.get("machine_id"):
        raise ValueError("실행 중인 디스크의 가상 머신 ID가 다릅니다.")
    if not record.get("machine_id"):
        return None
    blocks = command(stream, "query-block")
    devices = {b["device"]: b.get("inserted", {}) for b in blocks}
    root = devices.get("", {})
    if (
        root.get("node-name") != "ssdisk"
        or root.get("drv") != "qcow2"
        or root.get("file") != "/dev/fdset/1"
        or root.get("ro") is not False
        or root.get("backing_file_depth") != 0
    ):
        raise ValueError("실행 중인 가상 디스크를 확인할 수 없습니다.")
    cd = devices.get("ssiso")
    if not cd:
        return None
    if (
        cd.get("file") != "/dev/fdset/3"
        or cd.get("drv") != "raw"
        or cd.get("ro") is not True
        or not record.get("iso")
        or tags.get(3) != hashlib.sha256(record["iso"].encode()).hexdigest()
    ):
        raise ValueError("실행 중인 광학 드라이브를 확인할 수 없습니다.")
    return record["iso"]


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


def power(stream, record, value):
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
        save_machine(dict(config, iso=None, boot="disk"))
        record["iso"] = None
        write_json(RECORD, record)
    else:
        command(
            stream,
            {"force": "quit", "reset": "system_reset", "shutdown": "system_powerdown"}[action],
        )
    return action == "force"


def status(record, state=None):
    if record:
        # 이전 버전이 시작한 raw VM에는 실행 UUID와 이미지, 가속기만 기록되어 있다.
        data = dict(record)
        if "qemu" not in data:
            data = {**probe(), **data, "qemu": True, "graphics": False}
        note = acceleration_note(data)
        if not state["running"]:
            note = f"QEMU 상태: {state['status']}. {note}"
    else:
        data = dict(probe(), vm_id=None, image=None, machine_id=None, iso=None)
        note = acceleration_note(data)
    return dict(
        data,
        state="running" if record else "stopped",
        images=images(),
        machines=inventory(),
        isos=images(ISOS),
        free_bytes=free_bytes(),
        message=note,
    )


def manage(action, value, record):
    if action == "iso_delete":
        delete_iso(value, record)
    elif action == "create":
        save_machine(value, create=True)
    elif action in ("delete", "update"):
        if record and record.get("machine_id") == value["machine_id"]:
            raise Conflict("실행 중인 가상 머신을 변경하거나 삭제할 수 없습니다.")
        if action == "delete":
            delete_machine(value)
        else:
            save_machine(value)


def control(action, value):
    if action == "upload":
        return upload(value)
    with runtime_file("control.lock") as control_lock:
        fcntl.flock(control_lock, fcntl.LOCK_EX)
        record = current()
        if action in ("start", "machine_start"):
            if record:
                raise Conflict("이 계정에 실행 중인 가상 머신이 있습니다. 상태를 다시 조회하세요.")
            caps = probe()
            if not caps["accelerator"]:
                raise Conflict(acceleration_note(caps))
            config = machine(value["machine_id"]) if action == "machine_start" else None
            record = launch(None if config else value, config, caps)
        elif action in ("stop", "power", "console", "graphics"):
            expected = value["vm_id"] if action == "power" else value
            if not record or record["vm_id"] != expected:
                raise Conflict("가상 머신이 바뀌었거나 종료되었습니다. 상태를 다시 조회하세요.")
        if not record:
            manage(action, value, None)
            return status(None)
        with monitor(record["vm_id"]) as stream:
            state = command(stream, "query-status")
            iso = mounted_iso(stream, record)
            if action in ("console", "graphics"):
                if action == "graphics" and not record.get("graphics"):
                    raise Conflict("그래픽 콘솔을 사용할 수 없습니다.")
            elif action == "stop":
                if record.get("machine_id"):
                    raise Conflict("영구 VM의 강제 종료는 확인이 필요합니다.")
                command(stream, "quit")
            elif action == "power":
                if not power(stream, record, value):
                    return status(
                        dict(record, iso=None if value["action"] == "eject" else iso), state
                    )
            else:
                manage(action, value, record)
                return status(dict(record, iso=iso), state)
        if action in ("console", "graphics"):
            with socket.socket(socket.AF_UNIX) as conn:
                conn.connect("vnc.sock" if action == "graphics" else "serial.sock")
                fcntl.flock(control_lock, fcntl.LOCK_UN)
                return relay(conn)
        for _ in range(100):
            if current() is None:
                return status(None)
            time.sleep(0.05)
        raise TimeoutError("가상 머신 종료 대기 시간 초과")


def main():
    action, value, wsl = json.loads(base64.b64decode(sys.argv[1]))
    try:
        if sys.platform != "linux" or (wsl and "wsl2" not in os.uname().release.lower()):
            raise ValueError("Linux 또는 WSL2에서만 실행할 수 있습니다.")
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


if __name__ == "__main__":
    main()
