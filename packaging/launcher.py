"""PyInstaller 진입 스크립트(`packaging/ssd-studio.spec`). 처리는 `ssd_studio.frozen`에 있다."""

from ssd_studio.frozen import run

raise SystemExit(run())
