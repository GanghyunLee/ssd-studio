"""POSIX PTY 백엔드를 실제 POSIX 커널에서 확인한다.

POSIX 호스트에서는 직접, Windows에서는 WSL 안의 python3로 자체 점검 스크립트를 실행한다.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import ssd_studio.terminal

SCRIPT = Path(__file__).with_name("posix_pty_selfcheck.py")
MODULE = Path(ssd_studio.terminal.__file__).with_name("pty_posix.py")
WSL_DISTRO = os.environ.get("SSD_STUDIO_TEST_WSL_DISTRO", "Ubuntu")


def _wsl_command() -> list[str]:
    wsl = shutil.which("wsl.exe")
    if wsl is None:
        pytest.skip("POSIX 호스트가 아니고 WSL도 없다")
    try:
        probe = subprocess.run(
            [wsl, "-d", WSL_DISTRO, "--", "python3", "-c", "import pty, termios"],
            capture_output=True,
            timeout=90,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        pytest.skip(f"WSL 실행 실패: {exc}")
    if probe.returncode != 0:
        pytest.skip(f"WSL {WSL_DISTRO}에 python3가 없다")
    # `--cd`가 Windows 경로를 변환해 준다. 모듈 경로는 그 디렉터리 기준 상대 경로로 넘긴다.
    relative = os.path.relpath(MODULE, SCRIPT.parent).replace("\\", "/")
    return [
        wsl,
        "-d",
        WSL_DISTRO,
        "--cd",
        str(SCRIPT.parent),
        "--",
        "python3",
        SCRIPT.name,
        relative,
    ]


def test_posix_backend_selfcheck() -> None:
    if sys.platform == "win32":
        command = _wsl_command()
    else:
        command = [sys.executable, str(SCRIPT), str(MODULE)]
    result = subprocess.run(command, capture_output=True, timeout=180, check=False)
    output = result.stdout.decode("utf-8", "replace") + result.stderr.decode("utf-8", "replace")
    assert result.returncode == 0 and "POSIX_PTY_OK" in output, output
