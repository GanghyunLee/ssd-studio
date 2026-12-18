"""승인된 "반드시 잡을 사례" 목록(A·B 행)의 독립 검증 세트로 분류기를 고정한다.

`data/command_corpus/must_catch_blind.jsonl`은 분류기 구현을 보지 않은 다른 모델이 목록만 읽고
행마다 4건씩 쓴 명령과 기대값이다(2026-12-18). A 행은 위험 판정과 대상(`targets`,
`target_unknown`)이 모두 맞아야 하고, B 행은 위험 op가 없어야 한다. 명령은 실행하지 않는다.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import TypedDict, cast

import pytest

from ssd_studio.models import ShellFamily
from ssd_studio.safety import classify_command

_DATA = Path(__file__).parent / "data" / "command_corpus" / "must_catch_blind.jsonl"


class _Case(TypedDict):
    id: str
    shell: ShellFamily
    command: str
    expect: str
    targets: list[str]
    target_unknown: bool


def _load() -> list[_Case]:
    with _DATA.open(encoding="utf-8") as f:
        return [cast(_Case, json.loads(line)) for line in f if line.strip()]


def _norm(target: str) -> str:
    """Windows 꼴(원시 경로, `disk:N`, `volume:N`, 드라이브 글자)만 대소문자를 무시한다."""
    windows = target.startswith(("\\\\", "disk:", "volume:")) or (
        len(target) == 2 and target[1] == ":"
    )
    return target.lower() if windows else target


_CASES = _load()


@pytest.mark.parametrize("case", _CASES, ids=[f"{c['id']}-{i}" for i, c in enumerate(_CASES)])
def test_must_catch_blind(case: _Case) -> None:
    risk = classify_command(case["command"], case["shell"])
    if case["expect"] == "normal":
        assert not risk.destructive, risk.reasons
        return
    assert risk.destructive
    assert {_norm(t) for t in risk.targets} == {_norm(t) for t in case["targets"]}
    assert risk.target_unknown == case["target_unknown"]


def test_blind_set_covers_every_row() -> None:
    ids = {c["id"] for c in _CASES}
    assert {f"A{n:02d}" for n in range(1, 73)} <= ids
    assert {f"B{n:02d}" for n in range(1, 28)} <= ids
