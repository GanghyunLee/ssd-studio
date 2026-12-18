"""Claude Code 자체 셸 Tool의 명령 정책과 hub 조립 (docs/architecture.md 7.7).

정책은 실제 분류기로 판정한다. Claude CLI를 부르지 않고 어떤 명령도 실행하지 않는다(장치 명령은
문자열로만 다룬다).
"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

import pytest
from agent_claude import CommandRequest, CommandVerdict, PermissionModeLabel
from agent_server.composition import build_agent_service

from ssd_studio.agent import claude_policy as claude_policy_module
from ssd_studio.agent import command_policy as command_policy_module
from ssd_studio.agent.claude_policy import (
    ClaudeCommandPolicy,
    ask_reason,
    local_environment_id,
    shell_family,
)
from ssd_studio.agent.command_policy import FAMILIES, classify
from ssd_studio.agent.hub import (
    CLAUDE_HOST_TOOL_APPROVAL_MODES,
    CLAUDE_PERMISSION_MODES,
    provider_settings,
    tool_profile,
)
from ssd_studio.agent.providers import ClaudeProvider, OpenAIProvider
from ssd_studio.safety import CommandRisk, DeviceOp, Hop

from .conftest import World

FORMAT = "nvme format /dev/nvme1n1"


def request(command: str, mode: str = "default", tool: str = "Bash", **changes: Any):
    values: dict[str, Any] = {
        "tool_name": tool,
        "command": command,
        "permission_mode": mode,
        "session_id": "s",
        "run_id": "r",
        "subagent": False,
    } | changes
    return CommandRequest(**values)


@pytest.fixture
def policy(world: World) -> ClaudeCommandPolicy:
    return ClaudeCommandPolicy(world.services)


# --- 판정 표 ---


@pytest.mark.parametrize(
    ("tool", "command", "mode", "decision"),
    [
        # 위험하지 않음: "모두 허용"만 허용, 나머지는 SDK 기본 흐름
        ("Bash", "ls -la /dev", "default", None),
        ("Bash", "ls -la /dev", "acceptEdits", "allow"),
        ("Bash", "ls -la /dev", "plan", None),
        ("Bash", "make test && pytest -q", "acceptEdits", "allow"),
        ("PowerShell", "Get-Disk", "acceptEdits", "allow"),
        ("PowerShell", "Get-Disk", "default", None),
        # 위험: 모든 모드에서 묻는다
        ("Bash", FORMAT, "default", "ask"),
        ("Bash", FORMAT, "acceptEdits", "ask"),
        ("Bash", FORMAT, "plan", "ask"),
        ("Bash", "sudo dd if=/dev/zero of=/dev/sdb bs=1M", "acceptEdits", "ask"),
        ("Bash", "dd if=img of=$DEV", "acceptEdits", "ask"),  # 대상 모름
        ("PowerShell", "Clear-Disk -Number 2 -RemoveData", "acceptEdits", "ask"),
        # 다른 호스트: 모든 모드에서 막는다(묻기보다 먼저)
        ("Bash", "ssh lab", "default", "deny"),
        ("Bash", "ssh lab", "acceptEdits", "deny"),
        ("Bash", f"ssh root@lab {FORMAT}", "acceptEdits", "deny"),
        ("PowerShell", "Enter-PSSession -ComputerName lab", "acceptEdits", "deny"),
        # hop이 아닌 것과 컨테이너는 막지 않는다
        ("Bash", "scp build.bin lab:/tmp/", "acceptEdits", "allow"),
        ("Bash", "docker exec -it builder bash", "acceptEdits", "allow"),
        ("Bash", f"docker exec builder {FORMAT}", "acceptEdits", "ask"),  # 안쪽 대상 모름
    ],
)
async def test_policy_table(
    policy: ClaudeCommandPolicy, tool: str, command: str, mode: str, decision: str | None
) -> None:
    verdict = await policy(request(command, mode, tool))
    if decision is None:
        assert verdict is None
    else:
        assert verdict is not None
        assert verdict.decision == decision


async def test_ask_reason_shows_targets_and_why(policy: ClaudeCommandPolicy) -> None:
    verdict = await policy(request(f"{FORMAT}; dd if=img of=$DEV", "acceptEdits"))
    assert verdict is not None and verdict.decision == "ask"
    assert verdict.reason.startswith("위험한 장치 작업: ")
    assert "(대상: /dev/nvme1n1)" in verdict.reason
    assert "(대상 모름)" in verdict.reason
    assert "테스트 PC" not in verdict.reason


async def test_deny_reason_tells_the_model_to_open_a_registered_terminal(
    policy: ClaudeCommandPolicy,
) -> None:
    verdict = await policy(request("ssh -p 2222 lab", "acceptEdits"))
    assert verdict is not None and verdict.decision == "deny"
    assert "logs in to another host (ssh)" in verdict.reason
    assert "register that host as an SSH execution environment" in verdict.reason
    assert "terminal_open" in verdict.reason


async def test_subagent_calls_get_the_same_verdict(policy: ClaudeCommandPolicy) -> None:
    for command in ("ls", FORMAT, "ssh lab"):
        main = await policy(request(command, "acceptEdits"))
        sub = await policy(request(command, "acceptEdits", subagent=True))
        assert main == sub


async def test_test_pc_still_asks_because_claude_has_no_designation(
    world: World, policy: ClaudeCommandPolicy
) -> None:
    world.environments.set_role("powershell", "test")
    verdict = await policy(request("Clear-Disk -Number 2 -RemoveData", "acceptEdits", "PowerShell"))
    assert verdict is not None and verdict.decision == "ask"
    assert "테스트 PC지만 Claude 셸에는 터미널의 테스트 SSD 지정이 적용되지 않음" in verdict.reason
    assert policy.role("PowerShell") == "test"
    # 확인할 수 없는 로컬 환경(가짜 서비스에 gitbash·bash가 없다)은 dev로 본다
    assert policy.role("Bash") is None
    assert (await policy(request(FORMAT, "acceptEdits"))).decision == "ask"  # type: ignore[union-attr]


async def test_classifier_failure_asks(
    policy: ClaudeCommandPolicy, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(command: str, shell_family: str, /) -> object:
        raise RuntimeError("boom")

    monkeypatch.setattr(command_policy_module, "classify_command", broken)
    verdict = await policy(request("ls", "acceptEdits"))
    assert verdict is not None and verdict.decision == "ask"
    assert verdict.reason.startswith("저장 장치에 쓰는지 확인할 수 없음: ")
    assert "RuntimeError" in verdict.reason


async def test_long_commands_are_classified_off_the_event_loop(
    policy: ClaudeCommandPolicy, monkeypatch: pytest.MonkeyPatch
) -> None:
    threads: list[str] = []
    real = command_policy_module.classify_command

    def tracked(command: str, family: Any, /) -> CommandRisk:
        threads.append(threading.current_thread().name)
        return real(command, family)

    monkeypatch.setattr(command_policy_module, "classify_command", tracked)
    main = threading.current_thread().name
    assert (await policy(request(FORMAT))) is not None
    assert threads == [main]
    long = "echo " + "a" * 5000 + f"\n{FORMAT}"
    verdict = await policy(request(long))
    assert verdict is not None and verdict.decision == "ask"
    assert threads[-1] != main


# --- 셸 종류와 로컬 환경 ---


def test_shell_family_by_tool_name() -> None:
    assert shell_family("Bash") == "posix"
    assert shell_family("PowerShell") == "powershell"
    assert shell_family("Other") is None


async def test_unknown_tool_is_checked_in_every_shell(policy: ClaudeCommandPolicy) -> None:
    verdict = await policy(request("Clear-Disk -Number 2 -RemoveData", "acceptEdits", "Other"))
    assert verdict is not None and verdict.decision == "ask"


def test_local_environment_id(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(claude_policy_module, "_IS_WINDOWS", True)
    assert local_environment_id("Bash") == "gitbash"
    assert local_environment_id("PowerShell") == "powershell"
    monkeypatch.setattr(claude_policy_module, "_IS_WINDOWS", False)
    assert local_environment_id("Bash") == "bash"
    assert local_environment_id("PowerShell") == "powershell"


def test_classify_merges_ops_and_hops_across_shells() -> None:
    assert FAMILIES == ("posix", "powershell", "cmd")
    risk = classify(f"ssh lab; {FORMAT}", None)
    assert any(hop.kind == "remote" for hop in risk.hops)
    assert risk.targets == ("/dev/nvme1n1",)
    assert classify("ls", "posix") == CommandRisk()


# --- 사유 형식 (agent-loom: 한 줄, 1,000자 이하) ---


def test_ask_reason_is_one_printable_line_within_the_limit() -> None:
    many = CommandRisk(tuple(DeviceOp("dd", "dd of=", (f"/dev/sd{i}\t\n",)) for i in range(300)))
    reason = ask_reason(many, "dev")
    assert reason.isprintable()
    assert len(reason) <= 1000
    assert reason.endswith("…")
    CommandVerdict.ask(reason)  # agent-loom 검사를 통과한다

    unknown_only = CommandRisk((DeviceOp("?", "판정 불가: 입력이 너무 큼", (), True),))
    assert (
        ask_reason(unknown_only, None)
        == "저장 장치에 쓰는지 확인할 수 없음: 판정 불가: 입력이 너무 큼"
    )
    hop_only = CommandRisk((), (Hop("container", "wsl", True),))
    assert not hop_only.destructive


# --- hub 조립 ---


def test_claude_profile_carries_policy_labels_and_gate_modes(world: World) -> None:
    profile = tool_profile(ClaudeProvider(id="claude", kind="claude"), world.scope)
    assert isinstance(profile.command_policy, ClaudeCommandPolicy)
    labels = profile.permission_mode_labels
    assert labels is not None
    label = labels["acceptEdits"]
    assert isinstance(label, PermissionModeLabel)
    assert label.label == "모두 허용"
    assert label.description is not None and "위험한 장치 작업만 물어요" in label.description
    assert profile.host_tool_approval_modes == {"acceptEdits": "bypass"}
    assert CLAUDE_HOST_TOOL_APPROVAL_MODES == {"acceptEdits": "bypass"}
    assert CLAUDE_PERMISSION_MODES == ("default", "acceptEdits", "plan")


def test_loop_profiles_have_no_claude_options(world: World) -> None:
    config = OpenAIProvider.model_validate(
        {
            "id": "o",
            "kind": "openai",
            "base_url": "http://127.0.0.1:1/v1",
            "model": "m",
            "no_api_key": True,
        }
    )
    profile = tool_profile(config, world.scope)
    assert profile.command_policy is None
    assert profile.permission_mode_labels is None
    assert profile.host_tool_approval_modes is None


async def test_agent_loom_accepts_the_claude_profile(world: World, tmp_path: Path) -> None:
    # agent-loom이 구성을 검사한다(모드 id, 표시 문구, 게이트 모드, 정책). CLI는 부르지 않는다.
    config = ClaudeProvider(id="claude", kind="claude")
    settings = provider_settings(config, "Claude", str(tmp_path))
    composed = build_agent_service(settings, profile=tool_profile(config, world.scope))
    await composed.aclose()
