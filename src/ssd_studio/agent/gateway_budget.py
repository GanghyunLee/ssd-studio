"""사용자 PC의 GatewayCLI 상태줄에서 게이트웨이 사용액과 한도를 읽는다."""

from __future__ import annotations

import asyncio
import re
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from ssd_studio.services._proc import NO_WINDOW, child_env, decode_output

_STATUSLINE_EXE = (
    Path("C:/Program Files/GatewayCLI/statusline.exe") if sys.platform == "win32" else None
)
_CACHE_SECONDS = 15.0
_TIMEOUT_SECONDS = 4.0
_MAX_OUTPUT_BYTES = 64 * 1024
_ANSI_SEQUENCE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_USD = r"(?:[0-9]{1,12}|[0-9]{1,3}(?:,[0-9]{3}){1,3})(?:\.[0-9]{1,2})?"
_BUDGET = re.compile(rf"\$({_USD})\s*/\s*\$({_USD})\s*\(([0-9]{{1,6}}(?:\.[0-9]{{1,2}})?)%\)")


@dataclass(frozen=True, slots=True)
class GatewayBudget:
    used_usd: float
    limit_usd: float
    used_percent: float


def _read_budget() -> GatewayBudget | None:
    exe = _STATUSLINE_EXE
    if exe is None:
        return None
    try:
        if not exe.is_file():
            return None
        result = subprocess.run(
            [str(exe)],
            input=b"{}\n",
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            cwd=exe.parent,
            env=child_env({}, ()),
            timeout=_TIMEOUT_SECONDS,
            creationflags=NO_WINDOW,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0 or len(result.stdout) > _MAX_OUTPUT_BYTES:
        return None
    statusline = _ANSI_SEQUENCE.sub("", decode_output(result.stdout))
    matches = [
        match
        for field in re.split(r"[|\n]", statusline)
        if (match := _BUDGET.fullmatch(field.strip())) is not None
    ]
    if len(matches) != 1:
        return None
    used, limit, percent = (float(value.replace(",", "")) for value in matches[0].groups())
    return GatewayBudget(used, limit, percent) if limit > 0 else None


class GatewayBudgetReader:
    """여러 채팅이 같은 GatewayCLI 조회 결과를 공유한다."""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._budget: GatewayBudget | None = None
        self._expires_at = 0.0

    async def get(self) -> GatewayBudget | None:
        async with self._lock:
            if time.monotonic() >= self._expires_at:
                self._budget = await asyncio.to_thread(_read_budget)
                self._expires_at = time.monotonic() + _CACHE_SECONDS
            return self._budget
