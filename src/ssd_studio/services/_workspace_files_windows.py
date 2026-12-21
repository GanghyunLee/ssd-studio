"""원본의 Windows 접근 권한을 임시 파일에 적용하고 별도 데이터 스트림을 확인한다."""

from __future__ import annotations

import ctypes
import msvcrt
from ctypes import wintypes
from pathlib import Path

from ssd_studio.errors import InvalidRequestError

_OWNER_GROUP_DACL = 0x07
_DACL_PROTECTED = 0x1000
_PROTECTED_DACL_SECURITY_INFORMATION = 0x80000000
_ERROR_INSUFFICIENT_BUFFER = 122
_ERROR_HANDLE_EOF = 38
_FILE_PERSISTENT_ACLS = 0x00000008
_FILE_NAMED_STREAMS = 0x00040000
_INVALID_HANDLE = ctypes.c_void_p(-1).value


class _FindStreamData(ctypes.Structure):
    _fields_ = [("size", ctypes.c_longlong), ("name", wintypes.WCHAR * 296)]


def prepare_temporary(source: Path, target: Path, descriptor: int) -> None:
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    volume = kernel.GetVolumeInformationByHandleW
    volume.argtypes = [
        wintypes.HANDLE,
        wintypes.LPWSTR,
        wintypes.DWORD,
        wintypes.LPDWORD,
        wintypes.LPDWORD,
        wintypes.LPDWORD,
        wintypes.LPWSTR,
        wintypes.DWORD,
    ]
    volume.restype = wintypes.BOOL
    flags = wintypes.DWORD()
    if not volume(
        msvcrt.get_osfhandle(descriptor), None, 0, None, None, ctypes.byref(flags), None, 0
    ):
        raise ctypes.WinError(ctypes.get_last_error())
    if flags.value & _FILE_NAMED_STREAMS:
        _reject_named_streams(kernel, source)
    if flags.value & _FILE_PERSISTENT_ACLS:
        _copy_access_control(source, target)


def _reject_named_streams(kernel: ctypes.WinDLL, source: Path) -> None:
    find = kernel.FindFirstStreamW
    find.argtypes = [
        wintypes.LPCWSTR,
        ctypes.c_int,
        ctypes.POINTER(_FindStreamData),
        wintypes.DWORD,
    ]
    find.restype = wintypes.HANDLE
    next_stream = kernel.FindNextStreamW
    next_stream.argtypes = [wintypes.HANDLE, ctypes.POINTER(_FindStreamData)]
    next_stream.restype = wintypes.BOOL
    close = kernel.FindClose
    close.argtypes = [wintypes.HANDLE]
    close.restype = wintypes.BOOL
    data = _FindStreamData()
    handle = find(str(source), 0, ctypes.byref(data), 0)
    if handle == _INVALID_HANDLE:
        error = ctypes.get_last_error()
        if error == _ERROR_HANDLE_EOF:
            return
        raise ctypes.WinError(error)
    try:
        if data.name == "::$DATA" and not next_stream(handle, ctypes.byref(data)):
            error = ctypes.get_last_error()
            if error == _ERROR_HANDLE_EOF:
                return
            raise ctypes.WinError(error)
        raise InvalidRequestError(
            "별도 데이터 스트림이 있는 Windows 파일은 저장할 수 없다.", code="file_unsupported"
        )
    finally:
        close(handle)


def _copy_access_control(source: Path, target: Path) -> None:
    security = ctypes.WinDLL("advapi32", use_last_error=True)
    get = security.GetFileSecurityW
    get.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.LPDWORD,
    ]
    get.restype = wintypes.BOOL
    control = security.GetSecurityDescriptorControl
    control.argtypes = [wintypes.LPVOID, ctypes.POINTER(wintypes.WORD), wintypes.LPDWORD]
    control.restype = wintypes.BOOL
    set_security = security.SetFileSecurityW
    set_security.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.LPVOID]
    set_security.restype = wintypes.BOOL

    size = wintypes.DWORD()
    get(str(source), _OWNER_GROUP_DACL, None, 0, ctypes.byref(size))
    error = ctypes.get_last_error()
    if error != _ERROR_INSUFFICIENT_BUFFER:
        raise ctypes.WinError(error)
    descriptor = ctypes.create_string_buffer(size.value)
    if not get(str(source), _OWNER_GROUP_DACL, descriptor, size, ctypes.byref(size)):
        raise ctypes.WinError(ctypes.get_last_error())
    flags = wintypes.WORD()
    revision = wintypes.DWORD()
    if not control(descriptor, ctypes.byref(flags), ctypes.byref(revision)):
        raise ctypes.WinError(ctypes.get_last_error())
    information = _OWNER_GROUP_DACL
    if flags.value & _DACL_PROTECTED:
        information |= _PROTECTED_DACL_SECURITY_INFORMATION
    if not set_security(str(target), information, descriptor):
        raise ctypes.WinError(ctypes.get_last_error())
