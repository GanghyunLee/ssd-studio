"""Native Linux Windows 11 support. Appended after vm_host and vm_linux."""

import fcntl
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import threading
import time
import uuid
from contextlib import ExitStack, suppress
from pathlib import Path
from typing import TYPE_CHECKING

assert sys.platform == "linux"

if TYPE_CHECKING:
    from ssd_studio.services.vm_host import (
        BASE,
        ISOS,
        PFLASH_FDSETS,
        RECORD,
        Conflict,
        check_qcow,
        command,
        machine,
        machine_dir,
        media,
        read_json,
        run_folder,
        runtime_file,
    )
    from ssd_studio.services.vm_linux import (
        QEMU,
        checked_file,
        launch,
        write_json,
    )


_APPROVAL = Path("/etc/ssd-studio-win11.json")
_DESCRIPTOR_DIRS = (Path("/etc/qemu/firmware"), Path("/usr/share/qemu/firmware"))
_VARS = "vars.fd"
_TPM = "tpm.bin"
_SEAL = "state.json"
_BAD_STATE = "UEFI·TPM 상태가 변경되었습니다. 복구 키와 VM 전체 백업을 확인하세요."
_NATIVE = "Windows 11에는 일반 계정의 네이티브 Linux x86-64 KVM과 그래픽이 필요합니다."
_BAD_POLICY = "관리자에게 Windows 11 CPU·ISO·Microsoft 키 검토와 승인 파일 구성을 요청하세요."


def _system_file(path, limit):
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError
    for parent in path.parents:
        info = parent.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid or info.st_mode & 0o022:
            raise ValueError
    info = path.lstat()
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid
        or info.st_mode & 0o022
        or not 0 < info.st_size <= limit
    ):
        raise ValueError
    return path.read_bytes()


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def _firmware(approval):
    for directory in _DESCRIPTOR_DIRS:
        for descriptor in sorted(directory.glob("*.json")):
            try:
                desc = json.loads(_system_file(descriptor, 65536))
                mapping = desc["mapping"]
                code, template = mapping["executable"], mapping["nvram-template"]
                if (
                    "uefi" not in desc["interface-types"]
                    or mapping["device"] != "flash"
                    or mapping.get("mode", "split") != "split"
                    or code["format"] != "raw"
                    or template["format"] != "raw"
                    or not {"secure-boot", "enrolled-keys", "requires-smm"} <= set(desc["features"])
                    or not any(
                        t["architecture"] == "x86_64"
                        and {"pc-q35-*", "q35"}.intersection(t["machines"])
                        for t in desc["targets"]
                    )
                ):
                    continue
                blobs = [
                    _system_file(Path(item["filename"]), 32 << 20) for item in (code, template)
                ]
                if all(len(b) % 4096 == 0 for b in blobs) and [_digest(b) for b in blobs] == [
                    approval["code"],
                    approval["vars"],
                ]:
                    return blobs
            except (ValueError, TypeError, KeyError, OSError, AttributeError):
                continue
    raise Conflict("승인된 q35 SMM·Secure Boot OVMF와 Microsoft 키 등록 VARS를 설치하세요.")


def _capabilities(args, payload=b""):
    result = subprocess.run(args, input=payload, capture_output=True, timeout=4, check=True)
    return result.stdout


def native_win11():
    system = os.uname()
    if sys.version_info < (3, 10) or not hasattr(os, "memfd_create"):
        raise Conflict("Windows 11에는 memfd를 지원하는 Python 3.10 이상이 필요합니다.")
    if (
        os.geteuid() == 0
        or system.machine != "x86_64"
        or re.search("microsoft|wsl", system.release, re.I)
    ):
        raise Conflict(_NATIVE)


def _win11_policy(caps):
    native_win11()
    if not caps["kvm"] or caps["accelerator"] != "kvm" or not caps["graphics"]:
        raise Conflict(_NATIVE)
    try:
        policy = json.loads(_system_file(_APPROVAL, 65536))
        models = {
            line.split(":", 1)[1].strip()
            for line in Path("/proc/cpuinfo").read_text().splitlines()
            if line.startswith("model name") and ":" in line
        }
        if (
            models != {policy["cpu"]}
            or not all(
                isinstance(policy[k], str) and 0 < len(policy[k]) <= 160 and policy[k].isprintable()
                for k in ("cpu", "release")
            )
            or not all(re.fullmatch("[0-9a-f]{64}", policy[k]) for k in ("code", "vars", "iso"))
            or policy["microsoft_secure_boot"] is not True
            or policy["offline"] is not True
        ):
            raise ValueError
    except (OSError, KeyError, ValueError, TypeError):
        raise Conflict(_BAD_POLICY) from None
    code, template = _firmware(policy)
    try:
        features = json.loads(_capabilities(["swtpm", "socket", "--tpm2", "--print-capabilities"]))[
            "features"
        ]
        if not {"tpm-2.0", "nvram-backend-file"} <= set(features):
            raise ValueError
    except (OSError, KeyError, ValueError, TypeError, subprocess.SubprocessError):
        raise Conflict("파일 저장과 TPM 2.0을 지원하는 swtpm을 설치하세요.") from None
    try:
        commands = ("qmp_capabilities", "query-tpm-models", "query-tpm-types", "quit")
        output = _capabilities(
            [
                QEMU,
                *BASE,
                "-S",
                "-accel",
                "kvm",
                "-cpu",
                "host",
                "-machine",
                "q35,smm=on",
                "-qmp",
                "stdio",
            ],
            b"".join(json.dumps({"execute": c}).encode() + b"\n" for c in commands),
        )
        replies = [r["return"] for r in map(json.loads, output.splitlines()) if "return" in r]
        if len(replies) != 4 or "tpm-tis" not in replies[1] or "emulator" not in replies[2]:
            raise ValueError
    except (OSError, ValueError, TypeError, subprocess.SubprocessError):
        raise Conflict(
            "QEMU의 q35 SMM, KVM host CPU와 TPM TIS·emulator 지원을 확인하세요."
        ) from None
    return {k: policy[k] for k in _POLICY_FIELDS}, code, template


def win11_support(caps):
    try:
        policy, _, _ = _win11_policy(caps)
        return dict(blocked_reason=None, release=policy["release"], cpu=policy["cpu"])
    except Conflict as exc:
        return dict(blocked_reason=str(exc))
    except Exception:
        return dict(blocked_reason="Windows 11 호스트 구성을 확인할 수 없습니다.")


def verify_win11_iso(handle, approved):
    before = os.fstat(handle.fileno())
    digest = hashlib.sha256()
    while chunk := handle.read(1 << 20):
        digest.update(chunk)
    handle.seek(0)
    if (
        digest.hexdigest() != approved
        or os.fstat(handle.fileno()).st_ctime_ns != before.st_ctime_ns
    ):
        raise Conflict("관리자가 Secure Boot 키와 대조한 Windows 11 ISO를 선택하세요.")


def check_win11(caps, info, saved, starting=False):
    policy, code, template = _win11_policy(caps)
    if saved:
        win11_files(saved)
        if saved["firmware"]["policy"] != policy:
            raise Conflict("승인한 펌웨어·CPU·설치 매체가 바뀌었습니다. 기존 구성을 확인하세요.")
    if info["iso"] and not starting:
        with media(info["iso"], ISOS) as cd:
            verify_win11_iso(cd, policy["iso"])
    return policy, code, template


def _identity(info):
    return [info.st_dev, info.st_ino]


def _snapshot(handles):
    result = {}
    for name, handle in handles.items():
        info = os.fstat(handle.fileno())
        if info.st_size > 32 << 20 or info.st_mode & 0o077:
            raise Conflict(_BAD_STATE)
        handle.seek(0)
        result[name] = dict(
            identity=_identity(info), sha256=_digest(handle.read()), size=info.st_size
        )
        handle.seek(0)
    return result


def create_win11(folder, firmware, created):
    policy, _, template = firmware
    with ExitStack() as stack:
        handles = {}
        for name, data in ((_VARS, template), (_TPM, b"")):
            path = folder / name
            handle = stack.enter_context(path.open("xb+"))
            created[path] = os.fstat(handle.fileno()).st_ino
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
            handles[name] = handle
        initial = _snapshot(handles)
        seal = folder / _SEAL
        with seal.open("xb") as file:
            created[seal] = os.fstat(file.fileno()).st_ino
            file.write(json.dumps(initial).encode())
            file.flush()
            os.fsync(file.fileno())
        return dict(
            policy={k: policy[k] for k in _POLICY_FIELDS},
            ids={k: v["identity"] for k, v in initial.items()},
        )


_POLICY_FIELDS = ("cpu", "release", "code", "vars", "iso", "microsoft_secure_boot", "offline")


def _open_state(stack, config):
    folder = machine_dir(config["machine_id"])
    try:
        saved = read_json(folder / _SEAL)
        saved.pop("evidence", None)
        handles = {
            n: stack.enter_context(checked_file(folder / n, writable=True)) for n in (_VARS, _TPM)
        }
        snapshot = _snapshot(handles)
        if snapshot != saved or config["firmware"]["ids"] != {
            k: v["identity"] for k, v in snapshot.items()
        }:
            raise Conflict(_BAD_STATE)
        return handles
    except (OSError, ValueError, KeyError, TypeError):
        raise Conflict(_BAD_STATE) from None


def win11_files(config):
    with ExitStack() as stack:
        _open_state(stack, config)
    return [_VARS, _TPM, _SEAL]


_NEED_BOOT = "ISO를 분리하고 장치 없이 Windows를 일반 시작한 뒤 게스트에서 정상 종료하세요."
_NEED_APPROVAL = "관리자에게 이 VM의 설치 인수와 NVMe 부팅 차단 펌웨어 승인을 요청하세요."


def _direct_policy(config):
    policy = json.loads(_system_file(_APPROVAL, 65536))
    if not isinstance(policy, dict):
        raise Conflict(_NEED_APPROVAL)
    grant = policy.get("vfio")
    if (
        not isinstance(grant, dict)
        or grant.get("boot_policy") != "sata0-windows-only-v1"
        or grant.get("code") != policy["code"]
        or not isinstance(grant.get("machines"), list)
        or config["machine_id"] not in grant["machines"]
        or {k: policy[k] for k in _POLICY_FIELDS} != config["firmware"]["policy"]
    ):
        raise Conflict(_NEED_APPROVAL)
    info = _APPROVAL.stat()
    return [grant, *_identity(info), info.st_ctime_ns]


def _binding(config, snapshot, run_id):
    folder = machine_dir(config["machine_id"])
    boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    if (
        not isinstance(run_id, str)
        or str(uuid.UUID(boot)) != boot
        or str(uuid.UUID(run_id)) != run_id
    ):
        raise Conflict(_NEED_BOOT)
    objects = []
    for name in ("machine.json", "disk.qcow2"):
        with checked_file(folder / name) as handle:
            if name == "disk.qcow2":
                check_qcow(handle, config)
            info = os.fstat(handle.fileno())
            objects.append([*_identity(info), info.st_size, info.st_ctime_ns])
    data = [boot, os.geteuid(), run_id, config, _direct_policy(config), objects, snapshot]
    return _digest(json.dumps(data, sort_keys=True).encode())


def win11_assignment(config):
    if config["iso"] or config["boot"] != "disk":
        return dict(nvme_blocked_reason=_NEED_BOOT)
    try:
        _direct_policy(config)
        saved = read_json(machine_dir(config["machine_id"]) / _SEAL)
        proof = saved.pop("evidence", None)
        if isinstance(proof, dict) and saved[_TPM]["size"] > 0:
            win11_files(config)
            token = _binding(config, saved, proof["run"])
            if token == proof["digest"]:
                return dict(nvme_evidence=token)
    except Conflict as exc:
        return dict(nvme_blocked_reason=str(exc))
    except (OSError, KeyError, TypeError, ValueError):
        return dict(nvme_blocked_reason=_NEED_APPROVAL)
    return dict(nvme_blocked_reason=_NEED_BOOT)


def require_win11_assignment(config, acceptance):
    result = win11_assignment(config)
    if not acceptance or result.get("nvme_evidence") != acceptance:
        raise Conflict(result.get("nvme_blocked_reason") or "Windows 11 인수를 다시 확인하세요.")


def _observe_shutdown(qemu, clean):
    # Private stdio QMP channel, independent of reconnectable control sockets.
    try:
        with qemu.stdin as writer, qemu.stdout as reader:
            if "QMP" not in json.loads(reader.readline(65536)):
                return
            writer.write(b'{"execute":"qmp_capabilities"}\n')
            writer.flush()
            if "return" not in json.loads(reader.readline(65536)):
                return
            while line := reader.readline(65536):
                msg = json.loads(line)
                if msg.get("event") == "SHUTDOWN":
                    data = msg["data"]
                    if data.get("guest") is True and data.get("reason") == "guest-shutdown":
                        clean.set()
                    return
    except (OSError, ValueError, KeyError, AttributeError):
        return


def _flash_args(number, name, handle, tag):
    readonly = name == "sscode"
    return [
        "-add-fd",
        f"fd={handle.fileno()},set={number},opaque={tag}",
        "-blockdev",
        json.dumps(
            {
                "node-name": name,
                "driver": "raw",
                "read-only": readonly,
                "file": {
                    "driver": "file",
                    "filename": f"/dev/fdset/{number}",
                    "read-only": readonly,
                },
            }
        ),
    ]


def _smbios(machine_id):
    # A binary type 1 table keeps QEMU's global -uuid (query-uuid) independent.
    return (
        bytes([1, 27, 0, 1, 1, 2, 0, 3])
        + uuid.UUID(machine_id).bytes_le
        + bytes([6, 0, 0])
        + b"SSD Studio\0Windows 11\0"
        + machine_id.encode()
        + b"\0\0"
    )


def _memory_file(stack, name, data):
    fd = os.memfd_create(name, os.MFD_ALLOW_SEALING)
    stack.callback(os.close, fd)
    with os.fdopen(fd, "wb", closefd=False) as handle:
        handle.write(data)
    fcntl.fcntl(
        fd,
        fcntl.F_ADD_SEALS,
        fcntl.F_SEAL_WRITE | fcntl.F_SEAL_GROW | fcntl.F_SEAL_SHRINK | fcntl.F_SEAL_SEAL,
    )
    return stack.enter_context(open(f"/proc/self/fd/{fd}", "rb"))


def _socket_identity(path):
    info = path.lstat()
    if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise Conflict("swtpm 사용자 전용 소켓 권한을 확인하세요.")
    return _identity(info)


def _ready(path, proc):
    for _ in range(100):
        if proc.poll() is not None:
            break
        with suppress(FileNotFoundError):
            identity = _socket_identity(path)
            # Connecting a probe would consume the sole control connection.
            rows = Path("/proc/net/unix").read_text(errors="replace").splitlines()
            if any(
                r[3] == "00010000" and r[7] == str(path)
                for r in (s.split(maxsplit=7) for s in rows)
                if len(r) == 8
            ):
                return identity
        time.sleep(0.03)
    raise Conflict("swtpm 제어 소켓을 준비하지 못했습니다.")


def _connected_tpm(path):
    # The TPM backend uses synchronous I/O. QEMU does not set frontend-open
    # for that mode. Require a connected Unix stream at our control endpoint.
    for line in Path("/proc/net/unix").read_text(errors="replace").splitlines():
        row = line.split(maxsplit=7)
        if len(row) == 8 and row[4:6] == ["0001", "03"] and row[7] == str(path):
            return True
    return False


def _check_active(record):
    # A valid QMP session alone cannot detect unlink/replacement of persistent state.
    mid = record["machine_id"]
    config = machine(mid)
    folder = machine_dir(mid)
    firmware = config.get("firmware")
    if not isinstance(firmware, dict):
        raise Conflict(_BAD_STATE)
    if record["win11"].get("direct") and (
        config["iso"]
        or config["boot"] != "disk"
        or record["win11"].get("policy")
        != _digest(json.dumps(firmware["policy"], sort_keys=True).encode())
    ):
        raise Conflict(_BAD_STATE)
    if (
        read_json(folder / _SEAL) != {"active": record["vm_id"]}
        or firmware["policy"]["code"] != record["win11"]["sscode"]["tag"]
    ):
        raise Conflict(_BAD_STATE)
    for name in (_VARS, _TPM):
        with checked_file(folder / name) as handle:
            info = os.fstat(handle.fileno())
            if _identity(info) != firmware["ids"][name] or info.st_mode & 0o077:
                raise Conflict(_BAD_STATE)


def verify_win11(stream, record, fdsets):
    _check_active(record)
    secure = record["win11"]
    folder = run_folder(record["vm_id"])
    expected = [
        {
            "model": "tpm-tis",
            "id": "sstpm",
            "options": {"type": "emulator", "data": {"chardev": "ssctrl"}},
        }
    ]
    if (
        record["accelerator"] != "kvm"
        or not record["graphics"]
        or record.get("physical_disk")
        or (record.get("nvme_controller") and (record["iso"] or not secure.get("direct")))
        or bool(secure.get("direct")) != bool(record.get("nvme_controller"))
        or not command(stream, "query-kvm")["enabled"]
        or command(stream, "qom-get", path="/machine", property="smm") != "on"
        or any(
            command(stream, "qom-get", path=f"/machine/system.flash{i}", property="secure")
            is not True
            for i in (0, 1)
        )
        or command(stream, "query-tpm") != expected
        or _socket_identity(folder / "tpm.sock") != secure["socket"]
        or not _connected_tpm(folder / "tpm.sock")
        or [c["label"] for c in command(stream, "query-chardev") if c["label"] == "ssctrl"]
        != ["ssctrl"]
    ):
        raise ValueError("KVM 또는 TPM 연결을 확인할 수 없습니다.")
    if secure["ssvars"]["tag"] != record["machine_id"]:
        raise ValueError("가상 머신의 UEFI 변수가 다릅니다.")
    for number, name in PFLASH_FDSETS.items():
        tags = [fd.get("opaque") for s in fdsets if s["fdset-id"] == number for fd in s["fds"]]
        if tags != [secure[name]["tag"]]:
            raise ValueError("pflash 식별자가 변경되었습니다.")


def _stop_child(proc):
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


def _supervise(qemu, tpm):
    while qemu.poll() is None:
        if tpm.poll() is not None:
            # QEMU may already be shutting down, waiting for its TPM backend.
            with suppress(subprocess.TimeoutExpired):
                qemu.wait(timeout=2)
            _stop_child(qemu)
            break
        time.sleep(0.2)
    with suppress(subprocess.TimeoutExpired):
        tpm.wait(timeout=2)


def _manage_win11(config, caps, folder, record, firmware, control_lock, notify):
    policy, code, _ = firmware
    machine_id = config["machine_id"]
    home = machine_dir(machine_id)
    path = folder / "tpm.sock"
    with ExitStack() as stack:
        lock = stack.enter_context(runtime_file(folder / "live.lock"))
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        cd = None
        if config["iso"]:
            cd = stack.enter_context(media(config["iso"], ISOS))
            verify_win11_iso(cd, policy["iso"])
        handles = _open_state(stack, config)
        initialized = os.fstat(handles[_TPM].fileno()).st_size > 0
        nvram = handles[_VARS]
        rom = _memory_file(stack, "code", code)
        bios = _memory_file(stack, "type1", _smbios(machine_id))
        directory = os.open(home, os.O_DIRECTORY | os.O_NOFOLLOW)
        stack.callback(os.close, directory)
        args = [
            "-smbios",
            f"file=/proc/self/fd/{bios.fileno()}",
            "-chardev",
            f"socket,id=ssctrl,path={path}",
            "-tpmdev",
            "emulator,id=sstpm,chardev=ssctrl",
            "-device",
            "tpm-tis,tpmdev=sstpm",
        ]
        secure = {}
        for number, name in PFLASH_FDSETS.items():
            handle, tag = (rom, policy["code"]) if name == "sscode" else (nvram, machine_id)
            secure[name] = dict(tag=tag, size=os.fstat(handle.fileno()).st_size)
            args.extend(_flash_args(number, name, handle, tag))
        options: dict = dict(
            lock=lock,
            fds=[rom.fileno(), nvram.fileno(), bios.fileno()],
            args=args,
            cd=cd,
        )
        if record.get("nvme_controller_id"):
            acceptance = record.pop("win11_acceptance")
            require_win11_assignment(config, acceptance)
            previous = read_json(home / _SEAL)
            proof = previous.pop("evidence")

            def recheck():
                _check_active(record)
                if (
                    machine(machine_id) != config
                    or _binding(config, previous, proof["run"]) != acceptance
                ):
                    raise Conflict(_NEED_BOOT)

            options["recheck"] = recheck
            secure["direct"] = True
            secure["disk_size"] = config["disk_gb"] << 30
            secure["policy"] = _digest(json.dumps(policy, sort_keys=True).encode())
        observed_policy = None
        if initialized and not cd:
            with suppress(Conflict, ValueError, KeyError, TypeError, OSError):
                observed_policy = _direct_policy(config)
        if observed_policy:
            args.extend(["-qmp", "stdio"])
            options["observe"] = True
        clean = threading.Event()
        accepted = False
        record["win11"] = secure
        write_json(folder / RECORD, record)
        write_json(home / _SEAL, dict(active=record["vm_id"]))
        launched = False
        try:
            with ExitStack() as children:
                tpm = subprocess.Popen(
                    [
                        "swtpm",
                        "socket",
                        "--tpm2",
                        "--tpmstate",
                        f"backend-uri=file:///proc/self/fd/{directory}/{_TPM},mode=0600,lock",
                        "--ctrl",
                        f"type=unixio,path={path},mode=0600,terminate",
                    ],
                    pass_fds=(directory, lock.fileno()),
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                children.callback(_stop_child, tpm)
                secure["socket"] = _ready(path, tpm)
                options["tpm"] = tpm
                qemu = launch(None, config, caps, None, folder, record, secure=options)
                launched = True
                children.callback(_stop_child, qemu)
                watcher = None
                if observed_policy:
                    watcher = threading.Thread(
                        target=_observe_shutdown, args=(qemu, clean), daemon=True
                    )
                    watcher.start()
                if cd:
                    cd.close()
                control_lock.close()
                with suppress(BrokenPipeError):
                    os.write(notify, b"1")
                os.close(notify)
                _supervise(qemu, tpm)
                if watcher:
                    watcher.join(timeout=2)
                    accepted = clean.is_set() and qemu.poll() == 0 and tpm.poll() == 0
        finally:
            for handle in handles.values():
                os.fsync(handle.fileno())
            final = _snapshot(handles)
            if final[_VARS]["size"] != secure["ssvars"]["size"] or (
                (launched or initialized) and final[_TPM]["size"] == 0
            ):
                raise Conflict(_BAD_STATE)
            _check_active(record)
            if accepted:
                with suppress(Conflict, OSError, ValueError, KeyError, TypeError):
                    run_id = record["vm_id"]
                    if observed_policy == _direct_policy(config) and machine(machine_id) == config:
                        final["evidence"] = dict(run=run_id, digest=_binding(config, final, run_id))
            write_json(home / _SEAL, final)


def launch_win11(config, caps, folder, record, firmware, control_lock):
    reader, writer = os.pipe()
    try:
        pid = os.fork()
    except OSError:
        os.close(reader)
        os.close(writer)
        raise
    if pid == 0:
        try:
            os.close(reader)
            os.setsid()
            with open(os.devnull, "r+b") as sink:
                for fd in range(3):
                    os.dup2(sink.fileno(), fd)
            _manage_win11(config, caps, folder, record, firmware, control_lock, writer)
        except Exception as exc:
            reason = (
                str(exc)
                if isinstance(exc, Conflict)
                else "UEFI·TPM 또는 QMP 시작 검사에 실패했습니다."
            )
            with suppress(OSError):
                os.write(writer, b"0" + reason.encode()[:1024])
            os._exit(1)
        os._exit(0)
    os.close(writer)
    with os.fdopen(reader, "rb", buffering=0) as pipe:
        reply = pipe.read(1025)
    if reply != b"1":
        raise Conflict(
            reply[1:].decode(errors="replace") or "Windows 11 시작 상태를 다시 조회하세요."
        )
