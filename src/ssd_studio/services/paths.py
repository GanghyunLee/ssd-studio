"""데이터 디렉터리 위치. docs/architecture.md 3.2."""

from __future__ import annotations

import logging
import os
import stat
import sys
from pathlib import Path

HOME_ENV = "SSD_STUDIO_HOME"

_LOG = logging.getLogger(__name__)


def resolve_data_dir(explicit: Path | str | None = None) -> Path:
    """명시 경로 > `SSD_STUDIO_HOME` > OS 기본 위치 순으로 고른다. 디렉터리는 만들지 않는다."""
    if explicit is not None:
        return Path(explicit).expanduser().absolute()
    override = os.environ.get(HOME_ENV)
    if override:
        return Path(override).expanduser().absolute()
    if sys.platform == "win32":
        local = os.environ.get("LOCALAPPDATA")
        base = Path(local) if local else Path.home() / "AppData" / "Local"
        return base / "SSDStudio"
    return Path.home() / ".local" / "share" / "ssd-studio"


def make_private_dir(path: Path) -> None:
    """데이터 디렉터리를 만든다. POSIX에서는 소유자만 접근하게(0700) 한다.

    대화 기록, SSH 호스트, Provider 설정이 들어 있어 같은 호스트의 다른 사용자가 읽지 못하게 한다.
    이미 있는 디렉터리도 그룹·기타 권한을 뺀다(못 빼면 경고만 남긴다). Windows는 상속 ACL
    (`%LOCALAPPDATA%`는 사용자 전용)을 그대로 쓴다. Python 3.13+의 `mkdir(mode=0o700)`은
    Windows에서 ACL을 따로 설정하므로 mode를 넘기지 않는다.
    """
    if sys.platform == "win32":
        path.mkdir(parents=True, exist_ok=True)
        return
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    mode = stat.S_IMODE(path.stat().st_mode)
    if mode & 0o077:
        try:
            path.chmod(mode & 0o700)
        except OSError as exc:
            _LOG.warning("데이터 디렉터리 권한을 좁히지 못했다(%s): %s", path, exc)


def state_file(data_dir: Path) -> Path:
    return data_dir / "studio.json"
