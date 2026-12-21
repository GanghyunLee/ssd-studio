"""Windows VM adapter. Executed after vm_host and vm_win_storage in an isolated interpreter."""

import ctypes
import io
import json
import os
import socket
import subprocess
import sys
import threading
import time
import uuid
from contextlib import ExitStack, contextmanager, suppress
from pathlib import Path
from typing import TYPE_CHECKING

if sys.platform != "win32" or sys.version_info < (3, 12):
    raise RuntimeError("Windows Python 3.12 이상이 필요합니다.")

if TYPE_CHECKING:
    from ssd_studio.services.vm_host import (
        BASE,
        ISOS,
        RECORD,
        SERVER,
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
        new_record,
        read_json,
        runtime_file,
    )
    from ssd_studio.services.vm_win_storage import (
        _win_mkdir,
        _win_mutex,
        checked_file,
        enter_run_dir,
        file_id,
        pin_directory,
        write_json,
    )


import msvcrt

_WINSOCK = ctypes.WinDLL("ws2_32")
_NO_WINDOW = subprocess.CREATE_NO_WINDOW


def _find_tool(name):
    # Don't let a file in the current working directory shadow a trusted installation.
    folders = [
        Path(os.environ["LOCALAPPDATA"]) / "ssd-studio" / "qemu",
        Path(os.environ["PROGRAMFILES"]) / "qemu",
        *(Path(p) for p in os.get_exec_path() if Path(p).is_absolute()),
    ]
    return next((str(p / name) for p in folders if (p / name).is_file()), "")


QEMU = _find_tool("qemu-system-x86_64.exe")
QEMU_IMG = _find_tool("qemu-img.exe")


@contextmanager
def connect(name):
    # CPython on Windows has no AF_UNIX constant or address codec. Let Winsock
    # connect the Python socket, then use normal socket streams and timeouts.
    address = b"\x01\x00" + name.encode("ascii") + b"\x00"
    if len(address) > 110:
        raise ValueError("AF_UNIX 경로가 너무 깁니다.")
    with socket.socket(1, socket.SOCK_STREAM) as conn:
        if _WINSOCK.connect(ctypes.c_size_t(conn.fileno()), address, len(address)):
            error = _WINSOCK.WSAGetLastError()
            if error == 10061:  # WSAECONNREFUSED, including a missing Unix socket
                raise ConnectionRefusedError(name)
            raise ctypes.WinError(error)
        conn.settimeout(3)
        yield conn


def _channels(prefix):
    return [
        "-qmp",
        f"unix:{prefix}qmp.sock,server=on,wait=off",
        "-serial",
        f"unix:{prefix}serial.sock,server=on,wait=off",
        "-vga",
        "std",
        "-vnc",
        f"unix:{prefix}vnc.sock",
    ]


@contextmanager
def _probe_folder():
    path = Path(f"probe-{uuid.uuid4().hex}")
    _win_mkdir(path)
    try:
        with pin_directory(path):
            yield path
    finally:
        # A killed QEMU can leave socket reparse points. Never follow them.
        for name in ("qmp.sock", "serial.sock", "vnc.sock"):
            (path / name).unlink(missing_ok=True)
        path.rmdir()


def _available(accel):
    vm_id = str(uuid.uuid4())
    with _probe_folder() as folder:
        prefix = folder.name + "/"
        args = [
            QEMU,
            *BASE,
            "-accel",
            accel,
            *guest_options({"guest": SERVER}, accel),
            "-uuid",
            vm_id,
            "-S",
            *_channels(prefix),
        ]
        with subprocess.Popen(
            args,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=_NO_WINDOW,
        ) as proc:
            try:
                for _ in range(60):
                    if proc.poll() is not None:
                        return False
                    try:
                        with connect(prefix + "qmp.sock") as qmp, qmp.makefile("rwb") as stream:
                            if "QMP" not in json.loads(stream.readline(65536)):
                                return False
                            command(stream, "qmp_capabilities")
                            if command(stream, "query-uuid")["UUID"].lower() != vm_id:
                                return False
                            with (
                                connect(prefix + "serial.sock"),
                                connect(prefix + "vnc.sock") as vnc,
                                vnc.makefile("rb") as banner,
                            ):
                                if banner.read(4) != b"RFB ":
                                    return False
                            command(stream, "quit")
                            return proc.wait(timeout=2) == 0
                    except ConnectionRefusedError:
                        time.sleep(0.05)
            except (OSError, ValueError, subprocess.TimeoutExpired):
                return False
            finally:
                if proc.poll() is None:
                    proc.kill()
    return False


def _version(program):
    if program:
        result = subprocess.run(
            [program, "--version"], capture_output=True, timeout=4, creationflags=_NO_WINDOW
        )
        if not result.returncode:
            return result.stdout.decode(errors="replace").split("\n")[0].strip()[:160]
    return None


def probe():
    version = _version(QEMU)
    whpx = bool(version) and _available("whpx")
    tcg = bool(version) and _available("tcg")
    return dict(
        qemu=bool(version),
        qemu_version=version,
        qemu_img=bool(_version(QEMU_IMG)),
        accelerator="whpx" if whpx else "tcg" if tcg else None,
        kvm=False,
        whpx=whpx,
        tcg=tcg,
        graphics=whpx or tcg,
    )


def publish_iso(tmp, target):
    # Windows rename cannot replace an existing file.
    tmp.close()
    try:
        os.rename(tmp.name, target)
    except FileExistsError:
        raise Conflict("같은 이름의 파일이 있습니다.") from None


def control_lock_file(handle, release=False):
    handle.seek(0)
    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK if release else msvcrt.LK_LOCK, 1)


def current():
    with _win_mutex("live") as free:
        if not free:
            record = read_json(RECORD)
            if not record["machine_id"] or record["accelerator"] not in ("whpx", "tcg"):
                raise ValueError("Windows VM 실행 기록이 잘못되었습니다.")
            return record
        try:
            with connect("qmp.sock"):
                raise ValueError("관리자 잠금이 없는 QMP를 발견했습니다.")
        except ConnectionRefusedError:
            # Revoke a launch that lost its SSH client before taking the live lock.
            Path("pending.json").unlink(missing_ok=True)
            return None


def _disk_path(machine_id):
    return machine_dir(machine_id) / "disk.qcow2"


def mounted_iso(stream, record):
    disk = _disk_path(record["machine_id"])
    with checked_file(disk) as handle:
        if file_id(handle) != record["disk_id"]:
            raise ValueError("실행 중인 디스크 ID가 다릅니다.")
    iso = record["iso"]
    iso_path = str(ISOS / iso) if iso else None
    mounted = check_blocks(stream, record, str(disk), iso_path)
    if mounted:
        with media(mounted, ISOS) as handle:
            if file_id(handle) != record["iso_id"]:
                raise ValueError("실행 중인 ISO ID가 다릅니다.")
    return mounted


def _attach_job():
    # A private Job closes with the guardian even if the latter crashes. Assign
    # before creating QEMU so there is no unguarded child on the failure path.
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.restype = ctypes.c_void_p
    job = ctypes.c_void_p(kernel.CreateJobObjectW(None, None))
    # JOBOBJECT_EXTENDED_LIMIT_INFORMATION, BasicLimitInformation.LimitFlags
    limits = ctypes.create_string_buffer(144 if ctypes.sizeof(job) == 8 else 112)
    ctypes.c_uint32.from_buffer(limits, 16).value = 0x2000  # KILL_ON_JOB_CLOSE
    if (
        not job.value
        or not kernel.SetInformationJobObject(job, 9, limits, len(limits))
        or not kernel.AssignProcessToJobObject(job, ctypes.c_void_p(-1))
    ):
        raise ctypes.WinError(ctypes.get_last_error())
    # The guardian process owns this non-inheritable handle for its lifetime.


def _run_guarded(record):
    _attach_job()
    config = machine(record["machine_id"])
    if config["iso"] != record["iso"] or config["inode"] != record["disk_id"]:
        raise Conflict("시작 전 가상 머신 설정이 바뀌었습니다.")
    disk = _disk_path(record["machine_id"])
    with ExitStack() as stack:
        handle = stack.enter_context(checked_file(disk, writable=True))
        check_qcow(handle, config)
        accel = record["accelerator"]
        args = [
            QEMU,
            *BASE,
            "-accel",
            accel,
            *guest_options(config, accel),
            "-m",
            str(config["memory_mb"]),
            "-smp",
            str(config["cpus"]),
            "-uuid",
            record["vm_id"],
            *disk_options(config, str(disk)),
        ]
        tray = stack.enter_context(ExitStack())
        if config["iso"]:
            cd = tray.enter_context(media(config["iso"], ISOS))
            record["iso_id"] = file_id(cd)
            filename = str(ISOS / config["iso"]).replace(",", ",,")
            args.extend(cd_options(config, filename))
        write_json(RECORD, record)
        original = RECORD.stat().st_ino
        log = stack.enter_context(runtime_file("launch.log"))
        log.truncate(0)
        with subprocess.Popen(
            [*args, *_channels("")],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=log,
            creationflags=_NO_WINDOW,
            # WMI starts with a fresh user environment, outside Studio's process tree.
            env={
                k: os.environ[k]
                for k in (
                    "SYSTEMROOT",
                    "SYSTEMDRIVE",
                    "WINDIR",
                    "PROGRAMDATA",
                    "LOCALAPPDATA",
                    "TEMP",
                    "TMP",
                    "USERPROFILE",
                )
                if k in os.environ
            },
        ) as proc:
            # The controller replaces the instance record after a QMP-confirmed
            # eject. Keep the ISO pinned only while it is actually attached.
            while config["iso"] and proc.poll() is None:
                try:
                    proc.wait(timeout=0.5)
                except subprocess.TimeoutExpired:
                    with suppress(OSError, Conflict, ValueError):
                        if RECORD.stat().st_ino != original:
                            updated = read_json(RECORD)
                            if (
                                updated.get("vm_id") == record["vm_id"]
                                and updated.get("iso") is None
                            ):
                                tray.close()
                                break
            if proc.wait():
                log.seek(0)
                raise Conflict(log.read(512).decode(errors="replace"))


def _guardian(vm_id):
    manager_dir = Path.cwd()
    enter_run_dir()
    if Path.cwd() != manager_dir:
        raise ValueError("VM 관리 폴더가 바뀌었습니다.")
    with _win_mutex("live") as free:
        if not free:
            return
        pending = Path("pending.json")
        if not pending.exists():
            return
        record = read_json(pending)
        if record["vm_id"] != vm_id:
            return
        pending.unlink()
        try:
            _run_guarded(record)
        except Exception as exc:
            write_json(Path("failure.json"), {"vm_id": vm_id, "error": str(exc)[:512]})


# WMI owns the process creation, independent of the requesting Studio Job and
# Windows OpenSSH session. No VM arguments are interpolated into PowerShell.
_START = """
$ErrorActionPreference = 'Stop'
$info = [Console]::In.ReadToEnd() | ConvertFrom-Json
$startup = New-CimInstance -ClassName Win32_ProcessStartup -ClientOnly -Property @{
    ShowWindow=[uint16]0
}
$result = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{
    CommandLine=$info.command
    CurrentDirectory=$info.cwd
    ProcessStartupInformation=$startup
}
exit $result.ReturnValue
"""


def launch(image, config, caps):
    if image or not config:
        raise Conflict("Windows에서는 영구 가상 머신만 실행할 수 있습니다.")
    record = new_record(None, config, caps)
    vm_id = record["vm_id"]
    record["disk_id"] = config["inode"]
    script = Path(f"manager-{vm_id}.py")
    failure = Path("failure.json")
    failure.unlink(missing_ok=True)
    write_json(Path("pending.json"), record)
    try:
        common, windows = globals()["COMMON"], globals()["WINDOWS"]
        with script.open("xb") as out:
            # WMI may start with a different PATH and profile environment.
            # Pin the verified executable and storage root across that boundary.
            program = (
                f"import os\nos.environ['LOCALAPPDATA']={os.environ['LOCALAPPDATA']!a}\n"
                f"exec({common!r})\nexec({windows!r})\n"
                f"QEMU={QEMU!a}\n_guardian({vm_id!r})\n"
            )
            out.write(program.encode("ascii"))
        info = {
            "command": subprocess.list2cmdline([sys.executable, "-I", str(script.absolute())]),
            "cwd": os.getcwd(),
        }
        shell = Path(os.environ["SYSTEMROOT"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        result = subprocess.run(
            [str(shell), "-NoProfile", "-NonInteractive", "-Command", _START],
            input=json.dumps(info).encode("ascii"),
            capture_output=True,
            timeout=8,
            creationflags=_NO_WINDOW,
        )
        if result.returncode:
            raise Conflict("Windows WMI에서 VM 관리자를 시작하지 못했습니다.")
        for _ in range(140):
            if failure.exists():
                error = read_json(failure)
                if error["vm_id"] == vm_id:
                    raise Conflict(f"Windows VM 시작 실패: {error['error']}")
            try:
                with monitor(vm_id) as stream:
                    command(stream, "query-status")
                    return read_json(RECORD)
            except (ConnectionRefusedError, ConnectionResetError):
                time.sleep(0.05)
        raise TimeoutError("Windows VM 관리자와 QMP 시작 대기 시간 초과")
    finally:
        script.unlink(missing_ok=True)


def relay(conn):
    # Windows select() cannot monitor a pipe. The input thread only lives
    # inside this standalone connection process. EOF also wakes the receiver.
    source = sys.stdin.buffer
    assert isinstance(source, io.BufferedReader)

    def send():
        try:
            while chunk := source.read1(16384):
                conn.sendall(chunk)
        except OSError:
            pass
        finally:
            with suppress(OSError):
                conn.shutdown(socket.SHUT_RDWR)

    conn.settimeout(10)
    threading.Thread(target=send, daemon=True).start()
    while True:
        try:
            data = conn.recv(16384)
        except TimeoutError:
            continue
        if not data:
            return
        sys.stdout.buffer.write(data)
        sys.stdout.buffer.flush()
