"""Linux 호스트에서 python3 -I -c로 실행할 독립 모듈. 표준 라이브러리만 사용한다."""

from __future__ import annotations

import base64
import fcntl
import json
import os
import select
import shutil
import socket
import stat
import subprocess
import sys
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

assert sys.platform != "win32"  # 이 모듈의 소스는 Linux에서만 실행한다.

QEMU = "qemu-system-x86_64"
BASE = ["-no-user-config", "-nodefaults", "-display", "none", "-monitor", "none", "-nic", "none"]
IMAGES = Path("../images")
RECORD = Path("instance.json")


class Conflict(Exception):
    pass


def enter_run_dir():
    os.umask(0o077)
    root = Path.home() / ".local/share/ssd-studio/vm"
    for path in (root, root / "images", root / "run"):
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = path.lstat()
        forbidden = 0o077 if path.name == "run" else 0o022
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & forbidden:
            raise ValueError(f"소유자와 권한을 확인하세요 (권장 0700): {path}")
    os.chdir(root / "run")


def valid_image(info):
    return (
        stat.S_ISREG(info.st_mode)
        and info.st_uid == os.getuid()
        and info.st_nlink == 1
        and info.st_size >= 512
    )


def images():
    return sorted(
        p.name
        for p in IMAGES.iterdir()
        if p.suffix in (".raw", ".img")
        and p.name.isprintable()
        and "\\" not in p.name
        and valid_image(p.lstat())
    )


@contextmanager
def disk(image):
    # O_PATH는 장치나 FIFO도 열어 작동시키지 않는다. 검사한 inode만 읽기 전용으로 연다.
    if image not in images():
        raise Conflict("전용 폴더의 raw 이미지를 다시 선택하세요.")
    fd = os.open(IMAGES / image, os.O_PATH | os.O_NOFOLLOW)
    try:
        if not valid_image(os.fstat(fd)):
            raise Conflict("선택한 이미지가 변경되었습니다.")
        with open(f"/proc/self/fd/{fd}", "rb") as raw:
            yield raw.fileno()
    finally:
        os.close(fd)


def probe():
    if not shutil.which(QEMU):
        return False, None, f"{QEMU}를 실행 대상에 설치하세요."
    for accel in ("kvm", "tcg"):
        # -accel help에는 장치 접근 권한이 없는 KVM도 나온다. 실제 초기화를 확인한다.
        try:
            result = subprocess.run(
                [QEMU, *BASE, "-machine", "none", "-accel", accel, "-S", "-qmp", "stdio"],
                input=b'{"execute":"qmp_capabilities"}\n{"execute":"quit"}\n',
                capture_output=True,
                timeout=5,
            )
        except subprocess.TimeoutExpired:
            continue
        if result.returncode == 0 and b'"return"' in result.stdout:
            return True, accel, acceleration_note(accel)
    return True, None, "KVM과 TCG를 초기화할 수 없습니다. QEMU 설치와 권한을 확인하세요."


def acceleration_note(accel):
    if accel == "tcg":
        return "KVM을 사용할 수 없어 TCG로 실행합니다. 속도가 느릴 수 있습니다."
    return "KVM 가속을 사용합니다."


def command(stream, name):
    stream.write(json.dumps({"execute": name}).encode() + b"\r\n")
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
    with open("live.lock", "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            record = json.loads(RECORD.read_text(encoding="utf-8"))
            if (
                not isinstance(record, dict)
                or not record.get("vm_id")
                or not record.get("image")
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


def launch(image, accel):
    vm_id = str(uuid.uuid4())
    record = {"vm_id": vm_id, "image": image, "accelerator": accel}
    with disk(image) as fd, open("live.lock", "a") as lock, open("launch.log", "wb") as log:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        Path("instance.tmp").write_text(json.dumps(record), encoding="utf-8")
        os.replace("instance.tmp", RECORD)
        # 새 세션에서 실행해 SSH 단절과 로컬 ExecService의 프로세스 그룹 정리를 견딘다.
        # /dev/fdset은 QEMU 내부 이름이다. 파일 경로나 사용자가 준 옵션을 해석하지 않는다.
        proc = subprocess.Popen(
            [
                QEMU,
                *BASE,
                "-accel",
                accel,
                "-m",
                "1024",
                "-uuid",
                vm_id,
                "-add-fd",
                f"fd={lock.fileno()},set=2",
                "-add-fd",
                f"fd={fd},set=1",
                "-drive",
                "file=/dev/fdset/1,if=virtio,format=raw,snapshot=on",
                "-qmp",
                "unix:qmp.sock,server=on,wait=off",
                "-serial",
                "unix:serial.sock,server=on,wait=off",
            ],
            pass_fds=(fd, lock.fileno()),
            start_new_session=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=log,
        )
    for _ in range(100):
        if proc.poll() is not None:
            with open("launch.log", "rb") as output:
                detail = output.read(512).decode(errors="replace")
            raise Conflict(f"QEMU가 종료되었습니다. {detail}")
        try:
            with monitor(vm_id) as stream:
                command(stream, "query-status")
                return record
        except (FileNotFoundError, ConnectionRefusedError):
            time.sleep(0.05)
    raise TimeoutError("QMP 시작 대기 시간 초과")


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


def control(action, value):
    with open("control.lock", "a") as control_lock:
        fcntl.flock(control_lock, fcntl.LOCK_EX)
        record = current()
        if action == "start":
            if record:
                raise Conflict("이 계정에 실행 중인 가상 머신이 있습니다. 상태를 다시 조회하세요.")
            _, accel, message = probe()
            if not accel:
                raise Conflict(message)
            record = launch(value, accel)
        elif action in ("stop", "console") and (not record or record["vm_id"] != value):
            raise Conflict("가상 머신이 바뀌었거나 종료되었습니다. 상태를 다시 조회하세요.")
        if record:
            with monitor(record["vm_id"]) as stream:
                state = command(stream, "query-status")
                if action == "stop":
                    command(stream, "quit")
                elif action != "console":
                    note = acceleration_note(record["accelerator"])
                    if not state["running"]:
                        note = f"QEMU 상태: {state['status']}. {note}"
                    return dict(record, state="running", images=images(), qemu=True, message=note)
            if action == "console":
                with socket.socket(socket.AF_UNIX) as serial:
                    serial.connect("serial.sock")
                    fcntl.flock(control_lock, fcntl.LOCK_UN)
                    return relay(serial)
            for _ in range(100):
                if current() is None:
                    break
                time.sleep(0.05)
            else:
                raise TimeoutError("가상 머신 종료 대기 시간 초과")
        qemu, accel, message = probe()
        return {
            "state": "stopped",
            "images": images(),
            "qemu": qemu,
            "accelerator": accel,
            "message": message,
            "vm_id": None,
            "image": None,
        }


def main():
    action, value, wsl = json.loads(base64.b64decode(sys.argv[1]))
    try:
        if sys.platform != "linux" or (wsl and "wsl2" not in os.uname().release.lower()):
            raise ValueError("Linux 또는 WSL2에서만 실행할 수 있습니다.")
        enter_run_dir()
        result = control(action, value)
    except Conflict as exc:
        result = {"conflict": str(exc)}
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        result = {"error": str(exc)}
    if action == "console":
        if result:
            print(next(iter(result.values())), file=sys.stderr)
            sys.exit(1)
    else:
        print(json.dumps(result))


if __name__ == "__main__":
    main()
