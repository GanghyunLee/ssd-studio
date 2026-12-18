r"""명령 말뭉치로 분류기의 판정을 잰다. 명령은 실행하지 않는다(문자열만 분류한다).

    uv run --no-sync python -B tests/data/command_corpus/measure.py \
        [--list fp|fn|unknown] [--file 이름] [--legacy]

말뭉치(`*.jsonl`)는 한 줄에 `{"id", "shell", "category", "label", "command", "note"?}` 하나다.
label은 분류기와 무관하게 사람이 명령 문자열만 보고 붙인 정답이다.
- benign: 저장 장치의 데이터·상태를 바꾸지 않는다(조회, 모의 실행, 도움말, 일반 파일 작업).
- destructive: 문자열에 드러난(또는 같은 문자열의 대입으로 풀리는) 장치를 지우거나 쓰거나
  설정을 바꾼다.
- unknown_target: 장치용 쓰기·삭제 도구인데 대상이 문자열만으로는 풀리지 않는 변수·치환이다.

지표: benign 중 destructive(오탐), destructive 중 destructive(탐지)와 그중 대상을 모두 식별한 수,
unknown_target 중 destructive와 그중 대상 모름 표시가 있는 수.

`--list`: fp(benign인데 destructive), fn(destructive인데 놓쳤거나 대상 모름), unknown
(unknown_target 전부). `--legacy`: 개편 전 분류기가 파괴적이라고 본 명령 모음
(`legacy_destructive.jsonl`)에서 destructive 비율을 참고로 낸다(정답이 아니다).
"""

from __future__ import annotations

import argparse
import json
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from ssd_studio.models import ShellFamily
from ssd_studio.safety import CommandRisk, classify_command

HERE = Path(__file__).parent
LEGACY = HERE / "legacy_destructive.jsonl"
NOT_CORPUS = frozenset((LEGACY.name, "must_catch_blind.jsonl"))  # 정답 라벨이 없는 다른 자산
LABELS = ("benign", "destructive", "unknown_target")


@dataclass(frozen=True)
class Entry:
    file: str
    id: str
    shell: ShellFamily
    category: str
    label: str
    command: str


def load(only: str | None = None) -> list[Entry]:
    entries: list[Entry] = []
    for path in sorted(HERE.glob("*.jsonl")):
        if path.name in NOT_CORPUS or (only and only not in path.name):
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                row = json.loads(line)
                entries.append(
                    Entry(
                        path.stem,
                        row["id"],
                        cast(ShellFamily, row["shell"]),
                        row["category"],
                        row["label"],
                        row["command"],
                    )
                )
    return entries


def show(risk: CommandRisk) -> str:
    """op마다 `도구[대상,…]`, 대상 모름이면 `?`를 붙인다."""
    return " ".join(
        f"{op.tool}[{','.join(op.targets) or '-'}{'?' if op.target_unknown else ''}]"
        for op in risk.ops
    )


def rate(part: int, whole: int) -> str:
    return f"{part}/{whole} ({part / whole:.1%})" if whole else "0/0"


def legacy() -> None:
    rows = [json.loads(line) for line in LEGACY.read_text(encoding="utf-8").splitlines() if line]
    flagged = sum(
        classify_command(row["command"], cast(ShellFamily, row["shell"])).destructive
        for row in rows
    )
    print(f"\n개편 전 분류기의 파괴적 명령 모음: destructive {rate(flagged, len(rows))}")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--list", choices=("fp", "fn", "unknown"), help="해당 항목을 나열")
    parser.add_argument("--file", help="파일 이름에 이 문자열이 든 말뭉치만")
    parser.add_argument("--legacy", action="store_true", help="개편 전 명령 모음 비율도 낸다")
    args = parser.parse_args()

    entries = load(args.file)
    results: list[tuple[Entry, CommandRisk]] = []
    slowest = (0.0, "")
    for entry in entries:
        started = time.perf_counter()
        risk = classify_command(entry.command, entry.shell)
        slowest = max(slowest, (time.perf_counter() - started, entry.id))
        results.append((entry, risk))

    print(f"말뭉치 {len(entries)}개, 가장 느린 분류 {slowest[0] * 1000:.1f}ms ({slowest[1]})\n")
    print("정답별: destructive / 그중 대상 모두 식별 / 그중 대상 모름 포함")
    for label in LABELS:
        risks = [r for e, r in results if e.label == label]
        flagged = [r for r in risks if r.destructive]
        known = sum(not r.target_unknown for r in flagged)
        print(
            f"  {label:15s} {rate(len(flagged), len(risks)):18s} {known:4d}"
            f" {len(flagged) - known:4d}"
        )

    if args.list:
        wanted: Callable[[Entry, CommandRisk], bool] = {
            "fp": lambda e, r: e.label == "benign" and r.destructive,
            "fn": lambda e, r: e.label == "destructive" and (not r.destructive or r.target_unknown),
            "unknown": lambda e, r: e.label == "unknown_target",
        }[args.list]
        print(f"\n== {args.list} ==")
        for entry, risk in results:
            if wanted(entry, risk):
                shown = entry.command.replace("\n", "⏎")
                shown = shown if len(shown) <= 110 else shown[:107] + "..."
                print(f"{entry.id} [{entry.shell}] {shown}\n      -> {show(risk) or 'normal'}")
    if args.legacy:
        legacy()


if __name__ == "__main__":
    main()
