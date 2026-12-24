"""Validate web preview addresses and open an explicit user request in Microsoft Edge."""

import re
import subprocess
import sys
from collections.abc import Iterator
from ipaddress import IPv6Address, ip_address
from pathlib import Path

from pydantic import AnyHttpUrl, ValidationError

from ssd_studio.errors import InvalidRequestError, UnavailableError, UnsupportedError
from ssd_studio.services._proc import child_env

_WINDOWS = sys.platform == "win32"
_AUTHORITY = re.compile(r"https?://([^/?#]+)", re.ASCII | re.IGNORECASE)
_INVALID = "사용자 정보가 없는 올바른 HTTP 또는 HTTPS 주소를 입력하세요."


def _parse(url: str) -> AnyHttpUrl:
    # The browser URL parser normalizes some malformed input, including an empty userinfo.
    if len(url) > 8192 or not url.isprintable() or any(ch in url for ch in ' "\\'):
        raise InvalidRequestError(_INVALID)
    match = _AUTHORITY.match(url)
    if not match or "@" in match[1] or match[1].endswith(":"):
        raise InvalidRequestError(_INVALID)
    try:
        parsed = AnyHttpUrl(url)
    except ValidationError:
        raise InvalidRequestError(_INVALID) from None
    if not parsed.host or not parsed.host.rstrip(".") or not parsed.port:
        raise InvalidRequestError(_INVALID)
    return parsed


def validate_preview_url(url: str) -> str:
    """Validate an absolute HTTP(S) URL without rewriting the original address."""
    _parse(url)
    return url


def _local(host: str) -> bool:
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        address = ip_address(host.strip("[]"))
    except ValueError:
        return False
    if isinstance(address, IPv6Address) and address.ipv4_mapped:
        address = address.ipv4_mapped
    return address.is_loopback or address.is_unspecified


def _installation_roots() -> Iterator[Path]:
    # Use Windows known folders. Never search the project, the current directory or PATH.
    import pywintypes  # pyright: ignore[reportMissingImports]
    from win32com.shell import shell, shellcon  # pyright: ignore[reportMissingImports, reportMissingModuleSource]

    for folder in (shellcon.CSIDL_PROGRAM_FILESX86, shellcon.CSIDL_PROGRAM_FILES):
        try:
            yield Path(shell.SHGetFolderPath(0, folder, 0, 0))
        except pywintypes.com_error:
            continue


def open_edge(
    url: str, *, studio_host: str, studio_ports: set[int], protected_env: tuple[str, ...]
) -> None:
    parsed = _parse(url)
    assert parsed.host and parsed.port
    # AnyHttpUrl normalizes browser spellings including IPv4 shorthand and encoded hostnames.
    host = parsed.host.rstrip(".")
    if host == studio_host or (_local(host) and parsed.port in studio_ports):
        raise InvalidRequestError("Studio와 같은 호스트 또는 Studio 자체 주소는 열 수 없습니다.")
    if not _WINDOWS:
        raise UnsupportedError("Edge 새 창은 Windows에서만 사용할 수 있습니다.")
    for root in _installation_roots():
        executable = root / "Microsoft" / "Edge" / "Application" / "msedge.exe"
        if not executable.is_absolute() or not executable.is_file():
            continue
        try:
            subprocess.Popen(
                [str(executable), "--new-window", url],
                shell=False,
                cwd=executable.parent,
                env=child_env({}, (*protected_env, "OPENAI_API_KEY", "CODEX_API_KEY")),
            )
        except OSError:
            raise UnavailableError("Microsoft Edge를 실행할 수 없습니다.") from None
        return
    raise UnavailableError("Microsoft Edge 설치를 확인하세요.")
