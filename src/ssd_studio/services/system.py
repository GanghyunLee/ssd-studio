"""호스트와 사용자 정보 (`GET /bootstrap`)."""

from __future__ import annotations

import getpass
import platform
import socket
import subprocess

from ssd_studio.services._proc import decode_output, run_quiet
from ssd_studio.services.projects import find_git


def user_name() -> str:
    """git 전역 설정의 user.name, 없으면 OS 사용자 이름. 블로킹 호출이다."""
    git = find_git()
    if git:
        try:
            result = run_quiet([git, "config", "--global", "user.name"], timeout=10)
        except (OSError, subprocess.TimeoutExpired):
            result = None
        if result is not None and result.returncode == 0:
            name = decode_output(result.stdout).strip()
            if name:
                return name
    try:
        return getpass.getuser()
    except (OSError, KeyError):
        return "user"


def host_os() -> str:
    """`windows`, `linux`, `darwin` 등."""
    return platform.system().lower()


def host_name() -> str:
    return socket.gethostname()
