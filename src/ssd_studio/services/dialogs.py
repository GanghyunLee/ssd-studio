"""서버 기계의 네이티브 대화 상자: Windows 탐색기 형식 폴더 선택 창 (docs 3.2, 4.2).

서버는 사용자 데스크톱에서 `127.0.0.1`에만 바인딩해 돌므로 서버 프로세스가 연 창이 사용자 화면에
뜬다. 새 의존성 없이 표준 라이브러리 ctypes로 COM `IFileOpenDialog`(`FOS_PICKFOLDERS`)를 같은
프로세스에서 부른다. 탐색기와 같은 화면이라 주소 표시줄에 경로를 붙여 넣을 수도 있다.

쓰지 않는 것: PowerShell `Add-Type`(회사 PC의 Constrained Language Mode가 막는다), tkinter(exe
번들에서 뺐다), 옛 트리 대화 상자(`SHBrowseForFolder`, .NET Framework의 `FolderBrowserDialog`).
"""

from __future__ import annotations

import ctypes
import logging
import sys
import threading
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ssd_studio.errors import UnavailableError, UnsupportedError

_LOG = logging.getLogger(__name__)
_IS_WINDOWS = sys.platform == "win32"
UNSUPPORTED_MESSAGE = "폴더 선택 창은 Windows에서 실행한 SSD Studio에서만 쓸 수 있다."

HRESULT_CANCELLED = 0x800704C7  # HRESULT_FROM_WIN32(ERROR_CANCELLED): 사용자가 취소했다

# Windows SDK shobjidl_core.h
CLSID_FILE_OPEN_DIALOG = "DC1C5A9C-E88A-4dde-A5A1-60F82A20AEF7"
IID_IFILE_OPEN_DIALOG = "d57c7288-d4ad-4768-be02-9d969532d960"
IID_ISHELL_ITEM = "43826d1e-e718-42ee-bc55-a1e261c37bfe"
FOS_NOCHANGEDIR = 0x8
FOS_PICKFOLDERS = 0x20
FOS_FORCEFILESYSTEM = 0x40
FOS_PATHMUSTEXIST = 0x800
SIGDN_FILESYSPATH = 0x80058000

# vtable 번호. shobjidl_core.h의 `IFileOpenDialogVtbl`, `IShellItemVtbl` 선언 순서다.
# IUnknown 0~2, IModalWindow::Show 3, 그 뒤 IFileDialog 메서드(4 SetFileTypes … 26 SetFilter).
_RELEASE = 2
_SHOW = 3
_SET_OPTIONS = 9
_GET_OPTIONS = 10
_SET_FOLDER = 12
_SET_TITLE = 17
_GET_RESULT = 20
_SHELL_ITEM_GET_DISPLAY_NAME = 5

_COINIT_APARTMENTTHREADED = 0x2
_COINIT_DISABLE_OLE1DDE = 0x4
_CLSCTX_INPROC_SERVER = 0x1
_WS_POPUP = 0x80000000
_WS_EX_TOPMOST = 0x8
_WS_EX_TOOLWINDOW = 0x80
_GW_OWNER = 4
_GW_ENABLEDPOPUP = 6
_WH_CALLWNDPROCRET = 12
_WM_SHOWWINDOW = 0x18
_WM_COMMAND = 0x111
_IDCANCEL = 2
_SWP_NOSIZE_NOZORDER_NOACTIVATE = 0x1 | 0x4 | 0x10
_MONITOR_DEFAULTTOPRIMARY = 1
_DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
_TIMER_MS = 100
_CANCEL_REPEAT_TICKS = 10  # 1초


class GUID(ctypes.Structure):
    _fields_ = (
        ("Data1", ctypes.c_uint32),
        ("Data2", ctypes.c_uint16),
        ("Data3", ctypes.c_uint16),
        ("Data4", ctypes.c_ubyte * 8),
    )


def guid(text: str) -> GUID:
    """`"xxxxxxxx-xxxx-…"` → Win32 `GUID`. `bytes_le`가 GUID 구조체의 메모리 배치와 같다."""
    return GUID.from_buffer_copy(uuid.UUID(text).bytes_le)


def is_cancelled(hr: int) -> bool:
    """`IModalWindow::Show`의 반환값이 사용자 취소인지. 부호 있는 값도 받는다."""
    return hr & 0xFFFFFFFF == HRESULT_CANCELLED


def hresult_text(hr: int) -> str:
    return f"HRESULT 0x{hr & 0xFFFFFFFF:08X}"


def initial_folder(initial: Path | None) -> str | None:
    """창을 처음 열 폴더. 있는 디렉터리의 절대 경로일 때만 쓰고, 아니면 None(Windows 기본 위치)."""
    if initial is None or not initial.is_absolute():
        return None
    try:
        return str(initial) if initial.is_dir() else None
    except (OSError, ValueError):  # 접근 거부, 연결할 수 없는 네트워크 경로, NUL 문자 등
        return None


def pick_folder(
    initial: Path | None, title: str, *, cancel: threading.Event | None = None
) -> Path | None:
    """폴더 선택 창을 띄우고 사용자가 고른 폴더를 돌려준다. 취소하면 None. 블로킹 호출이다.

    창은 이 호출이 만드는 전용 스레드(COM STA)에서 띄우고 닫힐 때까지 기다린다. `initial`이 있는
    디렉터리면 그 폴더에서 연다(아니면 무시한다). `cancel`이 설정되면 열린 창을 취소로 닫는다
    (0.1초 간격으로 확인한다. 서버 종료 등으로 요청이 취소됐을 때 스레드가 남지 않게).

    Windows가 아니면 `UnsupportedError`, 창을 만들거나 열지 못하면 `UnavailableError`.
    """
    if not _IS_WINDOWS:
        raise UnsupportedError(UNSUPPORTED_MESSAGE)
    folder = initial_folder(initial)
    outcome: list[str | BaseException | None] = []

    def run() -> None:
        try:
            outcome.append(_show_folder_dialog(folder, title, cancel))
        except BaseException as exc:  # 호출한 스레드에서 다시 던진다
            outcome.append(exc)

    thread = threading.Thread(target=run, name="ssd-studio-folder-dialog", daemon=True)
    thread.start()
    thread.join()
    result = outcome[0] if outcome else UnavailableError("폴더 선택 창 스레드가 결과 없이 끝났다.")
    if isinstance(result, BaseException):
        raise result
    return None if result is None else Path(result)


@dataclass
class _Watch:
    """대화 상자 창을 찾아 옮기고 앞으로 가져온 상태. 대화 상자 스레드에서만 쓴다."""

    owner: int
    area: tuple[int, int, int, int]  # 가운데에 둘 모니터 작업 영역(left, top, right, bottom)
    dialog: int = 0  # 보이기 시작한 대화 상자 창
    hook: int = 0  # 가운데에 둘 때까지 거는 WH_CALLWNDPROCRET 훅
    centered: bool = False
    fronted: bool = False  # 포커스를 줄지 정했다(한 번만)
    cancel_ticks: int = 0  # 취소 신호를 본 뒤 지난 타이머 횟수


def _show_folder_dialog(
    folder: str | None, title: str, cancel: threading.Event | None
) -> str | None:
    """대화 상자 스레드 본체. COM 초기화부터 정리까지 이 스레드 안에서 한다."""
    if sys.platform != "win32":
        raise UnsupportedError(UNSUPPORTED_MESSAGE)
    api = _Win32()
    # 이 스레드가 만드는 창(소유자, 대화 상자)만 모니터별 DPI를 따른다. 없으면(1607 이전) 확대된다.
    if api.set_thread_dpi_awareness_context is not None:
        api.set_thread_dpi_awareness_context(_DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2)
    hr = api.ole32.CoInitializeEx(None, _COINIT_APARTMENTTHREADED | _COINIT_DISABLE_OLE1DDE)
    if hr < 0:
        raise UnavailableError(f"COM을 초기화하지 못했다({hresult_text(hr)}).")
    try:
        area = _work_area_at_cursor(api)
        owner = _create_owner_window(api, title, area)
        try:
            return _run_dialog(api, _Watch(owner, area), folder, title, cancel)
        finally:
            api.user32.DestroyWindow(owner)
    finally:
        api.ole32.CoUninitialize()


def _work_area_at_cursor(api: _Win32) -> tuple[int, int, int, int]:
    """마우스 포인터가 있는 모니터(방금 브라우저에서 누른 곳)의 작업 영역. 모르면 주 모니터."""
    if sys.platform != "win32":
        raise UnsupportedError(UNSUPPORTED_MESSAGE)
    from ctypes import wintypes

    point = wintypes.POINT()
    if not api.user32.GetCursorPos(ctypes.byref(point)):
        point = wintypes.POINT(0, 0)
    monitor = api.user32.MonitorFromPoint(point, _MONITOR_DEFAULTTOPRIMARY)
    info = _MonitorInfo()
    info.cbSize = ctypes.sizeof(_MonitorInfo)
    if not monitor or not api.user32.GetMonitorInfoW(monitor, ctypes.byref(info)):
        return (0, 0, 0, 0)
    work = info.rcWork
    return (work.left, work.top, work.right, work.bottom)


def _create_owner_window(api: _Win32, title: str, area: tuple[int, int, int, int]) -> int:
    """대화 상자의 소유자: 보이지 않는 최상위(`WS_EX_TOPMOST`) 도구 창(작업 표시줄 버튼 없음).

    서버는 백그라운드 프로세스라 포그라운드 잠금 때문에 대화 상자가 브라우저 뒤에 열릴 수 있다.
    소유된 창은 소유자와 같은 최상위 띠에 뜨므로 대화 상자가 다른 창 위에 보인다. 대화 상자는
    소유자의 왼쪽 위에 뜨므로 소유자를 그 모니터에 두고, 보이기 직전에 가운데로 옮긴다(`_center`).
    만들지 못하면 `UnavailableError`다. 소유자 없이 열면 브라우저 뒤에 숨고 취소 신호도 닿지 않는다.
    """
    left, top, right, bottom = area
    hwnd = api.user32.CreateWindowExW(
        _WS_EX_TOPMOST | _WS_EX_TOOLWINDOW,
        "STATIC",
        title,
        _WS_POPUP,
        left,
        top,
        right - left,
        bottom - top,
        None,
        None,
        None,
        None,
    )
    if not hwnd:
        raise UnavailableError(
            f"폴더 선택 창의 소유자 창을 만들지 못했다(오류 {ctypes.get_last_error()})."
        )
    return hwnd


def _is_dialog(api: _Win32, watch: _Watch, hwnd: int | None) -> bool:
    return bool(hwnd and api.user32.GetWindow(hwnd, _GW_OWNER) == watch.owner)


def _center(api: _Win32, watch: _Watch, hwnd: int) -> None:
    """대화 상자를 작업 영역 가운데로 옮긴다. 영역보다 크면 왼쪽 위에 맞춘다."""
    watch.centered = True
    left, top, right, bottom = watch.area
    rect = _Rect()
    if right <= left or not api.user32.GetWindowRect(hwnd, ctypes.byref(rect)):
        return
    width, height = rect.right - rect.left, rect.bottom - rect.top
    x = left + max(0, (right - left - width) // 2)
    y = top + max(0, (bottom - top - height) // 2)
    api.user32.SetWindowPos(hwnd, None, x, y, 0, 0, _SWP_NOSIZE_NOZORDER_NOACTIVATE)


def _bring_to_front(api: _Win32, hwnd: int) -> None:
    """대화 상자에 키보드 포커스를 준다(주소 표시줄에 바로 붙여 넣을 수 있게).

    서버는 사용자 입력을 받은 프로세스가 아니라서 `SetForegroundWindow`가 포그라운드 잠금에
    거부된다. 그때는 지금 포그라운드 창(방금 사용자가 누른 브라우저)의 입력 스레드에 잠깐 붙어서
    다시 시도하고 바로 뗀다. 그래도 거부되면 그대로 둔다(최상위라 보이기는 한다).
    """
    user32 = api.user32
    if user32.SetForegroundWindow(hwnd) and user32.GetForegroundWindow() == hwnd:
        return
    foreground = user32.GetForegroundWindow()
    if not foreground or foreground == hwnd:
        return
    theirs = user32.GetWindowThreadProcessId(foreground, None)
    mine = api.kernel32.GetCurrentThreadId()
    if not theirs or theirs == mine or not user32.AttachThreadInput(mine, theirs, True):
        return
    try:
        user32.SetForegroundWindow(hwnd)
    finally:
        user32.AttachThreadInput(mine, theirs, False)


def _get_options(dialog: ctypes.c_void_p) -> int:
    options = ctypes.c_uint()
    _check(
        _method(dialog, _GET_OPTIONS, ctypes.c_long, ctypes.POINTER(ctypes.c_uint))(
            dialog, ctypes.byref(options)
        ),
        "폴더 선택 창 옵션을 읽지",
    )
    return options.value


def _create_dialog(api: _Win32, folder: str | None, title: str) -> ctypes.c_void_p:
    """설정을 마친 `IFileOpenDialog`. 부른 쪽이 `_release`한다. 창은 `Show`에서 생긴다."""
    hresult = ctypes.c_long
    dialog = ctypes.c_void_p()
    _check(
        api.ole32.CoCreateInstance(
            ctypes.byref(guid(CLSID_FILE_OPEN_DIALOG)),
            None,
            _CLSCTX_INPROC_SERVER,
            ctypes.byref(guid(IID_IFILE_OPEN_DIALOG)),
            ctypes.byref(dialog),
        ),
        "폴더 선택 창을 만들지",
    )
    try:
        # FOS_NOCHANGEDIR: 서버의 현재 디렉터리를 바꾸지 않는다(열기 창의 기본값이지만 명시).
        flags = (
            _get_options(dialog)
            | FOS_PICKFOLDERS
            | FOS_FORCEFILESYSTEM
            | FOS_PATHMUSTEXIST
            | FOS_NOCHANGEDIR
        )
        _check(
            _method(dialog, _SET_OPTIONS, hresult, ctypes.c_uint)(dialog, flags),
            "폴더 선택 창 옵션을 정하지",
        )
        _check(
            _method(dialog, _SET_TITLE, hresult, ctypes.c_wchar_p)(dialog, title),
            "폴더 선택 창 제목을 정하지",
        )
        if folder is not None:
            _set_folder(api, dialog, folder)
    except BaseException:
        _release(dialog)
        raise
    return dialog


def _run_dialog(
    api: _Win32, watch: _Watch, folder: str | None, title: str, cancel: threading.Event | None
) -> str | None:
    if sys.platform != "win32":
        raise UnsupportedError(UNSUPPORTED_MESSAGE)
    from ctypes import wintypes

    dialog = _create_dialog(api, folder, title)
    try:
        if cancel is not None and cancel.is_set():
            return None

        def on_message(code: int, wparam: int, lparam: int) -> int:
            # 이 스레드의 창 프로시저가 보낸 메시지를 처리한 직후. 대화 상자는 보이지 않는 채로
            # 템플릿 크기로 만들어지고 저장된 크기로 바뀐 뒤 보인다. 보이기 직전(WM_SHOWWINDOW)이
            # 최종 크기로 가운데에 둘 수 있는 때이고, 대화 상자 창을 확실히 알 수 있는 때다.
            try:
                if code >= 0 and not watch.centered:
                    sent = _CallWndProcRet.from_address(lparam)
                    if (
                        sent.message == _WM_SHOWWINDOW
                        and sent.wParam
                        and _is_dialog(api, watch, sent.hwnd)
                    ):
                        watch.dialog = sent.hwnd or 0
                        _center(api, watch, sent.hwnd)
            except Exception:
                _LOG.exception("폴더 선택 창 위치 조정 실패")
            return api.user32.CallNextHookEx(None, code, wparam, lparam)

        def on_timer(hwnd: int | None, message: int, timer_id: int, tick: int) -> None:
            # 대화 상자의 모달 루프가 이 스레드에서 부른다.
            try:
                if watch.hook and watch.centered:
                    # 가운데에 둔 뒤에는 메시지마다 Python 콜백을 부르지 않게 훅을 뗀다.
                    api.user32.UnhookWindowsHookEx(watch.hook)
                    watch.hook = 0
                cancelling = cancel is not None and cancel.is_set()
                if not watch.dialog:  # 메시지 훅을 걸지 못했다
                    popup = api.user32.GetWindow(watch.owner, _GW_ENABLEDPOPUP)
                    # 대화 상자가 아직 없으면 소유자 자신이 돌아온다.
                    if (
                        popup != watch.owner
                        and _is_dialog(api, watch, popup)
                        and api.user32.IsWindowVisible(popup)
                    ):
                        watch.dialog = popup
                        if not watch.centered:
                            _center(api, watch, popup)
                if watch.dialog and not watch.fronted and api.user32.IsWindowVisible(watch.dialog):
                    watch.fronted = True
                    if not cancelling:  # 닫을 창에 포커스를 뺏어 오지 않는다
                        _bring_to_front(api, watch.dialog)
                if cancelling and watch.dialog:
                    # Esc 키·취소 단추와 같은 명령이다. Show가 ERROR_CANCELLED로 끝난다.
                    # (IFileDialog::Close는 이 타이머에서 부르면 S_OK만 돌려주고 닫지 않는다.)
                    # 대화 상자가 띄운 상자(오류 메시지 등)가 있으면 그것부터 닫히므로 닫힐 때까지
                    # 1초마다 다시 보낸다.
                    if watch.cancel_ticks % _CANCEL_REPEAT_TICKS == 0:
                        target = api.user32.GetWindow(watch.dialog, _GW_ENABLEDPOPUP)
                        api.user32.PostMessageW(target or watch.dialog, _WM_COMMAND, _IDCANCEL, 0)
                    watch.cancel_ticks += 1
            except Exception:
                _LOG.exception("폴더 선택 창 타이머 처리 실패")

        # 콜백 객체(hook_proc, timer_proc)는 훅과 타이머를 뗄 때까지 이 함수가 쥐고 있다.
        hook_proc = api.hookproc(on_message)
        timer_proc = api.timerproc(on_timer)
        timer = 0
        try:
            watch.hook = (
                api.user32.SetWindowsHookExW(
                    _WH_CALLWNDPROCRET, hook_proc, None, api.kernel32.GetCurrentThreadId()
                )
                or 0
            )
            timer = api.user32.SetTimer(watch.owner, 1, _TIMER_MS, timer_proc)
            hr = _method(dialog, _SHOW, ctypes.c_long, wintypes.HWND)(dialog, watch.owner)
        finally:
            if timer:
                api.user32.KillTimer(watch.owner, timer)
            if watch.hook:
                api.user32.UnhookWindowsHookEx(watch.hook)
                watch.hook = 0
        if is_cancelled(hr):
            return None
        _check(hr, "폴더 선택 창을 열지")
        return _result_path(api, dialog)
    finally:
        _release(dialog)


def _set_folder(api: _Win32, dialog: ctypes.c_void_p, folder: str) -> None:
    """처음 열 폴더. 실패해도(그 사이 지워진 폴더 등) 기본 위치로 연다."""
    item = ctypes.c_void_p()
    hr = api.shell32.SHCreateItemFromParsingName(
        folder, None, ctypes.byref(guid(IID_ISHELL_ITEM)), ctypes.byref(item)
    )
    if hr < 0 or not item.value:
        return
    try:
        _method(dialog, _SET_FOLDER, ctypes.c_long, ctypes.c_void_p)(dialog, item)
    finally:
        _release(item)


def _result_path(api: _Win32, dialog: ctypes.c_void_p) -> str:
    item = ctypes.c_void_p()
    _check(
        _method(dialog, _GET_RESULT, ctypes.c_long, ctypes.POINTER(ctypes.c_void_p))(
            dialog, ctypes.byref(item)
        ),
        "고른 폴더를 읽지",
    )
    try:
        return _display_path(api, item)
    finally:
        _release(item)


def _display_path(api: _Win32, item: ctypes.c_void_p) -> str:
    """`IShellItem`의 파일 시스템 경로. 셸이 할당한 문자열은 여기서 해제한다."""
    name = ctypes.c_void_p()
    _check(
        _method(
            item,
            _SHELL_ITEM_GET_DISPLAY_NAME,
            ctypes.c_long,
            ctypes.c_uint,
            ctypes.POINTER(ctypes.c_void_p),
        )(item, SIGDN_FILESYSPATH, ctypes.byref(name)),
        "고른 폴더의 경로를 읽지",
    )
    try:
        if not name.value:
            raise UnavailableError("고른 폴더의 경로가 비어 있다.")
        return ctypes.wstring_at(name.value)
    finally:
        api.ole32.CoTaskMemFree(name)


def _method(obj: ctypes.c_void_p, index: int, restype: Any, *argtypes: Any) -> Callable[..., Any]:
    """COM 인터페이스 포인터 `obj`의 vtable `index`번 메서드. 첫 인수는 `obj`(this)다."""
    if sys.platform != "win32":
        raise UnsupportedError(UNSUPPORTED_MESSAGE)
    vtable = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    return ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)(vtable[index])


def _release(obj: ctypes.c_void_p) -> None:
    if obj.value:
        _method(obj, _RELEASE, ctypes.c_ulong)(obj)
        obj.value = None


def _check(hr: int, action: str) -> None:
    if hr < 0:
        raise UnavailableError(f"{action} 못했다({hresult_text(hr)}).")


class _Rect(ctypes.Structure):
    _fields_ = (
        ("left", ctypes.c_long),
        ("top", ctypes.c_long),
        ("right", ctypes.c_long),
        ("bottom", ctypes.c_long),
    )


class _CallWndProcRet(ctypes.Structure):
    _fields_ = (
        ("lResult", ctypes.c_ssize_t),
        ("lParam", ctypes.c_ssize_t),
        ("wParam", ctypes.c_size_t),
        ("message", ctypes.c_uint),
        ("hwnd", ctypes.c_void_p),
    )


class _MonitorInfo(ctypes.Structure):
    _fields_ = (
        ("cbSize", ctypes.c_uint32),
        ("rcMonitor", _Rect),
        ("rcWork", _Rect),
        ("dwFlags", ctypes.c_uint32),
    )


class _Win32:
    """이 모듈이 쓰는 Win32 함수. 다른 모듈의 `windll` 설정과 섞이지 않게 DLL을 따로 연다."""

    def __init__(self) -> None:
        if sys.platform != "win32":
            raise UnsupportedError(UNSUPPORTED_MESSAGE)
        from ctypes import wintypes as wt

        hresult = ctypes.c_long
        self.ole32 = ctypes.WinDLL("ole32")
        self.shell32 = ctypes.WinDLL("shell32")
        self.user32 = user32 = ctypes.WinDLL("user32", use_last_error=True)
        self.timerproc = ctypes.WINFUNCTYPE(None, wt.HWND, wt.UINT, ctypes.c_size_t, wt.DWORD)
        lresult, wparam, lparam = ctypes.c_ssize_t, ctypes.c_size_t, ctypes.c_ssize_t
        self.hookproc = ctypes.WINFUNCTYPE(lresult, ctypes.c_int, wparam, lparam)
        self.kernel32 = ctypes.WinDLL("kernel32")
        _bind(self.kernel32.GetCurrentThreadId, wt.DWORD)
        guid_p = ctypes.POINTER(GUID)
        out_p = ctypes.POINTER(ctypes.c_void_p)
        _bind(self.ole32.CoInitializeEx, hresult, ctypes.c_void_p, wt.DWORD)
        _bind(self.ole32.CoUninitialize, None)
        _bind(
            self.ole32.CoCreateInstance, hresult, guid_p, ctypes.c_void_p, wt.DWORD, guid_p, out_p
        )
        _bind(self.ole32.CoTaskMemFree, None, ctypes.c_void_p)
        _bind(
            self.shell32.SHCreateItemFromParsingName,
            hresult,
            wt.LPCWSTR,
            ctypes.c_void_p,
            guid_p,
            out_p,
        )
        _bind(
            user32.CreateWindowExW,
            wt.HWND,
            wt.DWORD,
            wt.LPCWSTR,
            wt.LPCWSTR,
            wt.DWORD,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            wt.HWND,
            wt.HMENU,
            wt.HINSTANCE,
            wt.LPVOID,
        )
        _bind(user32.DestroyWindow, wt.BOOL, wt.HWND)
        _bind(user32.GetCursorPos, wt.BOOL, ctypes.POINTER(wt.POINT))
        _bind(user32.MonitorFromPoint, wt.HMONITOR, wt.POINT, wt.DWORD)
        _bind(user32.GetMonitorInfoW, wt.BOOL, wt.HMONITOR, ctypes.POINTER(_MonitorInfo))
        _bind(user32.GetWindow, wt.HWND, wt.HWND, wt.UINT)
        _bind(user32.IsWindowVisible, wt.BOOL, wt.HWND)
        _bind(user32.SetForegroundWindow, wt.BOOL, wt.HWND)
        _bind(user32.GetForegroundWindow, wt.HWND)
        _bind(user32.GetWindowThreadProcessId, wt.DWORD, wt.HWND, ctypes.POINTER(wt.DWORD))
        _bind(user32.AttachThreadInput, wt.BOOL, wt.DWORD, wt.DWORD, wt.BOOL)
        _bind(user32.PostMessageW, wt.BOOL, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
        _bind(user32.SetTimer, ctypes.c_size_t, wt.HWND, ctypes.c_size_t, wt.UINT, self.timerproc)
        _bind(user32.KillTimer, wt.BOOL, wt.HWND, ctypes.c_size_t)
        _bind(
            user32.SetWindowsHookExW, wt.HHOOK, ctypes.c_int, self.hookproc, wt.HINSTANCE, wt.DWORD
        )
        _bind(user32.CallNextHookEx, lresult, wt.HHOOK, ctypes.c_int, wparam, lparam)
        _bind(user32.UnhookWindowsHookEx, wt.BOOL, wt.HHOOK)
        _bind(user32.GetWindowRect, wt.BOOL, wt.HWND, ctypes.POINTER(_Rect))
        _bind(
            user32.SetWindowPos,
            wt.BOOL,
            wt.HWND,
            wt.HWND,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            wt.UINT,
        )
        self.set_thread_dpi_awareness_context: Any = getattr(
            user32, "SetThreadDpiAwarenessContext", None
        )
        if self.set_thread_dpi_awareness_context is not None:
            _bind(self.set_thread_dpi_awareness_context, ctypes.c_void_p, ctypes.c_void_p)


def _bind(function: Any, restype: Any, *argtypes: Any) -> None:
    function.restype = restype
    function.argtypes = argtypes
