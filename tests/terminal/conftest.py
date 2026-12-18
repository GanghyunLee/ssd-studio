"""터미널 테스트 공통 도구.

실제 셸을 PTY에서 띄우는 통합 테스트다. `shell` 인자를 받는 테스트는 이 머신에서 쓸 수 있는
셸마다 한 번씩 돌고, 없는 셸은 skip한다. `LaunchSpec`을 직접 만들어 services 패키지에
의존하지 않는다.
"""

from __future__ import annotations

import asyncio
import ctypes
import faulthandler
import os
import shutil
import subprocess
import sys
import time
from collections.abc import AsyncIterator, Callable, Iterator
from dataclasses import dataclass, field, replace
from functools import cache
from pathlib import Path

import pytest

from ssd_studio.models import Environment, LaunchSpec, ShellFamily, Terminal
from ssd_studio.terminal import StateEvent, TerminalService, default_backend
from ssd_studio.terminal.pty import PtyBackend, PtyProcess

IS_WINDOWS = sys.platform == "win32"
WSL_DISTRO = os.environ.get("SSD_STUDIO_TEST_WSL_DISTRO", "Ubuntu")
# 오래 도는 명령의 길이(초). 테스트가 끝나면 세션과 함께 종료된다.
LONG = 120
PYTHON = sys.executable.replace("\\", "/")
_CHILD_CODE = f"import os,time;print('CHILD_'+'PID',os.getpid(),flush=True);time.sleep({LONG})"


@dataclass(frozen=True)
class ShellCase:
    """셸 하나와, 같은 동작을 그 셸 문법으로 쓴 명령 조각."""

    name: str
    environment: Environment
    spec: LaunchSpec
    skip: str | None
    fail3: str  # exit code 3으로 끝나는 명령
    missing_code: int  # 없는 명령을 실행했을 때의 exit code
    sleep: str  # 오래 도는 명령
    columns: str  # 터미널 폭(cols)을 출력하는 명령
    child: str  # "CHILD_PID <pid>"를 출력하고 오래 도는 자식 프로세스
    linux_pids: bool = False  # CHILD_PID가 WSL 안의 pid

    @property
    def family(self) -> ShellFamily:
        return self.spec.shell_family

    def say(self, head: str, tail: str) -> str:
        """`head + tail`을 출력하는 명령. 명령 문자열 자체에는 합친 글자가 나타나지 않는다.

        화면에는 입력한 명령도 되울려 보이므로, 출력만 골라 기다리려면 이렇게 나눠 쓴다.
        """
        if self.family == "posix":
            return f"echo {head}''{tail}"
        if self.family == "powershell":
            return f"Write-Output ('{head}' + '{tail}')"
        return f"echo {head}^{tail}"


def _find_git_bash() -> str | None:
    candidates = [os.environ.get("SSD_STUDIO_TEST_GIT_BASH")]
    git = shutil.which("git")
    if git:
        # <Git>/cmd/git.exe 또는 <Git>/mingw64/bin/git.exe → <Git>/bin/bash.exe
        for parent in Path(git).resolve().parents[:3]:
            candidates.append(str(parent / "bin" / "bash.exe"))
    for root in (r"D:\Program Files\Git", r"C:\Program Files\Git", r"C:\Program Files (x86)\Git"):
        candidates.append(root + r"\bin\bash.exe")
    for candidate in candidates:
        # PATH의 bash.exe는 System32의 WSL 실행기일 수 있어 쓰지 않는다.
        if (
            candidate
            and Path(candidate).is_file()
            and (Path(candidate).parent.parent / "cmd").is_dir()
        ):
            return candidate
    return None


@cache
def _wsl_problem() -> str | None:
    wsl = shutil.which("wsl.exe")
    if wsl is None:
        return "wsl.exe 없음"
    try:
        listing = subprocess.run([wsl, "-l", "-q"], capture_output=True, timeout=30, check=False)
        names = listing.stdout.decode("utf-16-le", "replace").replace("\x00", "").split()
        if WSL_DISTRO not in names:
            return f"WSL 배포판 {WSL_DISTRO} 없음"
        probe = subprocess.run(
            [wsl, "-d", WSL_DISTRO, "--", "true"], capture_output=True, timeout=90, check=False
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return f"WSL 실행 실패: {exc}"
    return None if probe.returncode == 0 else f"WSL {WSL_DISTRO} 시작 실패"


def _environment(env_id: str, kind: str, label: str, location: str = "local") -> Environment:
    return Environment.model_validate(
        {"id": env_id, "kind": kind, "label": label, "location": location}
    )


@cache
def shell_cases() -> tuple[ShellCase, ...]:
    posix_child = f"sh -c 'echo CHILD_\"\"PID $$; exec sleep {LONG}'"
    if not IS_WINDOWS:
        bash = shutil.which("bash")
        return (
            ShellCase(
                name="bash",
                environment=_environment("bash", "bash", "Bash"),
                spec=LaunchSpec([bash or "bash", "-i"], "posix"),
                skip=None if bash else "bash 없음",
                fail3="(exit 3)",
                missing_code=127,
                sleep=f"sleep {LONG}",
                columns="stty size | cut -d' ' -f2",
                child=posix_child,
            ),
        )
    powershell = shutil.which("powershell.exe")
    cmd = shutil.which("cmd.exe")
    git_bash = _find_git_bash()
    wsl_problem = _wsl_problem()
    ps_columns = "$Host.UI.RawUI.WindowSize.Width"
    return (
        ShellCase(
            name="powershell",
            environment=_environment("powershell", "powershell", "PowerShell"),
            spec=LaunchSpec([powershell or "powershell.exe", "-NoLogo"], "powershell"),
            skip=None if powershell else "powershell.exe 없음",
            fail3="cmd /c exit 3",
            missing_code=1,
            sleep=f"Start-Sleep -Seconds {LONG}",
            columns=ps_columns,
            child=f'& "{PYTHON}" -c "{_CHILD_CODE}"',
        ),
        ShellCase(
            name="cmd",
            environment=_environment("cmd", "cmd", "CMD"),
            spec=LaunchSpec([cmd or "cmd.exe"], "cmd"),
            skip=None if cmd else "cmd.exe 없음",
            fail3="cmd /c exit 3",
            missing_code=9009,
            sleep=f"ping -n {LONG} 127.0.0.1 >nul",
            columns=f'powershell -NoProfile -Command "{ps_columns}"',
            child=f'"{PYTHON}" -c "{_CHILD_CODE}"',
        ),
        ShellCase(
            name="gitbash",
            environment=_environment("gitbash", "gitbash", "Git Bash"),
            spec=LaunchSpec([git_bash or "bash.exe", "--login", "-i"], "posix"),
            skip=None if git_bash else "Git Bash 없음",
            fail3="(exit 3)",
            missing_code=127,
            sleep=f"sleep {LONG}",
            columns="stty size | cut -d' ' -f2",
            child=f'"{PYTHON}" -c "{_CHILD_CODE}"',
        ),
        ShellCase(
            name="wsl",
            environment=_environment(f"wsl:{WSL_DISTRO}", "wsl", WSL_DISTRO, "wsl"),
            spec=LaunchSpec(["wsl.exe", "-d", WSL_DISTRO], "posix"),
            skip=wsl_problem,
            fail3="(exit 3)",
            missing_code=127,
            sleep=f"sleep {LONG}",
            columns="stty size | cut -d' ' -f2",
            child=posix_child,
            linux_pids=True,
        ),
    )


def pytest_generate_tests(metafunc: pytest.Metafunc) -> None:
    if "shell" in metafunc.fixturenames:
        params = [
            pytest.param(case, id=case.name, marks=pytest.mark.skip(reason=case.skip))
            if case.skip
            else pytest.param(case, id=case.name)
            for case in shell_cases()
        ]
        metafunc.parametrize("shell", params)


@pytest.fixture
def shells() -> dict[str, ShellCase]:
    """이 머신에서 쓸 수 있는 셸(이름 → ShellCase)."""
    return {case.name: case for case in shell_cases() if case.skip is None}


@pytest.fixture
def any_shell() -> ShellCase:
    """아무 셸이나 하나면 되는 테스트용. 가장 빨리 뜨는 것을 고른다."""
    order = ("cmd", "bash", "gitbash", "powershell", "wsl")
    cases = {case.name: case for case in shell_cases() if case.skip is None}
    for name in order:
        if name in cases:
            return cases[name]
    pytest.skip("쓸 수 있는 셸이 없다")


# ---- 프로세스 확인 ----


def windows_processes() -> dict[int, tuple[int, str]]:
    """pid → (부모 pid, 실행 파일 이름). Toolhelp 스냅샷을 쓴다(psutil 없이)."""

    class Entry(ctypes.Structure):
        _fields_ = [
            ("dwSize", ctypes.c_ulong),
            ("cntUsage", ctypes.c_ulong),
            ("th32ProcessID", ctypes.c_ulong),
            ("th32DefaultHeapID", ctypes.c_size_t),
            ("th32ModuleID", ctypes.c_ulong),
            ("cntThreads", ctypes.c_ulong),
            ("th32ParentProcessID", ctypes.c_ulong),
            ("pcPriClassBase", ctypes.c_long),
            ("dwFlags", ctypes.c_ulong),
            ("szExeFile", ctypes.c_wchar * 260),
        ]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
    kernel32.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
    kernel32.Process32FirstW.argtypes = [ctypes.c_void_p, ctypes.POINTER(Entry)]
    kernel32.Process32NextW.argtypes = [ctypes.c_void_p, ctypes.POINTER(Entry)]
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    snapshot = kernel32.CreateToolhelp32Snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
    table: dict[int, tuple[int, str]] = {}
    entry = Entry()
    entry.dwSize = ctypes.sizeof(Entry)
    try:
        more = kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
        while more:
            table[entry.th32ProcessID] = (entry.th32ParentProcessID, entry.szExeFile)
            more = kernel32.Process32NextW(snapshot, ctypes.byref(entry))
    finally:
        kernel32.CloseHandle(snapshot)
    return table


def windows_process_start(pid: int) -> float | None:
    """프로세스 시작 시각(epoch 초). 열 수 없는 프로세스(시스템 프로세스 등)는 None."""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
    kernel32.OpenProcess.restype = ctypes.c_void_p
    kernel32.GetProcessTimes.argtypes = [ctypes.c_void_p] + [ctypes.POINTER(ctypes.c_ulonglong)] * 4
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return None
    try:
        times = [ctypes.c_ulonglong() for _ in range(4)]
        if not kernel32.GetProcessTimes(handle, *(ctypes.byref(value) for value in times)):
            return None
        # FILETIME: 1601-01-01부터의 100ns 단위
        return times[0].value / 1e7 - 11_644_473_600
    finally:
        kernel32.CloseHandle(handle)


def pid_alive(pid: int, *, linux: bool = False) -> bool:
    if linux and IS_WINDOWS:
        probe = subprocess.run(
            ["wsl.exe", "-d", WSL_DISTRO, "--", "sh", "-c", f"kill -0 {pid}"],
            capture_output=True,
            timeout=60,
            check=False,
        )
        return probe.returncode == 0
    if IS_WINDOWS:
        return pid in windows_processes()
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def wait_dead(pid: int, *, linux: bool = False, timeout: float = 15.0) -> bool:
    """프로세스가 사라질 때까지 기다린다. 종료 신호가 전달되는 데 시간이 걸릴 수 있다."""
    deadline = time.monotonic() + timeout
    while pid_alive(pid, linux=linux):
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.1)
    return True


class ProcessProbe:
    """테스트 모듈이 쓰는 프로세스 확인 함수 묶음(conftest는 직접 import할 수 없다)."""

    alive = staticmethod(pid_alive)
    wait_dead = staticmethod(wait_dead)


@pytest.fixture
def procs() -> ProcessProbe:
    return ProcessProbe()


class TrackingBackend:
    """실제 백엔드를 감싸 테스트가 띄운 프로세스의 pid를 기록한다(끝난 뒤 잔존 여부 확인용)."""

    # pid → spawn을 호출한 시각의 구간. pid는 재사용되므로 시작 시각으로 같은 프로세스인지 가린다.
    spawned: dict[int, tuple[float, float]] = {}  # noqa: RUF012

    def __init__(self) -> None:
        self._inner: PtyBackend = default_backend()

    def spawn(self, spec: LaunchSpec, cols: int, rows: int) -> PtyProcess:
        before = time.time()
        proc = self._inner.spawn(spec, cols, rows)
        if proc.pid is not None:
            TrackingBackend.spawned[proc.pid] = (before, time.time())
        return proc


@pytest.fixture
def tracking_backend() -> PtyBackend:
    return TrackingBackend()


def _console_hosts() -> set[int]:
    """이 프로세스가 띄운 ConPTY 호스트(pywinpty의 OpenConsole.exe 또는 conhost.exe)."""
    me = os.getpid()
    return {
        pid
        for pid, (parent, name) in windows_processes().items()
        if parent == me and name.lower() in ("openconsole.exe", "conhost.exe")
    }


@pytest.fixture(scope="session", autouse=True)
def no_orphan_processes() -> Iterator[None]:
    """세션이 끝났을 때 테스트가 띄운 셸과 그 자식, 콘솔 호스트가 남아 있지 않은지 확인한다."""
    baseline = _console_hosts() if IS_WINDOWS else set()
    yield
    spawned = dict(TrackingBackend.spawned)
    if not spawned:
        return

    def still_ours(pid: int) -> bool:
        """기록한 pid가 지금도 테스트가 띄운 그 프로세스인가(pid를 물려받은 다른 것이 아닌가)."""
        started = windows_process_start(pid)
        before, after = spawned[pid]
        return started is not None and before - 1 <= started <= after + 1

    deadline = time.monotonic() + 15.0
    leftovers: list[str] = []
    while True:
        if IS_WINDOWS:
            table = windows_processes()
            leftovers = []
            for pid, (parent, name) in table.items():
                if pid in spawned and still_ours(pid):
                    leftovers.append(f"{name}({pid})")
                elif parent in spawned:
                    started = windows_process_start(pid) or 0.0
                    if started < spawned[parent][0] - 1:
                        continue  # 우리 셸보다 먼저 시작했다. 예전 프로세스의 pid가 겹쳤을 뿐이다
                    if parent in table and not still_ours(parent):
                        continue  # 그 pid를 물려받은 다른 프로세스(동시에 도는 다른 작업)의 자식
                    leftovers.append(f"{name}({pid}, 부모 {parent})")
            leftovers += [f"console-host({pid})" for pid in _console_hosts() - baseline]
        else:
            leftovers = [f"pid {pid}" for pid in spawned if pid_alive(pid)]
        if not leftovers or time.monotonic() >= deadline:
            break
        time.sleep(0.2)
    assert not leftovers, f"테스트가 띄운 프로세스가 남아 있다: {leftovers}"


@pytest.fixture(autouse=True)
def hang_watchdog() -> Iterator[None]:
    """PTY 테스트가 멈추면 스택을 찍고 프로세스를 끝낸다(무한 대기 방지의 마지막 수단)."""
    faulthandler.dump_traceback_later(300, exit=True)
    yield
    faulthandler.cancel_dump_traceback_later()


# ---- 서비스 하네스 ----


@dataclass
class Harness:
    service: TerminalService
    notifications: list[float] = field(default_factory=list)
    _launches: dict[str, tuple[Environment, LaunchSpec]] = field(default_factory=dict)

    def resolve(self, environment_id: str, cwd: str | None) -> tuple[Environment, LaunchSpec]:
        environment, spec = self._launches[environment_id]
        if cwd is not None:
            spec = replace(spec, cwd=cwd)
        return environment, spec

    async def open(
        self,
        case: ShellCase,
        *,
        workspace_id: str | None = None,
        cwd: str | None = None,
        cols: int = 120,
        rows: int = 30,
    ) -> Terminal:
        self._launches[case.environment.id] = (case.environment, case.spec)
        return await self.service.create(
            case.environment.id, workspace_id=workspace_id, cwd=cwd, cols=cols, rows=rows
        )

    async def open_spec(self, environment: Environment, spec: LaunchSpec) -> Terminal:
        """셸 목록에 없는 실행 명세로 터미널을 연다."""
        self._launches[environment.id] = (environment, spec)
        return await self.service.create(environment.id)

    async def wait_screen(
        self,
        terminal_id: str,
        needle: str,
        *,
        timeout: float = 60.0,  # noqa: ASYNC109
    ) -> str:
        """화면 텍스트(ANSI 제거)에 `needle`이 나타날 때까지 출력 이벤트를 기다린다."""
        subscription = self.service.subscribe(terminal_id)
        try:
            async with asyncio.timeout(timeout):
                while True:
                    text = self.service.read_output(terminal_id, lines=400)
                    if needle in text:
                        return text
                    if await subscription.get() is None:
                        raise AssertionError(f"터미널이 닫혔다. {needle!r} 없음:\n{text}")
        except TimeoutError:
            text = self.service.read_output(terminal_id, lines=60)
            raise AssertionError(f"{timeout}초 안에 {needle!r}가 나오지 않았다:\n{text}") from None
        finally:
            subscription.close()

    async def wait_state(
        self,
        terminal_id: str,
        predicate: Callable[[Terminal], bool],
        *,
        timeout: float = 60.0,  # noqa: ASYNC109
    ) -> Terminal:
        """`predicate`를 만족하는 상태 이벤트를 기다린다. 구독 직후의 현재 상태도 포함한다."""
        subscription = self.service.subscribe(terminal_id)
        try:
            async with asyncio.timeout(timeout):
                async for event in subscription:
                    if isinstance(event, StateEvent) and predicate(event.terminal):
                        return event.terminal
        except TimeoutError:
            current = self.service.get(terminal_id)
            raise AssertionError(f"{timeout}초 안에 기대한 상태가 되지 않았다: {current}") from None
        finally:
            subscription.close()
        raise AssertionError("터미널이 닫혔다")

    async def ready(self, case: ShellCase, *, cols: int = 120, rows: int = 30) -> Terminal:
        """터미널을 열고 셸이 명령을 받을 수 있을 때까지 기다린다."""
        terminal = await self.open(case, cols=cols, rows=rows)
        await self.service.write_user_input(terminal.id, case.say("ready_", "mark") + "\r")
        await self.wait_screen(terminal.id, "ready_mark")
        return terminal


@pytest.fixture
async def harness() -> AsyncIterator[Harness]:
    notifications: list[float] = []
    holder: list[Harness] = []

    def resolve(environment_id: str, cwd: str | None) -> tuple[Environment, LaunchSpec]:
        return holder[0].resolve(environment_id, cwd)

    service = TerminalService(
        resolve, notify=lambda: notifications.append(time.monotonic()), backend=TrackingBackend()
    )
    instance = Harness(service, notifications)
    holder.append(instance)
    try:
        yield instance
    finally:
        await service.aclose()
