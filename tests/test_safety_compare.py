import json
import sys
from pathlib import Path

import pytest

from ssd_studio.safety import CommandRisk, DeviceOp, Hop
from tests.data.command_corpus import compare


def test_compare_reports_result_changes_without_printing_commands(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    source = corpus / "examples.jsonl"
    row = {"shell": "posix", "command": "echo private"}
    source.write_text(json.dumps(row) + "\n" + json.dumps(dict(row, id="case")), encoding="utf-8")
    baseline = tmp_path / "baseline.json"
    monkeypatch.setattr(compare, "HERE", corpus)
    monkeypatch.setattr(sys, "argv", ["compare", "--write", str(baseline)])
    assert compare.main() == 0
    assert "private" not in baseline.read_text(encoding="utf-8")
    with pytest.raises(FileExistsError):
        compare.main()
    monkeypatch.setattr(sys, "argv", ["compare", "--check", str(baseline)])
    assert compare.main() == 0
    monkeypatch.setattr(
        compare, "classify_command", lambda *_: CommandRisk(hops=(Hop("remote", "ssh", True),))
    )
    assert compare.main() == 1
    output = capsys.readouterr().out
    assert "examples.jsonl:1 판정 변경" in output
    assert "examples.jsonl:2 case 판정 변경" in output
    assert "private" not in output


def test_decision_includes_order_and_argument_only() -> None:
    first = DeviceOp("first", "reason", ("a", "b"))
    second = DeviceOp("second", "reason", ("b",))
    remote = Hop("remote", "ssh", False)
    local = Hop("container", "docker", True)
    expected = compare.decision(CommandRisk((first, second), (remote, local)))
    assert expected != compare.decision(CommandRisk((second, first), (remote, local)))
    assert expected != compare.decision(CommandRisk((first, second), (local, remote)))
    changed = DeviceOp("first", "reason", ("a", "b"), argument_only=True)
    assert expected != compare.decision(CommandRisk((changed, second), (remote, local)))


def test_incomplete_snapshot_is_not_published(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    baseline = tmp_path / "baseline.json"
    monkeypatch.setattr(sys, "argv", ["compare", "--write", str(baseline)])
    monkeypatch.setattr(compare, "snapshot", lambda _: {"row": ["a", "b"]})

    def fail_write(data, output):
        output.write("{")
        raise OSError("disk full")

    monkeypatch.setattr(json, "dump", fail_write)
    with pytest.raises(OSError, match="disk full"):
        compare.main()
    assert not baseline.exists()
