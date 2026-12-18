"""POSIX PTY 백엔드. `os.openpty` + `subprocess`로 새 세션의 제어 터미널을 만든다.

이 모듈은 표준 라이브러리만 import한다(다른 호스트에서 단독으로 검증할 수 있게).
"""

from __future__ import annotations

import fcntl
import os
import select
import signal
import struct
import subprocess
import sys
import termios
import threading
from contextlib import nullcontext, suppress
from typing import TYPE_CHECKING

# WSL 자기검사(`tests/terminal/posix_pty_selfcheck.py`)가 이 파일만 따로 불러 쓴다. 실행 중에는
# ssd_studio 모듈을 import하지 않는다.
if TYPE_CHECKING:
    from ssd_studio.models import LaunchSpec
    from ssd_studio.terminal.pty import WriteGate

assert sys.platform != "win32"  # 타입 검사기가 Windows에서 이 모듈을 건너뛰게 한다

_READ_SIZE = 65536
_HANGUP_GRACE = 1.0  # SIGHUP 뒤 SIGKILL까지 기다리는 시간(초)


# 터미널에서 실행되는 프로그램이 기본 동작으로 받아야 하는 시그널
_TERMINAL_SIGNALS = (
    signal.SIGINT,
    signal.SIGQUIT,
    signal.SIGHUP,
    signal.SIGTERM,
    signal.SIGTSTP,
    signal.SIGTTIN,
    signal.SIGTTOU,
    signal.SIGCONT,
)


def _prepare_child() -> None:
    """자식에서 exec 직전에 실행된다. subprocess에 해당 옵션이 없어 preexec_fn을 쓴다.

    - 슬레이브(fd 0)를 새 세션의 제어 터미널로 만든다. 제어 터미널이 없으면 Ctrl-C가 SIGINT로
      전달되지 않고 셸의 job control이 꺼진다.
    - 무시(SIG_IGN) 상태는 exec을 넘어 상속된다. 서버가 SIGINT를 무시한 채 시작됐어도(nohup,
      스크립트의 백그라운드 실행) 터미널 안의 프로그램은 Ctrl-C를 받게 기본값으로 되돌린다.
    """
    with suppress(OSError):
        fcntl.ioctl(0, termios.TIOCSCTTY, 0)
    for number in _TERMINAL_SIGNALS:
        with suppress(OSError, ValueError):
            signal.signal(number, signal.SIG_DFL)


def _build_environment(spec: LaunchSpec) -> dict[str, str]:
    """서버 환경에서 `spec.unset_env`를 빼고 `spec.env`를 덧씌운다."""
    env = dict(os.environ)
    # `spec.env`에 명시한 변수는 빼지 않는다(명시한 값이 우선).
    unset = set(spec.unset_env) - set(spec.env)
    for name in unset:
        env.pop(name, None)
    # WSL 안에서 도는 서버라면 WSLENV(Windows 프로그램에 넘길 변수 목록, `이름[/플래그]`를 `:`로
    # 구분)에서도 뺀다.
    wslenv = env.get("WSLENV")
    if wslenv and unset:
        kept = [item for item in wslenv.split(":") if item.split("/", 1)[0] not in unset]
        if kept:
            env["WSLENV"] = ":".join(kept)
        else:
            del env["WSLENV"]
    # 화면은 xterm.js가 그린다. 서버가 물려받은 TERM(dumb 등)을 쓰지 않는다.
    env["TERM"] = "xterm-256color"
    env.update(spec.env)
    return env


def _set_winsize(fd: int, cols: int, rows: int) -> None:
    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))


def _session_pids(sid: int) -> list[int]:
    """세션에 속한 프로세스(Linux /proc). 백그라운드 job은 프로세스 그룹이 달라 따로 찾는다."""
    pids: list[int] = []
    try:
        entries = os.listdir("/proc")
    except OSError:
        return pids
    for entry in entries:
        if not entry.isdigit():
            continue
        try:
            with open(f"/proc/{entry}/stat", encoding="ascii", errors="replace") as stat:
                # "pid (comm) state ppid pgrp session ..." comm에 공백·괄호가 올 수 있다.
                fields = stat.read().rpartition(")")[2].split()
            if int(fields[3]) == sid:
                pids.append(int(entry))
        except (OSError, ValueError, IndexError):
            continue
    return pids


class PosixPtyProcess:
    def __init__(self, proc: subprocess.Popen[bytes], master_fd: int) -> None:
        self._proc = proc
        self._fd = master_fd
        # 논블로킹으로 두고 select로 기다린다. 블로킹 write는 자식이 입력을 읽지 않으면(raw 모드로
        # 두고 읽지 않는 프로그램) 멈추고, 자식을 죽여도 풀리지 않아 close까지 멈춘다.
        os.set_blocking(master_fd, False)
        # 프로세스 종료와 close를 read()에 알리는 self-pipe. 한 번 쓰면 비우지 않는다.
        self._wake_r, self._wake_w = os.pipe()
        self._closed = False
        self._close_lock = threading.Lock()
        self._read_lock = threading.Lock()
        self._write_lock = threading.Lock()
        threading.Thread(target=self._wait_exit, name=f"pty-wait-{proc.pid}", daemon=True).start()

    @property
    def pid(self) -> int | None:
        return self._proc.pid

    def _wait_exit(self) -> None:
        self._proc.wait()
        self._wake()

    def _wake(self) -> None:
        with suppress(OSError):
            os.write(self._wake_w, b"x")

    def read(self) -> bytes:
        with self._read_lock:
            while not self._closed:
                try:
                    # select는 fd 1024 미만에서만 동작한다. 터미널 수가 그만큼 많아질 일은 없다.
                    readable, _, _ = select.select([self._fd, self._wake_r], [], [])
                except (OSError, ValueError):
                    return b""
                if self._fd not in readable:
                    # 셸은 끝났고 남은 출력이 없다. 슬레이브를 쥔 프로세스가 남아 EOF가 오지 않는다.
                    return b""
                try:
                    return os.read(self._fd, _READ_SIZE)
                except BlockingIOError:
                    continue
                except OSError:
                    return b""  # Linux는 슬레이브가 모두 닫히면 EIO를 낸다
            return b""

    def write(self, data: bytes, gate: WriteGate | None = None) -> int:
        with self._write_lock:
            view = memoryview(data)
            total = 0
            while view:
                if self._closed:
                    raise OSError("PTY가 닫혔다")
                # 자식이 입력을 읽을 때까지 기다리되, 프로세스가 끝나거나 close되면 그만둔다.
                ended, _, _ = select.select([self._wake_r], [self._fd], [])
                if ended:
                    raise OSError("프로세스가 끝나 입력을 쓸 수 없다")
                # 쓰기 가능해진 뒤에 확인하고, 확인한 context 안에서 그 조각을 쓴다(fd는
                # non-blocking이라 os.write가 막히지 않는다).
                with gate() if gate is not None else nullcontext(True) as allowed:
                    if not allowed:
                        return total
                    try:
                        written = os.write(self._fd, view)
                    except BlockingIOError:
                        continue
                view = view[written:]
                total += written
            return total

    def resize(self, cols: int, rows: int) -> None:
        if self._closed:
            return
        with suppress(OSError):
            _set_winsize(self._fd, cols, rows)

    def wait(self, timeout: float | None = None) -> int | None:
        try:
            code = self._proc.wait(timeout)
        except subprocess.TimeoutExpired:
            return None
        # 시그널로 끝나면 셸 관례(128+n)로 보고한다.
        return code if code >= 0 else 128 - code

    def close(self) -> None:
        with self._close_lock:
            if self._closed:
                return
            self._closed = True
            sid = self._proc.pid  # start_new_session이므로 pid == pgid == sid
            if self._proc.poll() is None:
                # 대화형 셸은 SIGHUP을 받으면 자신의 job들에게도 전달하고 끝난다.
                self._signal_group(sid, signal.SIGHUP)
                self._signal_group(sid, signal.SIGCONT)
                with suppress(subprocess.TimeoutExpired):
                    self._proc.wait(_HANGUP_GRACE)
            for pid in _session_pids(sid):
                with suppress(OSError):
                    os.kill(pid, signal.SIGKILL)
            self._signal_group(sid, signal.SIGKILL)
            self._wake()
            # 진행 중인 read/write가 끝난 뒤 fd를 닫는다(fd 재사용으로 엉뚱한 곳을 건드리지 않게).
            with self._read_lock, self._write_lock:
                for fd in (self._fd, self._wake_r, self._wake_w):
                    with suppress(OSError):
                        os.close(fd)

    @staticmethod
    def _signal_group(pgid: int, sig: int) -> None:
        with suppress(OSError):
            os.killpg(pgid, sig)


class PosixPtyBackend:
    def spawn(self, spec: LaunchSpec, cols: int, rows: int) -> PosixPtyProcess:
        if not spec.argv:
            raise OSError("실행할 명령이 비어 있다")
        env = _build_environment(spec)
        master_fd, slave_fd = os.openpty()
        try:
            _set_winsize(master_fd, cols, rows)
            proc = subprocess.Popen(
                spec.argv,
                stdin=slave_fd,
                stdout=slave_fd,
                stderr=slave_fd,
                cwd=spec.cwd,
                env=env,
                start_new_session=True,
                close_fds=True,
                preexec_fn=_prepare_child,
            )
        except BaseException:
            os.close(master_fd)
            raise
        finally:
            os.close(slave_fd)
        return PosixPtyProcess(proc, master_fd)
