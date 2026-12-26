"""서브프로세스 공통 도우미: 창 숨김, 출력 디코딩, 프로세스 트리 종료."""

from __future__ import annotations

import codecs
import contextlib
import functools
import logging
import os
import re
import signal
import subprocess
import sys
import threading
from collections.abc import Iterable, Mapping, Sequence

from ssd_studio.errors import InvalidRequestError

_LOG = logging.getLogger(__name__)

# 콘솔 없이 실행된 서버에서 자식 셸이 빈 콘솔 창을 띄우지 않게 한다. 자식은 숨은 새 콘솔을 받는다.
NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
# ProcessTree로 관리할 프로세스의 생성 플래그. Windows에서는 Job에 넣기 전에 자식을 만들지 못하게
# 일시 중지 상태로 띄운다(Git Bash의 bin\bash.exe는 시작하자마자 실제 bash를 띄운다).
_CREATE_SUSPENDED = 0x00000004  # subprocess 모듈에 상수가 없다
TREE_SPAWN_FLAGS = NO_WINDOW | _CREATE_SUSPENDED if sys.platform == "win32" else 0


_ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


class ProtectedEnv:
    """자식 프로세스 환경에서 뺄 변수 이름 목록(Provider API 키 등).

    EnvironmentService(터미널·exec)와 ProjectService(git, 저장소 hook이 실행된다)가 같은 객체를
    공유한다. 읽기는 락 없이 튜플 참조를 읽는다(교체는 원자적).
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._names: tuple[str, ...] = ()

    @property
    def names(self) -> tuple[str, ...]:
        return self._names

    def set(self, names: Iterable[str]) -> None:
        """목록 전체를 바꾼다. 이름이 하나라도 잘못되면 이전 목록을 유지한다."""
        cleaned: list[str] = []
        for name in names:
            if not isinstance(name, str) or not _ENV_NAME.fullmatch(name):
                raise InvalidRequestError(f"환경 변수 이름이 올바르지 않다: {name!r}")
            if name not in cleaned:
                cleaned.append(name)
        with self._lock:
            self._names = tuple(cleaned)


def child_env(
    extra: Mapping[str, str], unset: Iterable[str], *, base: Mapping[str, str] | None = None
) -> dict[str, str]:
    """자식 프로세스 환경: 상속 환경(`base`, 기본 os.environ)에서 `unset`을 빼고 `extra`를
    덧붙인다(`extra`에 명시한 값이 우선). Windows는 이름의 대소문자를 무시한다.

    상속한 `WSLENV`에 든 같은 이름도 빼서 WSL 안으로 넘어가지 않게 한다. SSH는 로컬 환경을 넘기지
    않지만 `SendEnv` 설정이 있을 수 있어 ssh 프로세스 환경에서 빼는 것으로 충분하다.
    """
    source = os.environ if base is None else base
    fold = str.upper if sys.platform == "win32" else str
    overrides = {fold(name) for name in extra}
    blocked = ({fold(name) for name in unset} | {fold("SDS_TOKEN")}) - overrides
    # Windows에서 대소문자만 다른 같은 변수가 둘 남지 않게 덮어쓸 이름도 함께 뺀다.
    dropped = blocked | overrides
    env = {key: value for key, value in source.items() if fold(key) not in dropped}
    if blocked:
        for key in [k for k in env if fold(k) == "WSLENV"]:
            kept = [
                entry
                for entry in env[key].split(":")
                if entry and fold(entry.split("/", 1)[0]) not in blocked
            ]
            if kept:
                env[key] = ":".join(kept)
            else:
                del env[key]
    env.update(extra)
    return env


@functools.cache
def legacy_encoding() -> str | None:
    """UTF-8이 아닌 출력을 읽을 대체 인코딩.

    Windows 콘솔 프로그램은 OEM 코드 페이지(한국어 949)로 출력한다.
    """
    if sys.platform != "win32":
        return None
    import ctypes

    try:
        name = f"cp{ctypes.windll.kernel32.GetOEMCP()}"
        codecs.lookup(name)
    except (OSError, LookupError):
        return None
    return name


def decode_output(data: bytes, *, partial_tail: bool = False) -> str:
    """UTF-8로 읽고, 깨지는 줄만 OEM 코드 페이지로 다시 읽는다. 줄바꿈은 `\\n`으로 맞춘다.

    셸은 UTF-8로 출력하게 맞추지만(environments 참고) 콘솔 코드 페이지를 무시하는 프로그램이
    있어 줄 단위로 판별한다. 휴리스틱이므로 OEM 바이트가 우연히 올바른 UTF-8이면(예: CP949의
    "첫째") UTF-8로 잘못 읽는다.
    `partial_tail`이면 마지막 줄 끝의 잘린 UTF-8 바이트를 버린다(출력 상한으로 자른 경우).
    """
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        fallback = legacy_encoding()
        lines = data.splitlines(keepends=True)
        parts: list[str] = []
        for index, line in enumerate(lines):
            last = index == len(lines) - 1
            parts.append(_decode_line(line, fallback, partial=partial_tail and last))
        text = "".join(parts)
    return text.replace("\r\n", "\n")


def _decode_line(line: bytes, fallback: str | None, *, partial: bool) -> str:
    try:
        if partial:
            return codecs.getincrementaldecoder("utf-8")().decode(line, final=False)
        return line.decode("utf-8")
    except UnicodeDecodeError:
        pass
    if fallback is not None:
        try:
            return line.decode(fallback)
        except UnicodeDecodeError:
            pass
    return line.decode("utf-8", errors="replace")


def run_quiet(
    argv: Sequence[str],
    *,
    cwd: str | os.PathLike[str] | None = None,
    env: Mapping[str, str] | None = None,
    timeout: float = 30.0,
) -> subprocess.CompletedProcess[bytes]:
    """짧은 조회용 동기 실행. stdin은 막고 출력은 바이트로 받는다. 실행 파일이 없으면 OSError."""
    return subprocess.run(
        list(argv),
        cwd=cwd,
        env=dict(env) if env is not None else None,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=timeout,
        creationflags=NO_WINDOW,
        check=False,
    )


class ProcessTree:
    """한 프로세스와 그 자손을 함께 종료하기 위한 핸들.

    Windows: `TREE_SPAWN_FLAGS`(일시 중지)로 띄운 프로세스를 Job 객체(KILL_ON_JOB_CLOSE)에 넣은 뒤
    재개한다. 고아가 된 손자까지 정리되고 서버가 죽어도 함께 종료된다. Job을 만들 수 없는
    환경에서는 `taskkill /T /F`로 대신한다(이미 끝난 부모 아래의 고아는 놓친다).
    POSIX: `start_new_session=True`로 띄운 프로세스 그룹 전체에 SIGKILL을 보낸다.
    """

    def __init__(self, pid: int, *, suspended: bool = True, require_job: bool = False) -> None:
        """Windows에서 일시 중지로 시작한 프로세스만 재개한다. 재개하지 못하면 OSError."""
        self.pid = pid
        self._job_lock = threading.RLock()
        self._closed = False
        self._job: int | None = None
        if sys.platform == "win32":
            self._job = _win_job_for(pid)
            if require_job and self._job is None:
                raise OSError("프로세스 트리를 Windows Job에 할당하지 못했습니다.")
            if suspended:
                try:
                    _win_resume(pid)
                except OSError:
                    self.close()
                    raise

    def kill(self) -> None:
        if sys.platform == "win32":
            with self._job_lock:
                if self._closed:
                    return
                if self._job is not None:
                    if not _win_terminate_job(self._job):
                        self.close()
                    return
            try:
                run_quiet(["taskkill", "/T", "/F", "/PID", str(self.pid)], timeout=15)
            except (OSError, subprocess.TimeoutExpired):
                _LOG.warning("taskkill 실패 (pid %s)", self.pid)
        else:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(self.pid, signal.SIGKILL)

    def close(self) -> None:
        """핸들을 닫는다. Windows에서는 Job에 남은 프로세스도 이때 종료된다."""
        if sys.platform == "win32":
            with self._job_lock:
                self._closed = True
                if self._job is not None:
                    _win_close(self._job)
                    self._job = None
        else:
            # 명령이 끝난 뒤 남은 백그라운드 자손도 정리해 Windows와 동작을 맞춘다.
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(self.pid, signal.SIGKILL)


if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    _kernel32.CreateJobObjectW.argtypes = (wintypes.LPVOID, wintypes.LPCWSTR)
    _kernel32.OpenProcess.restype = wintypes.HANDLE
    _kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    _kernel32.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
    _kernel32.SetInformationJobObject.argtypes = (
        wintypes.HANDLE,
        ctypes.c_int,
        wintypes.LPVOID,
        wintypes.DWORD,
    )
    _kernel32.TerminateJobObject.argtypes = (wintypes.HANDLE, wintypes.UINT)
    _kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)

    class _BasicLimit(ctypes.Structure):
        _fields_ = (
            ("PerProcessUserTimeLimit", ctypes.c_int64),
            ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        )

    class _IoCounters(ctypes.Structure):
        _fields_ = tuple((name, ctypes.c_uint64) for name in ("r", "w", "o", "rb", "wb", "ob"))

    class _ExtendedLimit(ctypes.Structure):
        _fields_ = (
            ("BasicLimitInformation", _BasicLimit),
            ("IoInfo", _IoCounters),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        )

    _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
    _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
    _PROCESS_TERMINATE = 0x0001
    _PROCESS_SET_QUOTA = 0x0100
    _PROCESS_SUSPEND_RESUME = 0x0800

    _ntdll = ctypes.WinDLL("ntdll")
    _ntdll.NtResumeProcess.restype = ctypes.c_long
    _ntdll.NtResumeProcess.argtypes = (wintypes.HANDLE,)

    def _win_job_for(pid: int) -> int | None:
        job = _kernel32.CreateJobObjectW(None, None)
        if not job:
            return None
        info = _ExtendedLimit()
        info.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        ok = _kernel32.SetInformationJobObject(
            job, _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION, ctypes.byref(info), ctypes.sizeof(info)
        )
        process = _kernel32.OpenProcess(_PROCESS_SET_QUOTA | _PROCESS_TERMINATE, False, pid)
        if ok and process:
            ok = _kernel32.AssignProcessToJobObject(job, process)
        if process:
            _kernel32.CloseHandle(process)
        if not ok or not process:
            _kernel32.CloseHandle(job)
            return None
        return int(job)

    def _win_resume(pid: int) -> None:
        # 공개 API로는 Popen이 닫아 버린 주 스레드 핸들을 얻을 수 없다. psutil과 같이
        # NtResumeProcess로 프로세스의 모든 스레드를 재개한다.
        process = _kernel32.OpenProcess(_PROCESS_SUSPEND_RESUME, False, pid)
        if not process:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            status = _ntdll.NtResumeProcess(process)
        finally:
            _kernel32.CloseHandle(process)
        if status < 0:
            raise OSError(f"NtResumeProcess 실패 (0x{status & 0xFFFFFFFF:08x})")

    def _win_terminate_job(job: int) -> bool:
        return bool(_kernel32.TerminateJobObject(job, 1))

    def _win_close(handle: int) -> None:
        _kernel32.CloseHandle(handle)
