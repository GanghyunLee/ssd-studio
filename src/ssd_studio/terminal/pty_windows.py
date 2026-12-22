"""Windows PTY 백엔드. pywinpty의 저수준 `winpty.PTY`를 ConPTY 모드로 쓴다.

pywinpty 3.x에서 확인한 동작에 의존한다.
- `read(blocking=True)`는 출력이 올 때까지 GIL을 놓고 블록한다. 셸 프로세스가 끝나면
  (콘솔에 붙은 손자 프로세스가 남아 있어도) 빈 문자열을 돌려주고 `iseof()`가 참이 된다.
- `cancel_io()`는 블록 중인 `read`를 풀고 EOF 상태로 만든다.
- `PTY` 객체가 해제되면 의사 콘솔이 닫히고, 콘솔에 남아 있던 프로세스도 함께 종료된다.
"""

from __future__ import annotations

import ctypes
import os
import shutil
import subprocess
import sys
import threading
import time
from contextlib import nullcontext, suppress

from ssd_studio.models import LaunchSpec
from ssd_studio.services._proc import ProcessTree
from ssd_studio.terminal.pty import WriteGate

assert sys.platform == "win32"  # 타입 검사기가 다른 OS에서 이 모듈을 건너뛰게 한다

from winpty import PTY, Backend, WinptyError  # noqa: E402

_TASKKILL_TIMEOUT = 10.0


_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_kernel32.GetEnvironmentStringsW.restype = ctypes.c_void_p
_kernel32.FreeEnvironmentStringsW.argtypes = [ctypes.c_void_p]


def _inherited_environment() -> dict[str, str]:
    """이 프로세스의 환경을 이름의 원래 표기 그대로 읽는다.

    `os.environ`은 Windows에서 이름을 모두 대문자로 바꿔 보관한다. cmd와 PowerShell에는 차이가
    없지만 Git Bash나 WSL처럼 대소문자를 구분하는 자식에서는 `http_proxy`가 `HTTP_PROXY`로 바뀌면
    다른 변수가 된다. `os.environ`을 고치면 프로세스 환경도 함께 바뀌므로 내용은 같다.
    """
    block = _kernel32.GetEnvironmentStringsW()
    if not block:
        return dict(os.environ)
    env: dict[str, str] = {}
    try:
        address = block
        # 블록은 "이름=값\0"의 나열이고 빈 문자열로 끝난다.
        while entry := ctypes.wstring_at(address):
            units = len(entry.encode("utf-16-le", "surrogatepass")) // 2
            address += (units + 1) * ctypes.sizeof(ctypes.c_wchar)
            # 드라이브별 현재 디렉터리를 담은 숨은 변수("=C:=C:\\dir")는 이름이 `=`로 시작한다.
            separator = entry.find("=", 1)
            if separator > 0:
                env[entry[:separator]] = entry[separator + 1 :]
    finally:
        _kernel32.FreeEnvironmentStringsW(block)
    return env


def _build_environment(spec: LaunchSpec) -> dict[str, str]:
    """서버 환경에서 `spec.unset_env`를 빼고 `spec.env`를 덧씌운다(`env`에 명시한 값이 우선).

    Windows 환경 변수 이름은 대소문자를 구분하지 않으므로 비교만 대문자로 맞춰서 하고, 이름의
    표기는 그대로 둔다.
    """
    overrides = {name.upper() for name in spec.env}
    blocked = {name.upper() for name in spec.unset_env} - overrides
    # 대소문자만 다른 같은 변수가 둘 남지 않게 덮어쓸 이름도 상속분에서 뺀다.
    dropped = blocked | overrides
    if spec.shell_family == "posix":
        # Git Bash/ssh가 xterm.js에 맞는 terminfo를 쓰도록 한다. 서버가 TERM=dumb인 환경에서
        # 시작됐을 수 있으므로 상속값을 쓰지 않는다.
        dropped.add("TERM")
    env = {
        name: value
        for name, value in _inherited_environment().items()
        if name.upper() not in dropped
    }
    if blocked:
        # WSLENV는 WSL로 넘길 Windows 변수 목록(`이름[/플래그]`를 `:`로 구분)이다. 여기서도 뺀다.
        for name in [name for name in env if name.upper() == "WSLENV"]:
            kept = [
                item
                for item in env[name].split(":")
                if item and item.split("/", 1)[0].upper() not in blocked
            ]
            if kept:
                env[name] = ":".join(kept)
            else:
                del env[name]
    if spec.shell_family == "posix" and "TERM" not in overrides:
        env["TERM"] = "xterm-256color"
    env.update(spec.env)
    return env


def _search_path(env: dict[str, str]) -> str | None:
    # 보통 `Path`로 적혀 있다.
    return next((value for name, value in env.items() if name.upper() == "PATH"), None)


def _environment_block(env: dict[str, str]) -> str:
    # CreateProcess 형식: "K=V\0K=V\0". 대소문자를 무시한 이름순으로 정렬해야 한다.
    return "\0".join(f"{name}={env[name]}" for name in sorted(env, key=str.upper)) + "\0"


class WindowsPtyProcess:
    def __init__(self, pty: PTY) -> None:
        self._pty: PTY | None = pty
        self._pid = pty.pid
        self._tree = ProcessTree(self._pid, suspended=False) if self._pid is not None else None
        self._exit_code: int | None = None
        self._close_lock = threading.Lock()

    @property
    def pid(self) -> int | None:
        return self._pid

    def read(self) -> bytes:
        pty = self._pty
        while pty is not None:
            try:
                text = pty.read(blocking=True)
            except WinptyError:
                return b""
            if text:
                # pywinpty가 UTF-8을 이미 str로 바꿔 준다. 프로토콜은 bytes이므로 되돌린다.
                return text.encode("utf-8", "replace")
            if pty.iseof():
                return b""
            pty = self._pty
        return b""

    def write(self, data: bytes, gate: WriteGate | None = None) -> int:
        pty = self._pty
        if pty is None:
            raise OSError("PTY가 닫혔다")
        # ConPTY는 입력을 스스로 쌓아 두므로 쓰기가 막히지 않는다. 한 조각으로 쓴다.
        with gate() if gate is not None else nullcontext(True) as allowed:
            if not allowed:
                return 0
            try:
                pty.write(data.decode("utf-8", "replace"))
            except WinptyError as exc:
                raise OSError(str(exc)) from exc
        return len(data)

    def resize(self, cols: int, rows: int) -> None:
        pty = self._pty
        if pty is None:
            return
        # 프로세스가 끝난 뒤에는 핸들 오류가 난다. 크기 변경은 실패해도 무해하다.
        with suppress(WinptyError):
            pty.set_size(cols, rows)

    def wait(self, timeout: float | None = None) -> int | None:
        deadline = None if timeout is None else time.monotonic() + timeout
        while self._exit_code is None:
            pty = self._pty
            if pty is None:
                break
            with suppress(WinptyError):
                self._exit_code = pty.get_exitstatus()
            if self._exit_code is not None:
                break
            if deadline is not None and time.monotonic() >= deadline:
                break
            # pywinpty에 블로킹 wait가 없다. EOF 직후에만 호출되므로 대기는 짧다.
            time.sleep(0.01)
        return self._exit_code

    def close(self) -> None:
        with self._close_lock:
            pty = self._pty
            if pty is None:
                return
            # pywinpty는 이미 실행 중인 셸을 돌려준다. Job 할당 전에 생긴 자식도
            # taskkill로 정리하고, 열거 중 새로 생긴 자식은 Job을 닫아 정리한다.
            try:
                if self._pid is not None and pty.isalive():
                    _kill_tree(self._pid)
            finally:
                if self._tree is not None:
                    self._tree.close()
            if self._exit_code is None:
                with suppress(WinptyError):
                    self._exit_code = pty.get_exitstatus()
            with suppress(WinptyError):
                pty.cancel_io()
            # 마지막 참조가 사라지면 의사 콘솔이 닫힌다.
            self._pty = None


def _stop_ignoring_ctrl_c() -> None:
    """이 프로세스의 "Ctrl+C 무시" 속성을 끈다. 자식 프로세스가 이 속성을 물려받기 때문이다.

    서버가 새 프로세스 그룹으로 시작되면(`start /b`, 다른 도구가 백그라운드로 실행 등) 이 속성이
    켜져 있고, 그대로 두면 터미널 안의 cmd/PowerShell과 그 자식이 Ctrl+C를 전혀 받지 못한다.
    속성의 현재 값을 읽는 공개 API가 없어 되돌리지 않는다. 그 결과 서버 자신도 붙어 있는
    콘솔의 Ctrl+C를 받게 된다(일반적으로 시작한 프로세스의 기본 동작과 같다).
    """
    ctypes.windll.kernel32.SetConsoleCtrlHandler(None, False)


def _kill_tree(pid: int) -> None:
    system_root = os.environ.get("SYSTEMROOT", r"C:\Windows")
    taskkill = os.path.join(system_root, "System32", "taskkill.exe")
    with suppress(OSError, subprocess.SubprocessError):
        subprocess.run(
            [taskkill, "/PID", str(pid), "/T", "/F"],
            capture_output=True,
            timeout=_TASKKILL_TIMEOUT,
            creationflags=subprocess.CREATE_NO_WINDOW,
            check=False,
        )


class WindowsPtyBackend:
    def spawn(self, spec: LaunchSpec, cols: int, rows: int) -> WindowsPtyProcess:
        if not spec.argv:
            raise OSError("실행할 명령이 비어 있다")
        env = _build_environment(spec)
        executable = shutil.which(spec.argv[0], path=_search_path(env))
        if executable is None:
            raise FileNotFoundError(f"실행 파일을 찾을 수 없다: {spec.argv[0]}")
        # pywinpty 자신의 PtyProcess.spawn과 같은 규칙: 인자만 따로, 앞에 공백을 붙여 넘긴다.
        cmdline = " " + subprocess.list2cmdline(spec.argv[1:]) if len(spec.argv) > 1 else None
        _stop_ignoring_ctrl_c()
        try:
            pty = PTY(cols, rows, backend=Backend.ConPTY)
            pty.spawn(executable, cmdline=cmdline, cwd=spec.cwd, env=_environment_block(env))
        except WinptyError as exc:
            raise OSError(f"{spec.argv[0]}: {exc}") from exc
        return WindowsPtyProcess(pty)
