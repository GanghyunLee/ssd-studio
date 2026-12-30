"""전체 명령 말뭉치의 입력과 판정을 비교한다. 명령은 실행하지 않는다."""

import argparse
import hashlib
import json
from dataclasses import asdict
from pathlib import Path
from tempfile import TemporaryDirectory

from ssd_studio.safety import CommandRisk, classify_command

HERE = Path(__file__).parent


def digest(value: object) -> str:
    # Sort field names only. Operation, hop, reason and target order is significant.
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def decision(risk: CommandRisk) -> str:
    return digest(
        {
            **asdict(risk),
            "level": risk.level,
            "destructive": risk.destructive,
            "reasons": risk.reasons,
            "targets": risk.targets,
            "target_unknown": risk.target_unknown,
        }
    )


def snapshot(folder: Path) -> dict[str, list[str]]:
    results = {}
    for path in sorted(folder.glob("*.jsonl")):
        with path.open(encoding="utf-8") as source:
            for number, line in enumerate(source, 1):
                if not line.strip():
                    continue
                row = json.loads(line)
                command, shell = row["command"], row["shell"]
                key = f"{path.name}:{number} {row.get('id', '')}".rstrip()
                results[key] = [
                    digest([shell, command]),
                    decision(classify_command(command, shell)),
                ]
    if not results:
        raise ValueError("비교할 명령이 없습니다.")
    return results


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--write", type=Path, help="변경 전 해시를 새 JSON 파일에 저장")
    mode.add_argument("--check", type=Path, help="저장한 해시와 현재 판정을 비교")
    args = parser.parse_args()
    current = snapshot(HERE)
    if args.write:
        if args.write.resolve().parent == HERE.resolve():
            parser.error("기준 파일은 말뭉치 폴더 밖에 저장하세요.")
        with TemporaryDirectory(dir=args.write.parent) as folder:
            pending = Path(folder) / "snapshot.json"
            with pending.open("x", encoding="utf-8") as output:
                json.dump(current, output)
            args.write.hardlink_to(pending)
        print(f"{len(current)}건 저장")
        return 0

    previous = json.loads(args.check.read_text(encoding="utf-8"))
    changes = 0
    for key in sorted(previous.keys() | current.keys()):
        if key not in current:
            change = "삭제"
        elif key not in previous:
            change = "추가"
        elif previous[key][0] != current[key][0]:
            change = "입력 변경"
        elif previous[key] != current[key]:
            change = "판정 변경"
        else:
            continue
        print(f"{key} {change}")
        changes += 1
    print(f"기준 {len(previous)}건, 현재 {len(current)}건, 차이 {changes}건")
    return int(changes != 0)


if __name__ == "__main__":
    raise SystemExit(main())
