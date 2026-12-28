"""Windows ZIP 업데이트의 프로세스 인계와 기존 바로가기 연결."""

from __future__ import annotations

import ctypes
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager, suppress
from pathlib import Path
from time import monotonic, sleep

from ssd_studio import __version__
from ssd_studio.errors import ConflictError, UnavailableError
from ssd_studio.services.updates import (
    EXE_NAME,
    VerifiedRelease,
    read_json,
    version_key,
    write_json,
)

CONSOLE_EXE_NAME = "ssd-studio-console.exe"
WORKER_ARG = "--ssd-studio-update-worker"
TRIAL_ENV = "SSD_STUDIO_UPDATE_TRIAL"
_CONSOLE_OPTIONS = frozenset({"--browser", "--no-browser", "--dev", "--version", "--help", "-h"})
_STARTUP_SECONDS = 60
_SHUTDOWN_SECONDS = 60
_HANDOFF_SECONDS = 15


@contextmanager
def _lock(path: Path) -> Iterator[None]:
    import msvcrt

    with path.open("a+b") as handle:
        handle.seek(0)
        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            raise ConflictError(
                "같은 데이터 디렉터리에서 SSD Studio가 실행 중이거나 업데이트 중입니다."
            ) from exc
        yield


def last_failure(data_dir: Path) -> dict[str, object]:
    return read_json(data_dir / "updates" / "failure.json")


def _active(root: Path) -> Path:
    return root / "active.json"


def _executable() -> Path:
    executable = Path(sys.executable).resolve()
    if executable.name.lower() == CONSOLE_EXE_NAME:
        return executable.with_name(EXE_NAME)
    return executable


def select_executable(executable: Path, options: list[str]) -> Path:
    if _CONSOLE_OPTIONS.intersection(options):
        console = executable.with_name(CONSOLE_EXE_NAME)
        if console.is_file():
            return console
    return executable


class Trial:
    def __init__(self, directory: Path) -> None:
        self.directory = directory

    def ready(self) -> None:
        write_json(self.directory / "startup.json", {"version": __version__})

    def fail(self, reason: str) -> None:
        with suppress(OSError):
            write_json(self.directory / "startup.json", {"reason": reason})


class UpdateLauncher:
    def __init__(self, data_dir: Path, options: list[str], trial: Trial | None) -> None:
        self.root = data_dir / "updates"
        self.options = ["--data-dir", str(data_dir), *options]
        self.trial = trial
        self.handoff: Path | None = None
        self.services_stopped = False

    def desktop_command(self) -> list[str]:
        return [str(_executable()), *self.options]

    @contextmanager
    def launch(self) -> Iterator[Path | None]:
        """Runs the local version under the instance lock, or yields the verified redirect."""
        self.root.mkdir(parents=True, exist_ok=True)
        if self.trial is not None:
            # The worker holds the launch gate until the trial has reported its result.
            with _lock(self.root / "instance.lock"):
                yield None
            return
        with ExitStack() as stack:
            with _lock(self.root / "launch.lock"):
                stack.enter_context(_lock(self.root / "instance.lock"))
                state = read_json(_active(self.root))
            current = _executable()
            # A taskbar pin can point to an intermediate version in this update chain.
            installed = (
                VerifiedRelease.load(self.root, current.parent.parent.name) if state else None
            )
            if state.get("anchor") == str(current) or (
                installed is not None and installed.executable == current
            ):
                target = VerifiedRelease.load(self.root, state.get("release"))
                if (
                    target is not None
                    and target.executable != current
                    and version_key(target.version) > version_key(__version__)
                ):
                    try:
                        executable = target.verify()
                    except (OSError, UnavailableError):
                        _report_failure(self.root, "활성 업데이트 파일을 확인할 수 없습니다.")
                    else:
                        stack.close()
                        yield executable
                        return
                elif target is None:
                    _report_failure(self.root, "활성 업데이트 폴더를 찾을 수 없습니다.")
            yield None

    def start(self, release: VerifiedRelease) -> Callable[[], None]:
        if self.handoff is not None:
            raise ConflictError(
                "SSD Studio 업데이트를 이미 적용 중입니다.", code="update_in_progress"
            )
        release.verify()
        active = read_json(_active(self.root))
        current = VerifiedRelease.load(self.root, active.get("release"))
        anchor = active.get("anchor") if current and current.executable == _executable() else None
        directory = Path(tempfile.mkdtemp(prefix="handoff-", dir=self.root))
        worker = None

        def cancel() -> None:
            if worker is not None and worker.poll() is None:
                worker.kill()
                worker.wait()
            shutil.rmtree(directory, ignore_errors=True)
            self.handoff = None

        try:
            write_json(
                directory / "request.json",
                {
                    "release": release.directory.name,
                    "anchor": anchor if isinstance(anchor, str) else str(_executable()),
                    "options": self.options,
                },
            )
            worker = subprocess.Popen(
                [sys.executable, WORKER_ARG, str(directory), str(os.getpid())],
                creationflags=subprocess.CREATE_NO_WINDOW,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            deadline = monotonic() + _HANDOFF_SECONDS
            while monotonic() < deadline and worker.poll() is None:
                if (directory / "waiting").is_file():
                    self.handoff = directory
                    return cancel
                sleep(0.05)
            raise UnavailableError(
                f"업데이트 런처가 인계를 시작하지 못했습니다. 로그: {_log_path(self.root)}"
            )
        finally:
            if self.handoff is None:
                cancel()

    def finish(self, exit_code: int) -> None:
        if self.handoff is not None and self.services_stopped and exit_code == 0:
            with suppress(OSError):
                (self.handoff / "stopped").touch()


def _log_path(root: Path) -> Path:
    return root.parent / "logs" / "update.log"


def _report_failure(root: Path, reason: str) -> str:
    log = _log_path(root)
    with suppress(OSError):
        log.parent.mkdir(parents=True, exist_ok=True)
        with log.open("a", encoding="utf-8") as output:
            output.write(f"{reason}\n")
    with suppress(OSError):
        write_json(root / "failure.json", {"reason": reason, "log_path": str(log)})
    return f"{reason}\n\n로그: {log}"


@contextmanager
def _parent(pid: int) -> Iterator[tuple[ctypes.WinDLL, int]]:
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel.OpenProcess(0x100000 | 0x1000, False, pid)
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        yield kernel, handle
    finally:
        kernel.CloseHandle(handle)


def _wait_for_parent(directory: Path, pid: int) -> str | None:
    from ctypes import wintypes

    with _parent(pid) as (kernel, handle):
        (directory / "waiting").touch()
        if kernel.WaitForSingleObject(handle, _SHUTDOWN_SECONDS * 1000) != 0:
            return "기존 SSD Studio가 종료되는 데 시간이 초과되었습니다."
        code = wintypes.DWORD()
        if (
            not kernel.GetExitCodeProcess(handle, ctypes.byref(code))
            or code.value != 0
            or not (directory / "stopped").is_file()
        ):
            return "기존 SSD Studio가 서비스를 정상적으로 종료하지 못했습니다."
    return None


def _spawn(
    executable: Path, options: list[str], trial: Path | None = None
) -> subprocess.Popen[bytes]:
    env = os.environ.copy()
    if trial is not None:
        env[TRIAL_ENV] = str(trial)
    executable = select_executable(executable, options)
    return subprocess.Popen(
        [str(executable), *options],
        env=env,
        creationflags=subprocess.CREATE_NEW_CONSOLE
        if _CONSOLE_OPTIONS.intersection(options)
        else 0,
    )


def _start_and_wait(
    directory: Path,
    executable: Path,
    options: list[str],
    version: str,
    on_ready: Callable[[], None] | None = None,
) -> None:
    startup = directory / "startup.json"
    startup.unlink(missing_ok=True)
    process = _spawn(executable, options, directory)
    ready = False
    try:
        deadline = monotonic() + _STARTUP_SECONDS
        while monotonic() < deadline:
            status = read_json(startup)
            reason = status.get("reason")
            if isinstance(reason, str):
                raise UnavailableError(reason)
            code = process.poll()
            if code is not None:
                raise UnavailableError(f"Studio가 시작 중 종료되었습니다 (종료 코드 {code}).")
            if status.get("version") == version:
                if on_ready is not None:
                    on_ready()
                ready = True
                return
            sleep(0.1)
        raise UnavailableError("Studio의 시작을 확인하는 데 시간이 초과되었습니다.")
    finally:
        if not ready:
            if process.poll() is None:
                process.terminate()
            process.wait(timeout=10)


def _run_handoff(directory: Path, pid: int) -> str | None:
    root = directory.parent
    request = read_json(directory / "request.json")
    release = VerifiedRelease.load(root, request.get("release"))
    options, anchor = request.get("options"), request.get("anchor")
    if release is None or not isinstance(options, list) or not isinstance(anchor, str):
        raise UnavailableError("업데이트 인계 정보를 읽을 수 없습니다.")
    shutdown_error = _wait_for_parent(directory, pid)
    if shutdown_error:
        return shutdown_error

    def activate() -> None:
        write_json(_active(root), {"anchor": anchor, "release": release.directory.name})

    try:
        _start_and_wait(directory, release.verify(), options, release.version, activate)
    except (UnavailableError, OSError, subprocess.TimeoutExpired) as exc:
        reason = (
            f"새 버전 시작 실패. {exc}"
            if isinstance(exc, UnavailableError)
            else "새 버전을 실행하거나 활성 버전을 저장하지 못했습니다."
        )
        try:
            _start_and_wait(directory, _executable(), options, __version__)
        except (UnavailableError, OSError, subprocess.TimeoutExpired):
            return f"{reason}\n이전 버전을 다시 열지 못했습니다. 기존 바로가기로 실행하세요."
        return f"{reason}\n이전 버전으로 돌아왔습니다."
    with suppress(OSError):
        (root / "failure.json").unlink(missing_ok=True)
    return None


def run_worker(directory: Path, pid: int) -> int:
    from ssd_studio.desktop import notify

    # Suppress OS error dialogs from failed child image loads while the worker is supervising.
    ctypes.WinDLL("kernel32").SetErrorMode(0x8003)
    message = None
    root = directory.parent
    try:
        with _lock(root / "launch.lock"):
            reason = _run_handoff(directory, pid)
            if reason:
                message = _report_failure(root, reason)
    except ConflictError:
        return 1
    except (OSError, UnavailableError):
        message = _report_failure(root, "업데이트 런처가 인계를 완료하지 못했습니다.")
    finally:
        if (directory / "waiting").exists():
            shutil.rmtree(directory, ignore_errors=True)
    if message:
        notify(message)
        return 1
    return 0
