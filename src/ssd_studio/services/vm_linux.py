"""Linux / WSL2 host adapter. Appended to the standalone VM controller."""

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
from contextlib import ExitStack, contextmanager
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ssd_studio.services.vm_host import (
        BASE,
        IMAGES,
        ISOS,
        RECORD,
        Conflict,
        cd_options,
        check_blocks,
        check_qcow,
        command,
        disk_options,
        guest_options,
        machine_dir,
        media,
        monitor,
        new_record,
        read_json,
        runtime_file,
    )

assert sys.platform != "win32"
QEMU = "qemu-system-x86_64"
QEMU_IMG = "qemu-img"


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


@contextmanager
def connect(name):
    with socket.socket(socket.AF_UNIX) as conn:
        conn.settimeout(2)
        conn.connect(name)
        yield conn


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
    args = [
        "-add-fd",
        f"fd={fd},set=1,opaque={config['machine_id']}",
        *disk_options(config, "/dev/fdset/1"),
    ]
    fds = [fd]
    if config["iso"]:
        cd = stack.enter_context(media(config["iso"], ISOS))
        fds.append(cd.fileno())
        args.extend(
            [
                "-add-fd",
                f"fd={cd.fileno()},set=3,opaque={hashlib.sha256(config['iso'].encode()).hexdigest()}",
                *cd_options(config, "/dev/fdset/3"),
            ]
        )
    return fds, args


def launch(image, config, caps):
    record = new_record(image, config, caps)
    vm_id = record["vm_id"]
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
    iso = check_blocks(stream, record, "/dev/fdset/1", "/dev/fdset/3")
    if iso and tags.get(3) != hashlib.sha256(iso.encode()).hexdigest():
        raise ValueError("실행 중인 ISO 식별자가 다릅니다.")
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
