"""Windows VM adapter. Executed after vm_host and vm_win_storage in an isolated interpreter."""

import ctypes
import hashlib
import io
import json
import os
import socket
import subprocess
import sys
import threading
import time
import uuid
from collections import Counter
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
        physical_options,
        read_json,
        resolve_physical_disks,
        resume_physical,
        run_folder,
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
_DISK_QUERY_TIMEOUT = 7
_QMP_START_TIMEOUT = 7


def _powershell_path():
    return Path(os.environ["SYSTEMROOT"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"


# Use the Storage provider's disk metadata. QEMU's Windows host_device opens
# with FILE_SHARE_READ, so the second check must never ask for write access.
# https://learn.microsoft.com/windows-hardware/drivers/storage/msft-disk
# https://github.com/qemu/qemu/blob/master/block/file-win32.c
_DISK_QUERY = """
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$disks = @(Get-Disk | ForEach-Object {
    [pscustomobject]@{
        Number=$_.Number; Path=$_.Path; UniqueId=$_.UniqueId; Serial=$_.SerialNumber
        Model=$_.Model; FriendlyName=$_.FriendlyName; Size=$_.Size; Bus=[string]$_.BusType
        Sector=$_.LogicalSectorSize; Offline=$_.IsOffline; ReadOnly=$_.IsReadOnly
        Boot=$_.IsBoot; System=$_.IsSystem; FirmwareBoot=$_.BootFromDisk; Clustered=$_.IsClustered
    }
})
ConvertTo-Json -InputObject $disks -Compress
"""
_PHYSICAL_BUSES = {"ata", "mmc", "nvme", "sas", "sata", "scsi", "sd", "usb"}


def _disk_text(value):
    return value.strip() if isinstance(value, str) else ""


def _physical_block_reason(row, unique, device_path, unique_id):
    if any(row.get(field) is True for field in ("Boot", "System", "FirmwareBoot")):
        return "호스트 부팅 또는 시스템 디스크입니다."
    if row.get("Clustered") is True:
        return "Windows 클러스터에서 사용하는 디스크입니다."
    if any(
        row.get(field) is not False for field in ("Boot", "System", "FirmwareBoot", "Clustered")
    ):
        return "호스트 시스템 디스크인지 확인할 수 없습니다."
    if not unique or not device_path or not unique_id:
        return "디스크를 고유하게 식별할 수 없습니다."
    if _disk_text(row.get("Bus")).casefold() not in _PHYSICAL_BUSES:
        return "실제 디스크로 확인할 수 없는 버스입니다."
    if row.get("Offline") is not True:
        return "Windows에서 오프라인 상태인 디스크만 연결할 수 있습니다."
    if row.get("ReadOnly") is not False:
        return "디스크 쓰기 가능 상태를 확인할 수 없습니다."
    sector = row.get("Sector")
    if type(sector) is not int or sector != 512:
        return "512바이트 논리 섹터 디스크만 연결할 수 있습니다."
    size = row.get("Size")
    if type(size) is not int or size <= 0 or size % 512:
        return "디스크 크기를 확인할 수 없습니다."
    return None


def physical_disks():
    result = subprocess.run(
        [str(_powershell_path()), "-NoProfile", "-NonInteractive", "-Command", _DISK_QUERY],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=_DISK_QUERY_TIMEOUT,
        creationflags=_NO_WINDOW,
    )
    if result.returncode:
        raise ValueError(
            "Windows 실제 디스크 목록을 읽지 못했습니다. 실행 계정의 저장소 조회 권한을 확인하세요."
        )
    rows = json.loads(result.stdout)
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise ValueError("Windows 저장소에서 올바른 디스크 목록을 받지 못했습니다.")
    numbers = Counter(row["Number"] for row in rows if type(row.get("Number")) is int)
    paths = Counter(_disk_text(row.get("Path")).casefold() for row in rows)
    ids = Counter(_disk_text(row.get("UniqueId")).casefold() for row in rows)
    boot_known = any(row.get("Boot") is True for row in rows)
    system_known = any(row.get("System") is True for row in rows)
    disks = {}
    for row in rows:
        number = row.get("Number")
        if type(number) is not int or not 0 <= number < 2**32 - 1 or number in disks:
            continue
        device_path = _disk_text(row.get("Path")).casefold()
        unique_id = _disk_text(row.get("UniqueId")).casefold()
        serial = _disk_text(row.get("Serial"))
        size = row.get("Size")
        identity = json.dumps([number, device_path, unique_id, serial, size])
        unique = numbers[number] == paths[device_path] == ids[unique_id] == 1
        reason = _physical_block_reason(row, unique, device_path, unique_id)
        if reason is None and not (boot_known and system_known):
            reason = "Windows 부팅 및 시스템 디스크를 확인할 수 없습니다."
        disks[number] = {
            "id": hashlib.sha256(identity.encode()).hexdigest(),
            "path": rf"\\.\PhysicalDrive{number}",
            "model": _disk_text(row.get("Model")) or _disk_text(row.get("FriendlyName")),
            "serial": serial,
            "size": size if type(size) is int and size >= 0 else 0,
            "blocked_reason": reason,
        }
    return [disks[number] for number in sorted(disks)]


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


def current(folder):
    with _win_mutex("live" + folder.name) as free:
        if not free:
            record = read_json(folder / RECORD)
            if not record["machine_id"] or record["accelerator"] not in ("whpx", "tcg"):
                raise ValueError("Windows VM 실행 기록이 잘못되었습니다.")
            return record
        try:
            with connect((folder / "qmp.sock").as_posix()):
                raise ValueError("관리자 잠금이 없는 QMP를 발견했습니다.")
        except ConnectionRefusedError:
            # Revoke a launch that lost its SSH client before taking the live lock.
            (folder / "pending.json").unlink(missing_ok=True)
            return None


def _disk_path(machine_id):
    return machine_dir(machine_id) / "disk.qcow2"


def mounted_iso(stream, record):
    if record.get("physical_disk"):
        physical = record.get("physical_disks", [record["physical_disk"]])
        if [d["path"] for d in physical] != record.get(
            "physical_filenames", [record["physical_filename"]]
        ):
            raise ValueError("실행 중인 Windows 실제 디스크 경로가 다릅니다.")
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


def _qemu_error(log):
    log.seek(0)
    return Conflict(log.read(512).decode(errors="replace") or "Windows QEMU가 종료되었습니다.")


def _resume_guarded(proc, record, log, folder):
    deadline = time.monotonic() + _QMP_START_TIMEOUT
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise _qemu_error(log)
        try:
            with monitor(record["vm_id"], folder) as stream:
                resume_physical(stream, record)
            return
        except (ConnectionRefusedError, ConnectionResetError):
            time.sleep(0.05)
    raise TimeoutError("Windows VM 실제 디스크의 QMP 준비 대기 시간이 초과되었습니다.")


def _run_guarded(record, folder):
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
        selection = record.pop("physical_disk_id", None)
        original = 0
        if selection:
            disks = resolve_physical_disks(selection)
            paths = [d["path"] for d in disks]
            record.update(
                physical_disk=disks[0],
                physical_disks=disks,
                physical_filename=paths[0],
                physical_filenames=paths,
            )
            for i, path in enumerate(paths):
                args.extend(physical_options(config, path, i))
        else:
            write_json(folder / RECORD, record)
            original = (folder / RECORD).stat().st_ino
        log = stack.enter_context(runtime_file(folder / "launch.log"))
        log.truncate(0)
        with subprocess.Popen(
            [*args, *_channels(folder.name + "/")],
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
            try:
                if selection:
                    _resume_guarded(proc, record, log, folder)
                    write_json(folder / RECORD, record)
                    original = (folder / RECORD).stat().st_ino
            except BaseException:
                with suppress(OSError):
                    proc.kill()
                raise
            # The controller replaces the instance record after a QMP-confirmed
            # eject. Keep the ISO pinned only while it is actually attached.
            while config["iso"] and proc.poll() is None:
                try:
                    proc.wait(timeout=0.5)
                except subprocess.TimeoutExpired:
                    with suppress(OSError, Conflict, ValueError):
                        if (folder / RECORD).stat().st_ino != original:
                            updated = read_json(folder / RECORD)
                            if (
                                updated.get("vm_id") == record["vm_id"]
                                and updated.get("iso") is None
                            ):
                                tray.close()
                                break
            if proc.wait():
                raise _qemu_error(log)


def _guardian(vm_id):
    manager_dir = Path.cwd()
    enter_run_dir()
    if Path.cwd() != manager_dir:
        raise ValueError("VM 관리 폴더가 바뀌었습니다.")
    folder = run_folder(vm_id)
    with pin_directory(folder), _win_mutex("live" + folder.name) as free:
        if not free:
            return
        pending = folder / "pending.json"
        if not pending.exists():
            return
        record = read_json(pending)
        if record["vm_id"] != vm_id:
            return
        pending.unlink()
        try:
            _run_guarded(record, folder)
        except Exception as exc:
            write_json(folder / "failure.json", {"vm_id": vm_id, "error": str(exc)[:512]})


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


def launch(image, config, caps, physical_disk_id, folder, record):
    if image or not config:
        raise Conflict("Windows에서는 영구 가상 머신만 실행할 수 있습니다.")
    vm_id = record["vm_id"]
    record["disk_id"] = config["inode"]
    if physical_disk_id:
        record["physical_disk_id"] = physical_disk_id
    script = folder / "manager.py"
    failure = folder / "failure.json"
    failure.unlink(missing_ok=True)
    write_json(folder / "pending.json", record)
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
        result = subprocess.run(
            [str(_powershell_path()), "-NoProfile", "-NonInteractive", "-Command", _START],
            input=json.dumps(info).encode("ascii"),
            capture_output=True,
            timeout=8,
            creationflags=_NO_WINDOW,
        )
        if result.returncode:
            raise Conflict("Windows WMI에서 VM 관리자를 시작하지 못했습니다.")
        wait = _QMP_START_TIMEOUT + (2 * _DISK_QUERY_TIMEOUT + 2 if physical_disk_id else 0)
        deadline = time.monotonic() + wait
        while time.monotonic() < deadline:
            if failure.exists():
                error = read_json(failure)
                if error["vm_id"] == vm_id:
                    raise Conflict(f"Windows VM 시작 실패: {error['error']}")
            try:
                # The guardian owns QMP until it verifies and resumes the guest.
                # The instance record is published only after it releases QMP.
                if physical_disk_id and read_json(folder / RECORD).get("vm_id") != vm_id:
                    time.sleep(0.05)
                    continue
                with monitor(vm_id, folder) as stream:
                    command(stream, "query-status")
                    return read_json(folder / RECORD)
            except (FileNotFoundError, ConnectionRefusedError, ConnectionResetError):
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
