"""Short-lived Win32 process handles for a single exclusive WebView2 environment."""

from __future__ import annotations

import ctypes
import os
import time
from collections.abc import Callable
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ssd_studio import __version__


def processes(environment: Any) -> list[tuple[str, int]]:
    return [(str(p.Kind), int(p.ProcessId)) for p in environment.GetProcessInfos()]


def unique(items: list[tuple[str, int]], kind: str) -> int | None:
    ids = [pid for role, pid in items if role == kind]
    return ids[0] if len(ids) == 1 and ids[0] > 0 else None


@dataclass(frozen=True)
class Identity:
    parent: int
    created: int
    image: str


@contextmanager
def _open(pid: int, *, terminate: bool = False):
    import win32api  # pyright: ignore[reportMissingImports]

    # SYNCHRONIZE | PROCESS_QUERY_LIMITED_INFORMATION, optionally PROCESS_TERMINATE.
    handle: Any = win32api.OpenProcess(0x101000 | int(terminate), False, pid)
    try:
        yield handle
    finally:
        handle.Close()


def _identity(handle: Any) -> Identity:
    kernel = ctypes.WinDLL("kernel32")
    process = ctypes.c_void_p(int(handle))
    # PROCESS_BASIC_INFORMATION ends with UniqueProcessId, InheritedFromUniqueProcessId.
    basic = (ctypes.c_size_t * 6)()
    if ctypes.WinDLL("ntdll").NtQueryInformationProcess(
        process, 0, basic, ctypes.sizeof(basic), None
    ):
        raise OSError
    path = ctypes.create_unicode_buffer(32768)
    size = ctypes.c_ulong(len(path))
    times = [ctypes.c_ulonglong() for _ in range(4)]
    if not kernel.QueryFullProcessImageNameW(process, 0, path, ctypes.byref(size)):
        raise OSError
    if not kernel.GetProcessTimes(process, *(ctypes.byref(t) for t in times)):
        raise OSError
    if kernel.WaitForSingleObject(process, 0) != 258:  # WAIT_TIMEOUT = still running
        raise OSError
    return Identity(basic[5], times[0].value, os.path.normcase(path.value))


def _terminate(handle: Any) -> None:
    import win32api  # pyright: ignore[reportMissingImports]

    win32api.TerminateProcess(handle, 1)


def _gpu_switch(handle: Any) -> bool:
    """Independently check the role on the pinned handle, even if the SDK cache is stale."""
    import win32api  # pyright: ignore[reportMissingImports]

    # ProcessCommandLineInformation returns a UNICODE_STRING inside this buffer.
    # Reject unsupported layouts. Never log or propagate the command line.
    buf = ctypes.create_string_buffer(65536 + 32)
    if ctypes.WinDLL("ntdll").NtQueryInformationProcess(
        ctypes.c_void_p(int(handle)), 60, buf, len(buf), None
    ):
        return False
    length = ctypes.c_ushort.from_buffer(buf).value
    start = ctypes.c_size_t.from_buffer(buf, ctypes.sizeof(ctypes.c_void_p)).value
    if not length or length % 2 or not 0 <= start - ctypes.addressof(buf) <= len(buf) - length:
        return False
    argv = win32api.CommandLineToArgv(ctypes.wstring_at(start, length // 2))
    return [s for s in argv if s.startswith("--type=")] == ["--type=gpu-process"]


def restart_gpu(core: Any, profile: Path, expected: int, active: Callable[[], bool]) -> str:
    """Run on the STA. No waits, system process enumeration or PID-based kill."""
    env = core.Environment
    browser = int(core.BrowserProcessId)
    host = os.getpid()

    def matches() -> bool:
        items = processes(env)
        return (
            browser == int(core.BrowserProcessId) == unique(items, "Browser")
            and expected == unique(items, "Gpu")
            and Path(str(env.UserDataFolder)) == profile
            and all(pid != expected or role == "Gpu" for role, pid in items)
        )

    # Windows FILETIME in 100 ns units. Reject a PID born after the SDK lookup began.
    cutoff = time.time_ns() // 100 + 116444736000000000
    if len({browser, expected, host}) != 3 or not matches():
        return "wrong-environment"
    with _open(host) as owner, _open(browser) as parent, _open(expected, terminate=True) as child:
        studio, web, gpu = _identity(owner), _identity(parent), _identity(child)
        if not (
            web.parent == host
            and gpu.parent == browser
            and studio.created <= web.created <= gpu.created <= cutoff
            and web.image == gpu.image
            and Path(web.image).name == "msedgewebview2.exe"
            and _gpu_switch(child)
        ):
            return "wrong-process"
        if not matches() or _identity(parent) != web or _identity(child) != gpu or not active():
            return "changed-or-stopping"
        _terminate(child)
    return "requested"


def diagnostics(items: list[tuple[str, int]]) -> dict[str, Any]:
    import win32api  # pyright: ignore[reportMissingImports]
    import win32process  # pyright: ignore[reportMissingImports]

    info: dict[str, Any] = {"studio": __version__, "processes": items}
    with suppress(Exception):
        info["available_mb"] = win32api.GlobalMemoryStatusEx()["AvailPhys"] >> 20
        # PERFORMANCE_INFORMATION: cb, ten SIZE_Ts (CommitTotal first), three DWORDs.
        data = (ctypes.c_size_t * 14)()
        if ctypes.WinDLL("psapi").GetPerformanceInfo(data, ctypes.sizeof(data)):
            info["commit_mb"] = data[1] * data[10] >> 20
    rss = {}
    for _, pid in [("Studio", os.getpid()), *items]:
        with suppress(Exception), _open(pid) as handle:
            rss[pid] = win32process.GetProcessMemoryInfo(handle)["WorkingSetSize"] >> 20
    info["working_set_mb"] = rss
    return info
