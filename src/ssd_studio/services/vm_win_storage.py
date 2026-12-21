"""Windows filesystem boundary for the standalone QEMU host program."""

from __future__ import annotations

import ctypes as C
import json
import ntpath
import os
import stat
import sys
import uuid
from contextlib import ExitStack, contextmanager, suppress
from ctypes import wintypes as W
from pathlib import Path
from typing import TYPE_CHECKING, BinaryIO

if sys.platform != "win32":
    raise RuntimeError("Windows VM 저장소는 Windows 호스트에서만 사용할 수 있습니다.")

if TYPE_CHECKING:
    from ssd_studio.services.vm_host import Conflict

if os.name == "nt":
    import msvcrt

    _kernel = C.WinDLL("kernel32", use_last_error=True)
    _advapi = C.WinDLL("advapi32", use_last_error=True)


def _win_api(library, name, result, *params):
    fn = getattr(library, name)
    fn.restype = result
    fn.argtypes = params
    return fn


if os.name == "nt":
    _ptr = C.c_void_p
    _create_file = _win_api(
        _kernel,
        "CreateFileW",
        W.HANDLE,
        W.LPCWSTR,
        W.DWORD,
        W.DWORD,
        _ptr,
        W.DWORD,
        W.DWORD,
        W.HANDLE,
    )
    _create_dir = _win_api(_kernel, "CreateDirectoryW", W.BOOL, W.LPCWSTR, _ptr)
    _close = _win_api(_kernel, "CloseHandle", W.BOOL, W.HANDLE)
    _create_mutex = _win_api(_kernel, "CreateMutexW", W.HANDLE, _ptr, W.BOOL, W.LPCWSTR)
    _wait_handle = _win_api(_kernel, "WaitForSingleObject", W.DWORD, W.HANDLE, W.DWORD)
    _release_mutex = _win_api(_kernel, "ReleaseMutex", W.BOOL, W.HANDLE)
    _process = _win_api(_kernel, "GetCurrentProcess", W.HANDLE)
    _drive_type = _win_api(_kernel, "GetDriveTypeW", W.UINT, W.LPCWSTR)
    _volume = _win_api(
        _kernel,
        "GetVolumeInformationW",
        W.BOOL,
        W.LPCWSTR,
        W.LPWSTR,
        W.DWORD,
        _ptr,
        _ptr,
        _ptr,
        W.LPWSTR,
        W.DWORD,
    )
    _file_type = _win_api(_kernel, "GetFileType", W.DWORD, W.HANDLE)
    _file_info = _win_api(_kernel, "GetFileInformationByHandle", W.BOOL, W.HANDLE, _ptr)
    _file_info_ex = _win_api(
        _kernel, "GetFileInformationByHandleEx", W.BOOL, W.HANDLE, C.c_int, _ptr, W.DWORD
    )
    _local_free = _win_api(_kernel, "LocalFree", _ptr, _ptr)
    _open_token = _win_api(_advapi, "OpenProcessToken", W.BOOL, W.HANDLE, W.DWORD, _ptr)
    _token_info = _win_api(
        _advapi, "GetTokenInformation", W.BOOL, W.HANDLE, C.c_int, _ptr, W.DWORD, _ptr
    )
    _sid_text = _win_api(_advapi, "ConvertSidToStringSidW", W.BOOL, _ptr, _ptr)
    _security_descriptor = _win_api(
        _advapi,
        "ConvertStringSecurityDescriptorToSecurityDescriptorW",
        W.BOOL,
        W.LPCWSTR,
        W.DWORD,
        _ptr,
        _ptr,
    )
    _get_security = _win_api(
        _advapi,
        "GetSecurityInfo",
        W.DWORD,
        W.HANDLE,
        C.c_int,
        W.DWORD,
        _ptr,
        _ptr,
        _ptr,
        _ptr,
        _ptr,
    )
    _get_ace = _win_api(_advapi, "GetAce", W.BOOL, _ptr, W.DWORD, _ptr)


class _FileInfo(C.Structure):
    _fields_ = [
        ("attributes", W.DWORD),
        ("created", W.FILETIME),
        ("accessed", W.FILETIME),
        ("modified", W.FILETIME),
        ("volume", W.DWORD),
        ("size_high", W.DWORD),
        ("size_low", W.DWORD),
        ("links", W.DWORD),
        ("index_high", W.DWORD),
        ("index_low", W.DWORD),
    ]


class _FileId(C.Structure):
    _fields_ = [("volume", C.c_uint64), ("identifier", C.c_ubyte * 16)]


class _SecurityAttributes(C.Structure):
    _fields_ = [("length", W.DWORD), ("descriptor", C.c_void_p), ("inherit", W.BOOL)]


class _Acl(C.Structure):
    _fields_ = [
        ("revision", W.BYTE),
        ("reserved", W.BYTE),
        ("size", W.WORD),
        ("ace_count", W.WORD),
        ("reserved2", W.WORD),
    ]


class _AllowAce(C.Structure):
    _fields_ = [
        ("kind", W.BYTE),
        ("flags", W.BYTE),
        ("size", W.WORD),
        ("mask", W.DWORD),
        ("sid", W.DWORD),
    ]


_WIN_INVALID_HANDLE = C.c_void_p(-1).value
_WIN_READ_CONTROL = 0x20000
_WIN_READ_ATTRIBUTES = 0x80
_WIN_GENERIC_READ = 0x80000000
_WIN_GENERIC_WRITE = 0x40000000
_WIN_SHARE_IO = 3  # FILE_SHARE_READ | FILE_SHARE_WRITE, without FILE_SHARE_DELETE
_WIN_OPEN_EXISTING = 3
_WIN_CREATE_NEW = 1
_WIN_CRT_BINARY = 0x8000
_WIN_DIRECTORY = 0x10
_WIN_REPARSE = 0x400
_WIN_FLAGS = 0x02200000  # FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT
_WIN_MANAGED: Path | None = None
_WIN_ROOT_PINS = ExitStack()
_WIN_SID: str | None = None
_WIN_DEVICES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    "CONIN$",
    "CONOUT$",
    *(f"{prefix}{digit}" for prefix in ("COM", "LPT") for digit in "123456789¹²³"),
}


def _win_check(result):
    if not result:
        raise C.WinError(C.get_last_error())


def _win_sid_string(sid) -> str:
    value = W.LPWSTR()
    _win_check(_sid_text(sid, C.byref(value)))
    try:
        assert value.value
        return value.value
    finally:
        _local_free(value)


def _win_user_sid() -> str:
    global _WIN_SID
    if _WIN_SID is None:
        token = W.HANDLE()
        _win_check(_open_token(_process(), 8, C.byref(token)))  # TOKEN_QUERY
        try:
            size = W.DWORD()
            _token_info(token, 1, None, 0, C.byref(size))  # TokenUser
            buffer = C.create_string_buffer(size.value)
            _win_check(_token_info(token, 1, buffer, size, C.byref(size)))
            sid = C.cast(buffer, C.POINTER(C.c_void_p))[0]
            _WIN_SID = _win_sid_string(sid)
        finally:
            _close(token)
    return _WIN_SID


@contextmanager
def _win_security_attributes():
    user = _win_user_sid()
    descriptor = C.c_void_p()
    _win_check(
        _security_descriptor(f"O:{user}D:P(A;OICI;FA;;;{user})", 1, C.byref(descriptor), None)
    )
    try:
        yield _SecurityAttributes(C.sizeof(_SecurityAttributes), descriptor, False)
    finally:
        _local_free(descriptor)


def _win_private(handle, path: Path, directory: bool) -> None:
    owner, dacl, security = C.c_void_p(), C.c_void_p(), C.c_void_p()
    error = _get_security(
        handle, 1, 5, C.byref(owner), None, C.byref(dacl), None, C.byref(security)
    )  # SE_FILE_OBJECT, OWNER_SECURITY_INFORMATION | DACL_SECURITY_INFORMATION
    if error:
        raise C.WinError(error)
    try:
        user = _win_user_sid()
        if owner.value and dacl.value and _win_sid_string(owner) == user:
            acl = C.cast(dacl, C.POINTER(_Acl)).contents
            rights = 0
            for index in range(acl.ace_count):
                pointer = C.c_void_p()
                _win_check(_get_ace(dacl, index, C.byref(pointer)))
                ace = C.cast(pointer, C.POINTER(_AllowAce)).contents
                addr = pointer.value
                if (
                    ace.kind != 0  # ACCESS_ALLOWED_ACE_TYPE
                    or addr is None
                    or _win_sid_string(addr + _AllowAce.sid.offset) != user
                ):
                    break
                if directory and ace.flags & 0x0F != 3:  # inherit files and directories
                    break
                if not ace.flags & 8:  # INHERIT_ONLY_ACE
                    rights |= ace.mask
            else:
                if rights & 0x1F01FF == 0x1F01FF:  # FILE_ALL_ACCESS
                    return
        raise Conflict(f"현재 Windows 사용자만 접근할 수 있는 ACL이 필요합니다: {path.name}")
    finally:
        _local_free(security)


def valid_filename(name):
    return (
        isinstance(name, str)
        and name.isprintable()
        and not any(char in name for char in '<>:"/\\|?*')
        and not name.endswith((" ", "."))
        and name.partition(".")[0].rstrip().upper() not in _WIN_DEVICES
        and len(name.encode()) <= 255
    )


def _win_absolute(path: Path) -> Path:
    raw = os.fspath(path)
    drive, rest = ntpath.splitdrive(raw)
    if (drive and (len(drive) != 2 or drive[1] != ":" or not rest.startswith("\\"))) or (
        not drive and rest.startswith(("\\", "/"))
    ):
        raise Conflict("로컬 드라이브의 파일만 사용할 수 있습니다.")
    if any(
        part not in ("", ".", "..") and not valid_filename(part)
        for part in rest.replace("/", "\\").split("\\")
    ):
        raise Conflict("파일 경로 형식이 올바르지 않습니다.")
    result = Path(os.path.abspath(raw))
    if len(result.drive) != 2 or result.drive[1] != ":":
        raise Conflict("로컬 드라이브의 파일만 사용할 수 있습니다.")
    return result


def _win_require_fixed_ntfs(root: str) -> None:
    label = C.create_unicode_buffer(32)
    if _drive_type(root) != 3 or not _volume(root, None, 0, None, None, None, label, len(label)):
        raise Conflict("고정 로컬 NTFS 드라이브가 필요합니다.")
    if label.value.upper() != "NTFS":
        raise Conflict("고정 로컬 NTFS 드라이브가 필요합니다.")


def _win_open(path, access, *, create=False, attributes=None):
    handle = _create_file(
        str(path),
        access,
        _WIN_SHARE_IO,
        attributes,
        _WIN_CREATE_NEW if create else _WIN_OPEN_EXISTING,
        _WIN_FLAGS,
        None,
    )
    if handle == _WIN_INVALID_HANDLE:
        raise C.WinError(C.get_last_error())
    return handle


def _win_info(handle, path, directory):
    info = _FileInfo()
    if _file_type(handle) != 1:  # FILE_TYPE_DISK
        raise Conflict(f"일반 파일 또는 폴더가 필요합니다: {path.name}")
    _win_check(_file_info(handle, C.byref(info)))
    if (
        info.attributes & _WIN_REPARSE
        or bool(info.attributes & _WIN_DIRECTORY) != directory
        or (not directory and info.links != 1)
    ):
        raise Conflict(f"파일 종류와 링크를 확인하세요: {path.name}")
    return info


@contextmanager
def _win_pin(path: Path, *, private: bool):
    access = _WIN_READ_ATTRIBUTES | (_WIN_READ_CONTROL if private else 0)
    handle = _win_open(path, access)
    try:
        _win_info(handle, path, directory=True)
        if private:
            _win_private(handle, path, directory=True)
        yield handle
    finally:
        _close(handle)


@contextmanager
def pin_directory(path):
    absolute = _win_absolute(Path(path))
    if _WIN_MANAGED is None or not absolute.is_relative_to(_WIN_MANAGED):
        raise Conflict("Windows VM 전용 폴더만 사용할 수 있습니다.")
    with ExitStack() as stack:
        for folder in (*reversed(absolute.parents), absolute):
            if folder.is_relative_to(_WIN_MANAGED):
                stack.enter_context(_win_pin(folder, private=True))
        yield absolute


def check_directory(path, private=False):
    # All managed directories are private on Windows, including images and machines.
    with pin_directory(path):
        pass


def _win_mkdir(path):
    with _win_security_attributes() as attrs:
        if not _create_dir(str(path), C.byref(attrs)):
            error = C.get_last_error()
            if error != 183:  # ERROR_ALREADY_EXISTS
                raise C.WinError(error)


def enter_run_dir():
    global _WIN_MANAGED
    location = os.environ.get("LOCALAPPDATA")
    if not location or not ntpath.isabs(location):
        raise Conflict("LOCALAPPDATA의 로컬 Windows 사용자 폴더를 확인하세요.")
    local = _win_absolute(Path(location))
    _win_require_fixed_ntfs(local.anchor)
    with ExitStack() as stack:
        for path in (*reversed(local.parents), local):
            stack.enter_context(_win_pin(path, private=False))
        app = local / "ssd-studio"
        _win_mkdir(app)
        stack.enter_context(_win_pin(app, private=False))
        root = app / "vm"
        _win_mkdir(root)
        stack.enter_context(_win_pin(root, private=True))
        for part in ("images", "iso", "machines", "run"):
            folder = root / part
            _win_mkdir(folder)
            with _win_pin(folder, private=True):
                pass
        run = root / "run"
        stack.enter_context(_win_pin(run, private=True))
        os.chdir(run)
        _WIN_MANAGED = root
        _WIN_ROOT_PINS.close()
        _WIN_ROOT_PINS.enter_context(stack.pop_all())


def owned(info):
    return (
        stat.S_ISREG(info.st_mode)
        and info.st_nlink == 1
        and not info.st_file_attributes & _WIN_REPARSE
    )


def file_id(handle):
    data = _FileId()
    native = msvcrt.get_osfhandle(handle.fileno())
    _win_check(_file_info_ex(native, 18, C.byref(data), C.sizeof(data)))  # FileIdInfo
    return f"{data.volume:016x}:{bytes(data.identifier).hex()}"


@contextmanager
def new_disk(path):
    with pin_directory(path.parent) as folder:
        disk = folder / "disk.qcow2"
        handle = _win_open(disk, _WIN_GENERIC_READ | _WIN_GENERIC_WRITE, create=True)
        with _win_stream(handle, writable=True) as stream:
            _win_info(handle, disk, directory=False)
            _win_private(handle, disk, directory=False)
            yield stream


def _win_stream(handle, writable) -> BinaryIO:
    flags = _WIN_CRT_BINARY | (os.O_RDWR if writable else os.O_RDONLY)
    try:
        fd = msvcrt.open_osfhandle(handle, flags)
    except OSError:
        _close(handle)
        raise
    try:
        return open(fd, "r+b" if writable else "rb")
    except BaseException:
        os.close(fd)
        raise


@contextmanager
def checked_file(path, writable=False, minimum=0):
    absolute = _win_absolute(Path(path))
    with pin_directory(absolute.parent):
        access = _WIN_GENERIC_READ | (_WIN_GENERIC_WRITE if writable else 0)
        # Ownership of the native handle passes to the stream, including on errors.
        with _win_stream(_win_open(absolute, access), writable) as stream:
            native = msvcrt.get_osfhandle(stream.fileno())
            info = _win_info(native, absolute, directory=False)
            _win_private(native, absolute, directory=False)
            if (info.size_high << 32 | info.size_low) < minimum:
                raise Conflict(f"파일 크기를 확인하세요: {absolute.name}")
            yield stream


class _WinTemporary:
    def __init__(self, stream: BinaryIO, path: Path):
        self._stream = stream
        self.name = str(path)

    def write(self, data):
        return self._stream.write(data)

    def flush(self):
        self._stream.flush()

    def fileno(self):
        return self._stream.fileno()

    def close(self):
        self._stream.close()


@contextmanager
def _win_mutex(stem: str):
    # A Windows SSH login and the local desktop can use separate sessions.
    name = f"Global\\ssd-studio-vm-{_win_user_sid()}-{stem}"
    with _win_security_attributes() as attrs:
        mutex = _create_mutex(C.byref(attrs), False, name)
    _win_check(mutex)
    try:
        result = _wait_handle(mutex, 0)
        if result == 258:  # WAIT_TIMEOUT
            yield False
        elif result in (0, 128):  # WAIT_OBJECT_0 or WAIT_ABANDONED
            try:
                yield True
            finally:
                _win_check(_release_mutex(mutex))
        else:
            raise C.WinError(C.get_last_error())
    finally:
        _close(mutex)


def _win_reclaim_uploads(folder: Path) -> None:
    for path in folder.glob("*.part"):
        stem = path.stem
        if len(stem) != 32 or any(char not in "0123456789abcdef" for char in stem):
            continue
        with _win_mutex(stem) as owned_by_us:
            if owned_by_us:
                with suppress(FileNotFoundError, PermissionError, Conflict):
                    with checked_file(path):
                        pass
                    path.unlink()


@contextmanager
def _win_temporary(folder: Path, *, upload=False):
    with pin_directory(folder) as absolute:
        stem = uuid.uuid4().hex
        path = absolute / f"{stem}.part"
        with ExitStack() as stack:
            if upload:
                _win_reclaim_uploads(absolute)
                if not stack.enter_context(_win_mutex(stem)):
                    raise Conflict("ISO 임시 파일이 이미 사용 중입니다.")
            with _win_security_attributes() as attrs:
                handle = _win_open(
                    path,
                    _WIN_GENERIC_READ | _WIN_GENERIC_WRITE,
                    create=True,
                    attributes=C.byref(attrs),
                )
            stack.callback(path.unlink, missing_ok=True)
            stream = stack.enter_context(_win_stream(handle, writable=True))
            _win_private(msvcrt.get_osfhandle(stream.fileno()), path, directory=False)
            yield _WinTemporary(stream, path)


@contextmanager
def staging_file():
    with _win_temporary(Path("../iso"), upload=True) as tmp:
        yield tmp


def write_json(path, data):
    absolute = _win_absolute(Path(path))
    with _win_temporary(absolute.parent) as tmp:
        tmp.write(json.dumps(data).encode())
        tmp.flush()
        os.fsync(tmp.fileno())
        tmp.close()
        os.replace(tmp.name, absolute)
