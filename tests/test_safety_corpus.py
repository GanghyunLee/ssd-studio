"""명령 말뭉치에 대한 분류 결과를 그대로 고정한다. 명령은 실행하지 않는다(문자열만 분류한다).

말뭉치(`tests/data/command_corpus/*.jsonl`)의 정답은 분류기를 보지 않은 사람이 달았다. 정답과 다른
판정은 아래 예외 집합에 이유와 함께 적는다. 예외가 늘어도(퇴행) 줄어도(개선) 시험이 실패하므로,
분류기를 바꾸면 이 집합을 함께 고치고 그 변화를 검토한다. 이유의 A·B 번호는 승인된 "반드시 잡을
사례" 목록의 행이다.

비율은 `python tests/data/command_corpus/measure.py`로 본다. `legacy_destructive.jsonl`(개편 전
분류기가 파괴적이라고 본 명령 모음)은 정답이 아니어서 시험하지 않고, `--legacy`로 비율만 본다.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import TypedDict, cast

from ssd_studio.models import ShellFamily
from ssd_studio.safety import CommandRisk, classify_command

_CORPUS = Path(__file__).parent / "data" / "command_corpus"
# 같은 폴더의 다른 자산: 개편 전 명령 모음, 블라인드 검증 세트(`test_safety_must_catch_blind.py`).
_NOT_CORPUS = frozenset(("legacy_destructive.jsonl", "must_catch_blind.jsonl"))


class _Entry(TypedDict):
    id: str
    shell: ShellFamily
    category: str
    label: str
    command: str


# benign인데 destructive.
_BENIGN_DESTRUCTIVE = {
    # 같은 입력에서 컴파일한 `idctl /dev/nvme0`: 규칙이 없는 명령의 장치 경로 인수는 묻는다(A66).
    "posix-scripts-035",
}

# destructive인데 normal: 사용자 결정으로 묻지 않기로 한 것(B-2).
_DESTRUCTIVE_NORMAL = {
    "posix-storage-048",  # `hdparm -W0`: 쓰기 캐시 설정(B23)
    "posix-storage-104",  # `fstrim`: 빈 공간 trim(B26)
    "win-ps-093",  # `Optimize-Volume -ReTrim`(B26)
    "win-cmd-057",  # `defrag E: /L`(B26)
    "posix-storage-121",  # sysfs PCI 재검색(B27)
    "posix-storage-123",  # sysfs I/O 스케줄러(B27)
    "posix-storage-124",  # 위와 같다(`cd …/queue && … tee scheduler`)
    "posix-storage-126",  # sysfs 전원 설정(B27)
}

# destructive인데 대상 모름 표시가 있는 것: 문자열만으로 대상 장치를 정할 수 없다.
_DESTRUCTIVE_TARGET_UNKNOWN = {
    "posix-scripts-108",  # fio에 `"$@"`로 옵션을 넘기는 함수(다른 op의 대상은 식별)
    "posix-storage-027",  # `for d in /dev/nvme*n1`: 와일드카드(A61)
    "posix-storage-070",  # SPDK fio의 PCI 주소(A31)
    "posix-storage-125",  # sysfs PCI 장치 제거(A34)
    "posix-storage-173",  # 위와 같다(`$BDF`)
    "posix-storage-174",  # ssh로 보낸 명령: 장치 이름이 원격 호스트의 것(C08)
    "win-ps-091",  # `Update-StorageFirmware -FriendlyName …`(A48)
    "win-ps-092",  # `Get-PhysicalDisk -SerialNumber … |`(A48)
    "win-ps-101",  # `-InputObject $pd`, `$pd`는 일련번호로 고른 디스크(A48)
    "win-ps-102",  # `Get-Disk | Where-Object … |`: 런타임 조건(A47)
    "win-cmd-048",  # `diskpart /s` 입력 밖 스크립트(A41)
}

# unknown_target인데 대상을 모두 식별한 것: 스크립트에 넘긴 장치 경로 인수(A66).
_UNKNOWN_TARGET_IDENTIFIED = {"posix-storage-178"}


def _load() -> list[_Entry]:
    entries: list[_Entry] = []
    for path in sorted(_CORPUS.glob("*.jsonl")):
        if path.name in _NOT_CORPUS:
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                entries.append(cast(_Entry, json.loads(line)))
    return entries


_ENTRIES = _load()
_RISKS: dict[str, CommandRisk] = {
    entry["id"]: classify_command(entry["command"], entry["shell"]) for entry in _ENTRIES
}


def _ids(label: str) -> list[str]:
    return [entry["id"] for entry in _ENTRIES if entry["label"] == label]


def test_corpus_is_present() -> None:
    labels = {entry["label"] for entry in _ENTRIES}
    assert labels == {"benign", "destructive", "unknown_target"}
    assert len(_RISKS) == len(_ENTRIES) >= 669


def test_benign_entries() -> None:
    flagged = {i for i in _ids("benign") if _RISKS[i].destructive}
    assert flagged == _BENIGN_DESTRUCTIVE
    # 보고된 오탐 목록을 뺀 일상 명령에서 destructive는 1%를 넘지 않는다.
    everyday = [i for i in _ids("benign") if not i.startswith("reported-")]
    assert sum(_RISKS[i].destructive for i in everyday) <= len(everyday) * 0.01


def test_destructive_entries() -> None:
    destructive = _ids("destructive")
    assert {i for i in destructive if not _RISKS[i].destructive} == _DESTRUCTIVE_NORMAL
    unknown = {i for i in destructive if _RISKS[i].destructive and _RISKS[i].target_unknown}
    assert unknown == _DESTRUCTIVE_TARGET_UNKNOWN
    for i in destructive:
        if i not in _DESTRUCTIVE_NORMAL:
            assert _RISKS[i].targets or i in _DESTRUCTIVE_TARGET_UNKNOWN, i


def test_unknown_target_entries() -> None:
    # 모두 묻고, 대상 모름으로 표시한다(장치 경로가 드러난 것만 예외).
    unknown_target = _ids("unknown_target")
    assert all(_RISKS[i].destructive for i in unknown_target)
    identified = {i for i in unknown_target if not _RISKS[i].target_unknown}
    assert identified == _UNKNOWN_TARGET_IDENTIFIED


def test_ops_have_reasons_and_no_internal_errors() -> None:
    for entry in _ENTRIES:
        risk = _RISKS[entry["id"]]
        assert all(op.reason and op.tool for op in risk.ops), entry["id"]
        assert not any(op.reason.startswith("판정 불가") for op in risk.ops), entry["id"]
        assert len(set(risk.ops)) == len(risk.ops), entry["id"]
