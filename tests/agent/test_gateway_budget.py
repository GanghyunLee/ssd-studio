"""GatewayCLI 출력 처리와 인증된 예산 조회 계약."""

from __future__ import annotations

import asyncio
import subprocess
from pathlib import Path
from unittest.mock import Mock

import pytest

from ssd_studio.agent import gateway_budget
from ssd_studio.agent.mount import GATEWAY_BUDGET_PATH

from .conftest import Studio


async def test_gateway_budget_returns_only_the_money_fields_from_statusline(
    studio: Studio, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    exe = tmp_path / "GatewayCLI" / "statusline.exe"
    exe.parent.mkdir()
    exe.touch()
    monkeypatch.setattr(gateway_budget, "_STATUSLINE_EXE", exe)
    output = b"\x1b[32m$250.00/$1,000.00(25%)\x1b[0m | Sonnet: $0.50/$5.00(10%) | other details"
    run = Mock(return_value=subprocess.CompletedProcess([str(exe)], 0, stdout=output))
    monkeypatch.setattr(gateway_budget.subprocess, "run", run)

    async with studio.client(login=False) as client:
        assert (await client.get(GATEWAY_BUDGET_PATH)).status_code == 401
        run.assert_not_called()

    async with studio.client() as client:
        first, second = await asyncio.gather(
            client.get(GATEWAY_BUDGET_PATH), client.get(GATEWAY_BUDGET_PATH)
        )
    for response in (first, second):
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        assert response.json() == {"used_usd": 250.00, "limit_usd": 1000.00, "used_percent": 25}
    run.assert_called_once()
    assert run.call_args.args == ([str(exe)],)
    assert run.call_args.kwargs["input"] == b"{}\n"


@pytest.mark.parametrize(
    "result",
    [
        b"Sonnet: 42% | $1.00 session cost",
        b"Sonnet: $0.50/$5.00(10%)",
        b"$1.00/$0.00(80%)",
        b"$1.00/$2.00(50%) | $3.00/$4.00(75%)",
        subprocess.TimeoutExpired("statusline.exe", 4),
    ],
)
async def test_gateway_budget_is_unavailable_without_a_valid_statusline(
    studio: Studio, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, result: bytes | Exception
) -> None:
    exe = tmp_path / "statusline.exe"
    exe.touch()
    monkeypatch.setattr(gateway_budget, "_STATUSLINE_EXE", exe)
    if isinstance(result, Exception):
        run = Mock(side_effect=result)
    else:
        run = Mock(return_value=subprocess.CompletedProcess([str(exe)], 0, stdout=result))
    monkeypatch.setattr(gateway_budget.subprocess, "run", run)

    async with studio.client() as client:
        response = await client.get(GATEWAY_BUDGET_PATH)
    assert response.status_code == 200 and response.json() is None
