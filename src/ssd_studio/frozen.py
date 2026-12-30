"""PyInstaller로 묶은 실행 파일(`packaging/ssd-studio.spec`)의 진입점.

- `fs_grep` 검색 프로세스: 묶인 앱에는 별도 Python 인터프리터가 없으므로 agent-loom이 이 실행 파일을
  `SEARCH_PROCESS_ARG` 인수 하나로 다시 띄운다(`enable_frozen_search`). 서버 모듈을 import하기 전에
  그 요청을 처리하고 끝낸다.
- 자식 프로세스(터미널 등)가 PyInstaller 부트로더의 DLL 경로·환경 변수를 물려받지 않게 되돌린다.
- 탐색기에서 실행했으면 콘솔 빠른 편집(QuickEdit)을 끈다. 창을 클릭해 선택 상태가 되면 로그 출력이
  막혀 서버가 멈춘다.
- 탐색기에서 실행하면 콘솔 창이 이 프로세스만의 창이라 시작하다 실패하면 오류를 읽기 전에 닫힌다.
  그때만 Enter를 기다린다.
"""

from __future__ import annotations

import atexit
import contextlib
import os
import subprocess
import sys
import traceback
from pathlib import Path

_ENABLE_QUICK_EDIT_MODE = 0x0040
_ENABLE_EXTENDED_FLAGS = 0x0080
_STD_INPUT_HANDLE = -10

_bundle_dll_directory: object | None = None
"""`os.add_dll_directory` 핸들. 닫히면 검색 경로에서 빠지므로 프로세스가 끝날 때까지 들고 있는다."""


def run() -> int:
    from ssd_studio import _checkout

    if sys.argv[1:] == [_checkout.PROBE_ARG]:
        _checkout.main()
        return 0

    from agent_workspace import SEARCH_PROCESS_ARG, enable_frozen_search, run_search_process

    if sys.argv[1:] == [SEARCH_PROCESS_ARG]:
        run_search_process()
        return 0

    from ssd_studio.update_launcher import (
        CONSOLE_EXE_NAME,
        TRIAL_ENV,
        WORKER_ARG,
        select_executable,
    )

    if sys.platform == "win32" and len(sys.argv) == 4 and sys.argv[1] == WORKER_ARG:
        from ssd_studio.update_launcher import run_worker

        _isolate_child_processes()
        return run_worker(Path(sys.argv[2]), int(sys.argv[3]))

    own_console = _owns_console()
    interactive = own_console and TRIAL_ENV not in os.environ
    if own_console:
        # 다른 셸에서 실행했으면 그 창의 제목과 콘솔 설정을 건드리지 않는다.
        _set_console_title("SSD Studio")
        _disable_quick_edit()
    windowed = sys.platform == "win32" and sys.stderr is None
    executable = Path(sys.executable)
    if windowed:
        enable_frozen_search([str(executable.with_name(CONSOLE_EXE_NAME)), SEARCH_PROCESS_ARG])
    else:
        enable_frozen_search()
    try:
        if windowed:
            target = select_executable(executable, sys.argv[1:])
            if target != executable:
                _isolate_child_processes()
                return subprocess.call([str(target), *sys.argv[1:]])
        from ssd_studio.__main__ import main

        _isolate_child_processes()
        return main()
    except KeyboardInterrupt:
        return 0
    except SystemExit as exc:
        if exc.code is None or exc.code == 0:
            raise
        if windowed and exc.code == 2:
            from ssd_studio.desktop import notify

            notify(f"실행 인수를 확인하세요. 도움말: {CONSOLE_EXE_NAME} --help")
        if not isinstance(exc.code, int):
            if windowed:
                raise RuntimeError(str(exc.code)) from exc
            print(exc.code, file=sys.stderr, flush=True)
        if interactive:
            _wait_for_enter()
        return exc.code if isinstance(exc.code, int) else 1
    except BaseException:
        if windowed:
            raise
        traceback.print_exc()
        if interactive:
            _wait_for_enter()
        return 1


def _isolate_child_processes() -> None:
    """터미널, git, Claude CLI 같은 자식 프로세스가 번들 실행 환경을 물려받지 않게 한다.

    PyInstaller 부트로더는 DLL 검색 경로에 번들 폴더(`_internal`)를 넣고(`SetDllDirectoryW`), 내부
    환경 변수(`_PYI_*`)를 두고, PATH 앞에 `_internal\\pywin32_system32`를 붙인다. 모두 자식에게
    상속되므로 터미널에서 실행한 프로그램이 번들의 python312.dll·OpenSSL·pywin32 DLL을 먼저 읽거나,
    PyInstaller로 만든 다른 도구가 자신을 이 앱의 하위 프로세스로 볼 수 있다.

    이 프로세스는 번들 폴더가 계속 DLL 검색 경로에 있어야 한다(나중에 import하는 확장 모듈이
    `_internal`의 vcruntime140_1.dll·python3.dll 등을 찾는다). `os.add_dll_directory`
    (`AddDllDirectory`)는 이 프로세스에만 적용되고 상속되지 않으므로, 먼저 그것으로 번들 폴더를
    넣고 나서 `SetDllDirectoryW(None)`으로 상속되는 쪽을 지운다. pywin32 폴더는 PyInstaller가 이미
    `os.add_dll_directory`로 넣었으므로 PATH에서 빼도 된다.
    """
    global _bundle_dll_directory
    os.environ["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    bundle = getattr(sys, "_MEIPASS", None)
    if not bundle:
        return
    os.environ["PATH"] = _without_bundle_dirs(os.environ.get("PATH", ""), bundle)
    if sys.platform == "win32":
        _bundle_dll_directory = os.add_dll_directory(bundle)
        _clear_inherited_dll_directory()


def _without_bundle_dirs(path: str, bundle: str) -> str:
    """PATH에서 번들 폴더와 그 하위 폴더 항목을 뺀다."""
    root = os.path.normcase(os.path.abspath(bundle))
    kept: list[str] = []
    for entry in path.split(os.pathsep):
        if not entry:
            continue
        normalized = os.path.normcase(os.path.abspath(entry))
        if normalized == root or normalized.startswith(root.rstrip(os.sep) + os.sep):
            continue
        kept.append(entry)
    return os.pathsep.join(kept)


def _clear_inherited_dll_directory() -> None:
    import ctypes

    ctypes.WinDLL("kernel32").SetDllDirectoryW(None)


def _disable_quick_edit() -> None:
    """콘솔 빠른 편집을 끄고 끝날 때 되돌린다.

    Windows 10 콘솔(conhost)은 빠른 편집이 기본으로 켜져 있어 창을 클릭하면 선택 상태가 되고,
    선택이 풀릴 때까지 콘솔 쓰기가 막힌다. uvicorn 접속 로그가 이벤트 루프에서 콘솔에 쓰므로
    화면·터미널·에이전트가 모두 멈춘 것처럼 보인다. 표준 입력이 콘솔이 아니면 아무것도 안 한다.
    """
    if sys.platform != "win32":
        return
    import ctypes

    kernel32 = ctypes.WinDLL("kernel32")
    kernel32.GetStdHandle.restype = ctypes.c_void_p
    kernel32.GetConsoleMode.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
    kernel32.SetConsoleMode.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    handle = kernel32.GetStdHandle(_STD_INPUT_HANDLE)
    mode = ctypes.c_uint32()
    if not handle or not kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
        return
    quiet = (mode.value | _ENABLE_EXTENDED_FLAGS) & ~_ENABLE_QUICK_EDIT_MODE
    if quiet != mode.value and kernel32.SetConsoleMode(handle, quiet):
        atexit.register(kernel32.SetConsoleMode, handle, mode.value)


def _owns_console() -> bool:
    """콘솔에 붙은 프로세스가 자기 하나뿐인가(탐색기에서 실행해 콘솔이 새로 만들어졌다)."""
    if sys.platform != "win32":
        return False
    import ctypes

    processes = (ctypes.c_uint32 * 2)()
    return ctypes.WinDLL("kernel32").GetConsoleProcessList(processes, 2) == 1


def _set_console_title(title: str) -> None:
    import ctypes

    ctypes.WinDLL("kernel32").SetConsoleTitleW(title)


def _wait_for_enter() -> None:
    """창이 닫히기 전에 오류를 읽을 수 있게 Enter를 기다린다."""
    with contextlib.suppress(EOFError, OSError, KeyboardInterrupt):
        input("\nSSD Studio를 시작하지 못했다. Enter를 누르면 창을 닫는다.")
