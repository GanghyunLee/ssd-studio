"""SSH 종단 간 테스트 도구: 임시 SSH 서버와, 사용자의 `~/.ssh`로부터 격리된 ssh 클라이언트.

서버: 테스트 프로세스 안에서 asyncssh로 `127.0.0.1:<임의 포트>`에 띄운다. 호스트 키와 클라이언트
키는 테스트 세션마다 새로 만들고 공개 키 인증만 받는다. 셸·exec 요청마다 로컬 셸 프로세스를 띄워
stdin/stdout/stderr와 exit status를 잇는다("원격 셸").

클라이언트 격리: Win32-OpenSSH(9.5p2에서 확인)는 HOME·USERPROFILE·HOMEDRIVE/HOMEPATH를 무시하고
레지스트리의 프로필 경로에서 `~/.ssh`를 찾는다. 환경 변수로는 사용자의 실제 config·known_hosts·키·
에이전트를 피할 수 없으므로, 제품이 만든 ssh argv에서 실행 파일 바로 뒤에 `-F <임시 설정>`만 끼워
넣는다(`-F`를 주면 시스템 ssh_config와 사용자 config를 모두 읽지 않는다). 나머지 인수는 제품이 만든
그대로이며 테스트가 이를 확인한다. 임시 설정은 known_hosts를 임시 파일로 돌리고
StrictHostKeyChecking을 오히려 `yes`로 올리며, 에이전트와 기본 키 파일을 쓰지 않게 한다.

Windows에는 서버 쪽 PTY가 없어 원격 셸을 파이프로 띄운다. PTY를 요청한 세션은 asyncssh의 줄
편집기(입력 되울림, Enter에서 한 줄씩 전달, 출력 LF→CRLF)가 tty 정규 모드를 흉내 내고, 셸의 stderr를
stdout에 합친다(tty처럼). 실제 sshd+PTY와 다른 점은 테스트 모듈의 docstring에 적었다.
"""

from __future__ import annotations

import asyncio
import codecs
import contextlib
import ctypes
import faulthandler
import os
import shutil
import socket
import subprocess
import sys
import time
import warnings
from collections.abc import AsyncIterator, Callable, Coroutine, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from ssd_studio.models import Environment, LaunchSpec, ShellFamily, SshHost, Terminal
from ssd_studio.services import StudioServices, create_services
from ssd_studio.services import environments as environments_module
from ssd_studio.services._proc import TREE_SPAWN_FLAGS, ProcessTree
from ssd_studio.services.environments import (
    EnvironmentService,
    SshHostSpec,
    _Detected,
    find_cmd,
    find_git_bash,
    find_posix_bash,
    find_powershell,
)
from ssd_studio.terminal import StateEvent

with warnings.catch_warnings():
    # asyncssh는 import할 때 cryptography의 DSA 폐기 경고를 낸다. 이 테스트와 무관하다.
    warnings.simplefilter("ignore")
    import asyncssh

IS_WINDOWS = sys.platform == "win32"
SSH_USER = "tester"
# 서버가 exec 명령을 원격 셸에 넘기는 환경 변수. argv로 넘기면 Windows 명령줄 인용과 MSYS의 glob
# 확장을 한 번 더 거치므로, 받은 문자열을 그대로 셸이 해석하게 한다.
REMOTE_COMMAND_VAR = "SSD_E2E_REMOTE_COMMAND"
# 사용자의 실제 ~/.ssh. 테스트 세션 전후로 바뀌지 않았는지 확인한다(내용은 읽지 않는다).
REAL_SSH_DIR = Path.home() / ".ssh"
WAIT = 60.0  # 화면·상태를 기다리는 한도(초). 넉넉히 잡고 이벤트로 기다린다.


# ---- 원격 셸 ----


@dataclass(frozen=True)
class RemoteShell:
    """서버가 세션마다 띄우는 로컬 셸."""

    family: ShellFamily
    executable: str
    env: dict[str, str] = field(default_factory=dict)

    def launch(self, command: str | None) -> list[str] | str:
        """`command`가 None이면 대화형 셸의 argv. 아니면 그 명령을 실행할 argv 또는 cmd 명령줄(str).

        sshd가 `<셸> -c <명령>`으로 실행하는 것을 흉내 낸다. posix는 MSYS의 인수 glob을 피하려고
        명령을 `REMOTE_COMMAND_VAR`로 받아 평가한다.
        """
        exe = self.executable
        if self.family == "posix":
            if command is None:
                # --noediting: readline이 입력을 한 번 더 되울리지 않게 한다(되울림은 줄 편집기 몫).
                return [exe, "--noediting", "--login", "-i"]
            return [exe, "-lc", f'eval "${REMOTE_COMMAND_VAR}"']
        if self.family == "powershell":
            if command is None:
                return [exe, "-NoLogo", "-NoProfile", "-Command", "-"]
            # list2cmdline과 PowerShell의 명령줄 해석은 한 인수를 그대로 되살린다.
            return [exe, "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", command]
        if command is None:
            return [exe, "/d"]
        # Win32-OpenSSH sshd처럼 `cmd.exe /c "<명령>"`으로 실행한다(%VAR%도 평소대로 펼쳐진다).
        return command


def remote_shell(family: ShellFamily) -> RemoteShell | None:
    """원격 셸을 EnvironmentService와 같은 방법으로 찾는다. 없으면 None."""
    if family == "posix":
        if IS_WINDOWS:
            # PATH의 bash는 System32의 WSL 실행기일 수 있어 쓰지 않는다(find_git_bash 참고).
            found = find_git_bash()
            if found is None:
                return None
            bash, msystem = found
            return RemoteShell("posix", bash, {"MSYSTEM": msystem, "CHERE_INVOKING": "1"})
        bash = find_posix_bash()
        return RemoteShell("posix", bash) if bash else None
    if not IS_WINDOWS:
        return None
    if family == "powershell":
        found_ps = find_powershell()
        return RemoteShell("powershell", found_ps[0]) if found_ps else None
    return RemoteShell("cmd", find_cmd())


# ---- 서버 ----


@dataclass
class RemoteSession:
    """서버가 받은 세션 하나(대화형 셸 또는 exec)."""

    username: str
    command: str | None
    term_type: str | None
    term_size: tuple[int, int] | None
    pid: int | None = None
    pid_started: float | None = None
    exit_status: int | None = None
    client_gone: bool = False  # 원격 셸이 끝나기 전에 클라이언트가 채널을 닫았다
    interrupts: int = 0  # 받은 Ctrl-C(break). PTY가 없어 원격 셸에 SIGINT로 전하지 못한다
    error: str | None = None
    resized: asyncio.Event = field(default_factory=asyncio.Event)
    finished: asyncio.Event = field(default_factory=asyncio.Event)

    @property
    def process(self) -> Tracked:
        """원격 셸 프로세스(시작 직후 기록). 세션이 프로세스를 띄우기 전이면 비어 있다."""
        return {self.pid: self.pid_started} if self.pid is not None else {}


@dataclass(frozen=True)
class SshKeys:
    host: asyncssh.SSHKey
    client: asyncssh.SSHKey
    client_path: Path  # OpenSSH 형식 개인 키(소유자만 읽을 수 있게 ACL을 좁혔다)


class _ServerOwner(asyncssh.SSHServer):
    def __init__(self, server: SshServer) -> None:
        self._server = server
        self._conn: asyncssh.SSHServerConnection | None = None

    def connection_made(self, conn: asyncssh.SSHServerConnection) -> None:
        self._conn = conn
        self._server.connections.add(conn)

    def connection_lost(self, exc: Exception | None) -> None:
        if self._conn is not None:
            self._server.connections.discard(self._conn)

    def password_auth_supported(self) -> bool:
        return self._server.password is not None

    def validate_password(self, username: str, password: str) -> bool:
        return username == SSH_USER and password == self._server.password

    def kbdint_auth_supported(self) -> bool:
        return False


class SshServer:
    """테스트용 SSH 서버. `start()` 뒤 `port`로 접속한다."""

    def __init__(self, shell: RemoteShell, keys: SshKeys, home: Path, password: str | None) -> None:
        self.shell = shell
        self.home = home
        self.password = password
        self.port = 0
        self.sessions: list[RemoteSession] = []
        self.connections: set[asyncssh.SSHServerConnection] = set()
        self._keys = keys
        self._acceptor: asyncssh.SSHAcceptor | None = None

    @property
    def known_hosts_line(self) -> str:
        key = self._keys.host.export_public_key().decode().strip()
        return f"[127.0.0.1]:{self.port} {key}\n"

    async def start(self) -> None:
        client_public = self._keys.client.export_public_key().decode()
        self._acceptor = await asyncssh.listen(
            "127.0.0.1",
            0,
            server_factory=lambda: _ServerOwner(self),
            server_host_keys=[self._keys.host],
            authorized_client_keys=(
                asyncssh.import_authorized_keys(client_public) if self.password is None else None
            ),
            process_factory=self._start_session,
            encoding="utf-8",
            errors="replace",
            # PTY를 요청한 세션에서 tty 정규 모드를 흉내 낸다. 줄 길이 한도는 readline처럼 넉넉히.
            line_editor=True,
            max_line_length=65536,
            rdns_lookup=False,
            agent_forwarding=False,
        )
        self.port = self._acceptor.get_port()

    async def aclose(self) -> None:
        """새 접속을 막고, 남은 접속을 끊고, 원격 셸이 모두 정리될 때까지 기다린다."""
        if self._acceptor is not None:
            self._acceptor.close()
        for conn in list(self.connections):
            conn.close()
        for conn in list(self.connections):
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(conn.wait_closed(), 10)
        if self._acceptor is not None:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._acceptor.wait_closed(), 10)
        await asyncio.wait_for(
            asyncio.gather(*(session.finished.wait() for session in self.sessions)), 30
        )

    def _start_session(self, process: asyncssh.SSHServerProcess[Any]) -> Coroutine[Any, Any, None]:
        if process.term_type is None:
            # Switch both the SSH channel and stream reader before they receive stdin.
            # AsyncSSH keeps a separate copy of the encoding for joining buffered reads.
            process.channel.set_encoding(None)
            process._encoding = None
        return self._serve(process)

    async def _serve(self, process: asyncssh.SSHServerProcess[Any]) -> None:
        term_type = process.term_type
        width, height = process.term_size[:2]
        session = RemoteSession(
            username=process.get_extra_info("username"),
            command=process.command,
            term_type=term_type,
            term_size=(width, height) if term_type else None,
        )
        self.sessions.append(session)
        try:
            await self._run(process, session)
        except Exception as exc:  # 진단용으로 남기고 테스트가 확인한다
            session.error = repr(exc)
            raise
        finally:
            session.finished.set()

    async def _run(self, process: asyncssh.SSHServerProcess[Any], session: RemoteSession) -> None:
        env = {**os.environ, **self.shell.env, "HOME": str(self.home)}
        env["TERM"] = session.term_type or "dumb"
        if session.command is not None:
            env[REMOTE_COMMAND_VAR] = session.command
        pty = session.term_type is not None
        options: dict[str, Any] = {
            "stdin": asyncio.subprocess.PIPE,
            "stdout": asyncio.subprocess.PIPE,
            # tty처럼 PTY 세션은 stderr를 같은 화면(stdout)으로 보낸다.
            "stderr": asyncio.subprocess.STDOUT if pty else asyncio.subprocess.PIPE,
            "cwd": self.home,
            "env": env,
            "creationflags": TREE_SPAWN_FLAGS,
            "start_new_session": not IS_WINDOWS,
        }
        launch = self.shell.launch(session.command)
        if isinstance(launch, str):
            proc = await asyncio.create_subprocess_shell(launch, **options)
        else:
            proc = await asyncio.create_subprocess_exec(*launch, **options)
        # 원격 셸과 그 자손(Git Bash의 bin\bash.exe → usr\bin\bash.exe → sleep …)을 함께 정리한다.
        # Windows에서는 아직 일시 중지 상태(TREE_SPAWN_FLAGS)라 반드시 살아 있다.
        session.pid_started = process_start(proc.pid)
        tree = ProcessTree(proc.pid)
        session.pid = proc.pid
        assert proc.stdin is not None and proc.stdout is not None
        pumps = [asyncio.create_task(_pump_out(proc.stdout, process.stdout, text=pty))]
        if proc.stderr is not None:
            pumps.append(asyncio.create_task(_pump_out(proc.stderr, process.stderr, text=pty)))
        feeder = asyncio.create_task(_pump_in(process, proc.stdin, session, text=pty))
        exited = asyncio.create_task(proc.wait())
        closed = asyncio.create_task(process.wait_closed())
        try:
            await asyncio.wait({exited, closed}, return_when=asyncio.FIRST_COMPLETED)
            if exited.done():
                await asyncio.gather(*pumps)
                session.exit_status = exited.result()
                with contextlib.suppress(OSError, asyncssh.Error):
                    await process.stdout.drain()
                    process.exit(session.exit_status)
            else:
                session.client_gone = True
                await asyncio.to_thread(tree.kill)
        finally:
            tree.close()
            tasks: list[asyncio.Task[Any]] = [*pumps, feeder, exited, closed]
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(proc.wait(), 10)


async def _pump_out(
    reader: asyncio.StreamReader, writer: asyncssh.SSHWriter[Any], *, text: bool
) -> None:
    """원격 셸 출력을 채널로 보낸다. `text`면 줄 편집기를 거치도록 UTF-8로 읽어 str로 쓴다."""
    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    gone = False
    while chunk := await reader.read(65536):
        data = decoder.decode(chunk) if text else chunk
        if data and not gone:
            try:
                writer.write(data)
            except (OSError, asyncssh.Error):
                gone = True  # 채널이 닫혔다. 자식이 막히지 않게 파이프는 계속 비운다
    tail = decoder.decode(b"", final=True)
    if text and tail and not gone:
        with contextlib.suppress(OSError, asyncssh.Error):
            writer.write(tail)


async def _pump_in(
    process: asyncssh.SSHServerProcess[Any],
    stdin: asyncio.StreamWriter,
    session: RemoteSession,
    *,
    text: bool,
) -> None:
    try:
        while True:
            try:
                data = await process.stdin.read(65536)
            except asyncssh.TerminalSizeChanged as exc:
                session.term_size = (exc.width, exc.height)
                session.resized.set()
                continue
            except (asyncssh.BreakReceived, asyncssh.SignalReceived):
                session.interrupts += 1
                continue
            if not data:
                break
            stdin.write(data.encode("utf-8") if text else data)
            await stdin.drain()
    except (OSError, asyncssh.Error):
        pass
    finally:
        with contextlib.suppress(OSError):
            stdin.close()


# ---- 클라이언트 격리 ----


@dataclass(frozen=True)
class Launch:
    product: list[str]  # 제품(EnvironmentService)이 만든 argv
    actual: list[str]  # 실제로 실행한 argv(`-F <임시 설정>`만 추가)


def write_client_config(directory: Path, known_hosts: str) -> Path:
    """사용자 설정 대신 쓸 ssh 설정과 known_hosts를 만든다. 설정 파일 경로를 돌려준다."""
    directory.mkdir(parents=True, exist_ok=True)
    known = directory / "known_hosts"
    known.write_text(known_hosts, encoding="utf-8")
    config = directory / "ssh_config"
    lines = [
        "Host *",
        f'  UserKnownHostsFile "{known.as_posix()}"',
        # 없는 파일. %PROGRAMDATA%\ssh\ssh_known_hosts를 읽지 않게 한다.
        f'  GlobalKnownHostsFile "{(directory / "no_global_known_hosts").as_posix()}"',
        # 기본값(ask)보다 엄격하다. 모르는 키에 묻지도, known_hosts에 쓰지도 않는다.
        "  StrictHostKeyChecking yes",
        "  UpdateHostKeys no",
        "  CheckHostIP no",
        "  HashKnownHosts no",
        # 사용자의 에이전트와 ~/.ssh/id_* 대신 제품이 넘긴 `-i` 키만 쓴다.
        "  IdentityAgent none",
        "  IdentitiesOnly yes",
        "  AddKeysToAgent no",
        "  ForwardAgent no",
        "  ControlMaster no",
        "  ControlPath none",
    ]
    config.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return config


def _isolated(spec: LaunchSpec, config: Path, launches: list[Launch]) -> LaunchSpec:
    if spec.shared_ssh is not None:
        return spec
    argv = [spec.argv[0], "-F", str(config), *spec.argv[1:]]
    launches.append(Launch(list(spec.argv), argv))
    return LaunchSpec(argv, spec.shell_family, cwd=spec.cwd, env=dict(spec.env))


def _restrict_to_owner(path: Path) -> None:
    """Win32-OpenSSH는 다른 계정에 권한이 있는 개인 키를 거부한다("UNPROTECTED PRIVATE KEY FILE").

    pytest 임시 폴더는 상속 ACL에 다른 계정이 있을 수 있어 상속을 끊고 현재 사용자만 남긴다.
    """
    if not IS_WINDOWS:
        path.chmod(0o600)
        return
    whoami = subprocess.run(
        ["whoami", "/user", "/fo", "csv", "/nh"], capture_output=True, check=True, timeout=30
    )
    sid = whoami.stdout.decode("utf-8", "replace").strip().split(",")[-1].strip('"')
    subprocess.run(
        ["icacls", str(path), "/inheritance:r", "/grant:r", f"*{sid}:F"],
        capture_output=True,
        check=True,
        timeout=30,
    )


def _fingerprint(directory: Path) -> dict[str, tuple[int, int]] | None:
    """디렉터리와 그 아래 항목의 (크기, 수정 시각). 내용은 읽지 않는다(개인 키가 있을 수 있다)."""
    if not directory.exists():
        return None
    result = {".": (0, directory.stat().st_mtime_ns)}
    for path in sorted(directory.rglob("*")):
        stat = path.stat()
        result[path.relative_to(directory).as_posix()] = (stat.st_size, stat.st_mtime_ns)
    return result


# ---- 프로세스 확인 ----


def _windows_processes() -> dict[int, tuple[int, str]]:
    """pid → (부모 pid, 실행 파일 이름). Toolhelp 스냅샷을 쓴다."""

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


def _posix_processes() -> dict[int, tuple[int, str]]:
    listing = subprocess.run(
        ["ps", "-A", "-o", "pid=,ppid=,comm="], capture_output=True, text=True, check=True
    )
    table: dict[int, tuple[int, str]] = {}
    for line in listing.stdout.splitlines():
        pid, ppid, name = line.split(None, 2)
        table[int(pid)] = (int(ppid), Path(name.strip()).name)
    return table


def processes() -> dict[int, tuple[int, str]]:
    return _windows_processes() if IS_WINDOWS else _posix_processes()


def process_start(pid: int) -> float | None:
    """Windows 프로세스의 시작 시각(epoch 초). 열 수 없으면 None. POSIX에서는 항상 None."""
    if not IS_WINDOWS:
        return None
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
        return times[0].value / 1e7 - 11_644_473_600  # FILETIME(1601년부터 100ns 단위)
    finally:
        kernel32.CloseHandle(handle)


# pid → 시작 시각. Windows는 pid를 금방 재사용하고, 부모가 죽어도 자식의 부모 pid를 그대로 두므로
# pid만으로는 "같은 프로세스"나 "그 자식"을 판별할 수 없다.
Tracked = dict[int, float | None]


def track(pids: set[int]) -> Tracked:
    return {pid: process_start(pid) for pid in pids}


def _is_same(pid: int, started: float | None) -> bool:
    if not IS_WINDOWS:
        return True  # POSIX: 고아는 init으로 옮겨지고 pid 재사용도 느리다
    return started is not None and process_start(pid) == started


def _started_since(pid: int, started: float | None) -> bool:
    if not IS_WINDOWS:
        return True
    child = process_start(pid)
    return started is not None and child is not None and child >= started


def ssh_client_pids(exclude: Tracked | None = None) -> Tracked:
    """이 테스트 프로세스가 직접 띄운 ssh 클라이언트(ConPTY와 ExecService 모두 자식으로 띄운다)."""
    me = os.getpid()
    names = {"ssh.exe", "ssh"}
    found = {pid for pid, (parent, name) in processes().items() if parent == me and name in names}
    return track(found - set(exclude or {}))


def alive_among(tracked: Tracked) -> set[int]:
    """추적 중인 프로세스와, 그 뒤에 시작한 직계 자식 중 살아 있는 것."""
    alive: set[int] = set()
    for pid, (parent, _) in processes().items():
        same = pid in tracked and _is_same(pid, tracked[pid])
        if same or (parent in tracked and _started_since(pid, tracked[parent])):
            alive.add(pid)
    return alive


async def wait_until_gone(tracked: Tracked, *, timeout: float = 15.0) -> set[int]:  # noqa: ASYNC109
    """프로세스가 사라질 때까지 기다린다. 남은 pid를 돌려준다."""
    deadline = time.monotonic() + timeout
    # 다른 프로세스의 종료는 알림을 받을 수단이 없어 폴링한다.
    while (left := await asyncio.to_thread(alive_among, tracked)) and time.monotonic() < deadline:  # noqa: ASYNC110
        await asyncio.sleep(0.2)
    return left


def _describe(pids: set[int]) -> list[str]:
    table = processes()
    return [f"{table.get(pid, (0, '?'))[1]}({pid})" for pid in sorted(pids)]


def free_port() -> int:
    """아무도 듣지 않는 포트. 잠깐 바인드했다가 닫는다."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


# ---- 서비스 하네스 ----


@dataclass
class SshStudio:
    """`create_services`로 만든 실제 Service API와 테스트 서버."""

    services: StudioServices
    server: SshServer
    host: SshHost
    keys: SshKeys
    client_dir: Path
    launches: list[Launch]

    @property
    def environment_id(self) -> str:
        return f"ssh:{self.host.id}"

    def add_host(self, *, port: int, name: str = "other") -> str:
        """같은 키로 다른 포트에 접속하는 호스트를 등록하고 환경 id를 돌려준다."""
        host = self.services.environments.create_ssh_host(
            SshHostSpec(
                name=name,
                host="127.0.0.1",
                port=port,
                user=SSH_USER,
                identity_file=str(self.keys.client_path),
                remote_shell=self.server.shell.family,
            )
        )
        return f"ssh:{host.id}"

    @property
    def config_path(self) -> Path:
        return self.client_dir / "ssh_config"

    def trust_other_host_key(self) -> None:
        """임시 known_hosts의 서버 키를 다른 키로 바꾼다(호스트 키 검사가 살아 있는지 확인용)."""
        other = asyncssh.generate_private_key("ssh-ed25519").export_public_key().decode().strip()
        line = f"[127.0.0.1]:{self.server.port} {other}\n"
        (self.client_dir / "known_hosts").write_text(line, encoding="utf-8")

    @staticmethod
    def ssh_clients(exclude: Tracked | None = None) -> Tracked:
        """이 프로세스가 띄운 ssh 클라이언트 중 `exclude`에 없는 것."""
        return ssh_client_pids(exclude)

    @staticmethod
    async def wait_gone(tracked: Tracked) -> set[int]:
        """프로세스(와 그 뒤에 시작한 직계 자식)가 사라질 때까지 기다린다. 남은 pid를 돌려준다."""
        return await wait_until_gone(tracked)

    @staticmethod
    def unused_port() -> int:
        return free_port()

    async def open(self, environment_id: str | None = None) -> Terminal:
        """SSH 터미널을 연다(기본 120x30). 기본값은 테스트 서버의 호스트다."""
        return await self.services.terminals.create(environment_id or self.environment_id)

    def say(self, head: str, tail: str) -> str:
        """`head + tail`을 출력하는 원격 셸 명령. 되울린 명령에는 합친 글자가 나타나지 않는다."""
        family = self.server.shell.family
        if family == "posix":
            return f"echo {head}''{tail}"
        if family == "powershell":
            return f"Write-Output ('{head}' + '{tail}')"
        return f"echo {head}^{tail}"

    async def ready(self) -> Terminal:
        """SSH 터미널을 열고 원격 셸이 명령을 받을 때까지 기다린다."""
        terminal = await self.open()
        command = self.say("ready_", "mark") + "\r"
        await self.services.terminals.write_user_input(terminal.id, command)
        await self.wait_screen(terminal.id, "ready_mark")
        return terminal

    async def wait_screen(
        self,
        terminal_id: str,
        needle: str,
        *,
        timeout: float = WAIT,  # noqa: ASYNC109
    ) -> str:
        """화면 텍스트(ANSI 제거)에 `needle`이 나타날 때까지 출력 이벤트를 기다린다."""
        terminals = self.services.terminals
        subscription = terminals.subscribe(terminal_id)
        try:
            async with asyncio.timeout(timeout):
                while True:
                    text = terminals.read_output(terminal_id, lines=400)
                    if needle in text:
                        return text
                    if await subscription.get() is None:
                        raise AssertionError(f"터미널이 닫혔다. {needle!r} 없음:\n{text}")
        except TimeoutError:
            text = terminals.read_output(terminal_id, lines=60)
            raise AssertionError(f"{timeout}초 안에 {needle!r}가 나오지 않았다:\n{text}") from None
        finally:
            subscription.close()

    async def wait_state(
        self,
        terminal_id: str,
        predicate: Callable[[Terminal], bool],
        *,
        timeout: float = WAIT,  # noqa: ASYNC109
    ) -> Terminal:
        """`predicate`를 만족하는 상태 이벤트를 기다린다. 구독 직후의 현재 상태도 포함한다."""
        subscription = self.services.terminals.subscribe(terminal_id)
        try:
            async with asyncio.timeout(timeout):
                async for event in subscription:
                    if isinstance(event, StateEvent) and predicate(event.terminal):
                        return event.terminal
        except TimeoutError:
            current = self.services.terminals.get(terminal_id)
            raise AssertionError(f"{timeout}초 안에 기대한 상태가 되지 않았다: {current}") from None
        finally:
            subscription.close()
        raise AssertionError("터미널이 닫혔다")


# ---- fixture ----


@pytest.fixture(scope="session", autouse=True)
def real_ssh_dir_untouched() -> Iterator[None]:
    """테스트가 사용자의 실제 ~/.ssh에 파일을 만들거나 고치지 않았는지 세션 끝에 확인한다."""
    before = _fingerprint(REAL_SSH_DIR)
    yield
    assert _fingerprint(REAL_SSH_DIR) == before, f"{REAL_SSH_DIR}가 바뀌었다"


@pytest.fixture(autouse=True)
def hang_watchdog() -> Iterator[None]:
    """테스트가 멈추면 스택을 찍고 프로세스를 끝낸다(무한 대기 방지의 마지막 수단)."""
    faulthandler.dump_traceback_later(300, exit=True)
    yield
    faulthandler.cancel_dump_traceback_later()


@pytest.fixture(scope="session")
def ssh_keys(tmp_path_factory: pytest.TempPathFactory) -> Iterator[SshKeys]:
    directory = tmp_path_factory.mktemp("ssh-keys")
    host = asyncssh.generate_private_key("ssh-ed25519")
    client = asyncssh.generate_private_key("ssh-ed25519", comment="ssd-studio-e2e")
    path = directory / "id_ed25519"
    client.write_private_key(path)
    client.write_public_key(directory / "id_ed25519.pub")
    _restrict_to_owner(path)
    try:
        yield SshKeys(host, client, path)
    finally:
        # pytest는 최근 임시 폴더를 남겨 두므로 키는 직접 지운다.
        shutil.rmtree(directory, ignore_errors=True)


@pytest.fixture(params=["posix"])
def remote_family(request: pytest.FixtureRequest) -> ShellFamily:
    """원격 셸 종류. 다른 셸이 필요한 테스트는 indirect parametrize로 바꾼다."""
    return request.param


@pytest.fixture
def ssh_password(request: pytest.FixtureRequest) -> str | None:
    return getattr(request, "param", None)


@pytest.fixture
async def ssh_server(
    remote_family: ShellFamily, ssh_keys: SshKeys, tmp_path: Path, ssh_password: str | None
) -> AsyncIterator[SshServer]:
    shell = remote_shell(remote_family)
    if shell is None:
        pytest.skip(f"원격 셸({remote_family})이 없다")
    home = tmp_path / "remote-home"
    home.mkdir()
    server = SshServer(shell, ssh_keys, home, ssh_password)
    await server.start()
    try:
        yield server
    finally:
        await server.aclose()
        remote: Tracked = {}
        for session in server.sessions:
            remote.update(session.process)
        left = await wait_until_gone(remote)
        assert not left, f"원격 셸 프로세스가 남아 있다: {_describe(left)}"
        errors = [s.error for s in server.sessions if s.error]
        assert not errors, f"서버 세션 처리 오류: {errors}"


@pytest.fixture
async def studio(
    ssh_server: SshServer,
    ssh_keys: SshKeys,
    tmp_path: Path,
    detected: _Detected,
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[SshStudio]:
    """실제 Service API. SSH 호스트 하나(`ssh_server`)를 등록해 둔다."""
    monkeypatch.setattr(environments_module, "detect_local", lambda: detected)
    client_dir = tmp_path / "ssh-client"
    config = write_client_config(client_dir, ssh_server.known_hosts_line)
    launches: list[Launch] = []
    original_terminal = EnvironmentService.terminal_launch
    original_exec = EnvironmentService.exec_launch

    def terminal_launch(
        self: EnvironmentService, environment_id: str, cwd: str | None
    ) -> tuple[Environment, LaunchSpec]:
        environment, spec = original_terminal(self, environment_id, cwd)
        if environment_id.startswith("ssh:"):
            spec = _isolated(spec, config, launches)
        return environment, spec

    def exec_launch(
        self: EnvironmentService, environment_id: str, command: str, cwd: str | None
    ) -> LaunchSpec:
        spec = original_exec(self, environment_id, command, cwd)
        return _isolated(spec, config, launches) if environment_id.startswith("ssh:") else spec

    original_command = EnvironmentService.command_terminal_launch
    original_query = EnvironmentService.ssh_disk_query_launch
    original_deploy = EnvironmentService.deployment_launch

    def command_terminal_launch(
        self: EnvironmentService, environment_id: str, command: str, cwd: str | None
    ) -> tuple[Environment, LaunchSpec]:
        environment, spec = original_command(self, environment_id, command, cwd)
        if environment_id.startswith("ssh:"):
            spec = _isolated(spec, config, launches)
        return environment, spec

    def ssh_disk_query_launch(
        self: EnvironmentService, environment_id: str, command: str
    ) -> tuple[Environment, LaunchSpec]:
        environment, spec = original_query(self, environment_id, command)
        return environment, _isolated(spec, config, launches)

    def deployment_launch(
        self: EnvironmentService, environment_id: str, command: str, *, terminal: bool = False
    ) -> tuple[Environment, LaunchSpec]:
        environment, spec = original_deploy(self, environment_id, command, terminal=terminal)
        return environment, _isolated(spec, config, launches)

    # create_services 전에 바꿔야 TerminalService가 바뀐 메서드를 받는다.
    monkeypatch.setattr(EnvironmentService, "terminal_launch", terminal_launch)
    monkeypatch.setattr(EnvironmentService, "exec_launch", exec_launch)
    monkeypatch.setattr(EnvironmentService, "command_terminal_launch", command_terminal_launch)
    monkeypatch.setattr(EnvironmentService, "ssh_disk_query_launch", ssh_disk_query_launch)
    monkeypatch.setattr(EnvironmentService, "deployment_launch", deployment_launch)
    services = create_services(tmp_path / "data")
    host = services.environments.create_ssh_host(
        SshHostSpec(
            name="e2e",
            host="127.0.0.1",
            port=ssh_server.port,
            user=SSH_USER,
            identity_file=str(ssh_keys.client_path),
            remote_shell=ssh_server.shell.family,
        )
    )
    baseline = await asyncio.to_thread(ssh_client_pids)
    try:
        yield SshStudio(services, ssh_server, host, ssh_keys, client_dir, launches)
    finally:
        await services.aclose()
        left = await wait_until_gone(await asyncio.to_thread(ssh_client_pids, baseline))
        assert not left, f"ssh 클라이언트가 남아 있다: {_describe(left)}"
