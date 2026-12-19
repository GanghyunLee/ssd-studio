"""실행 환경 역할, 테스트 SSD 지정, 대상 포함 여부, 승인 모드의 조합 (docs/architecture.md 7.4·7.5).

실제 분류기로 판정한다. 터미널과 명령 실행은 가짜라 어떤 명령도 실행되지 않는다(장치 명령은
문자열로만 다룬다).
"""

from __future__ import annotations

import json
import uuid
from typing import Any

import pytest
from agent_core import (
    RunLimits,
    ToolApprovalGate,
    ToolCall,
    ToolContext,
    ToolError,
    ToolExecutor,
    ToolOutput,
    ToolRegistry,
)

from ssd_studio.agent import tools as tools_module
from ssd_studio.agent.command_policy import decide
from ssd_studio.agent.mount import STUDIO_PRINCIPAL
from ssd_studio.agent.terminal_input import TerminalLine
from ssd_studio.agent.tools import (
    TerminalRunInput,
    TerminalRunTool,
    TerminalSendInputInput,
    TerminalSendInputTool,
    policy_for,
    studio_tools,
)
from ssd_studio.models import CommandResult
from ssd_studio.safety import CommandRisk, DeviceOp, Hop
from ssd_studio.services.artifacts import ArtifactSpec

from .conftest import RecordingChannel, World, approval_of

BENCH = "b1"  # test 환경(WSL, POSIX) 터미널
DEV = "d1"  # 같은 셸의 dev 환경 터미널
SSD = "/dev/nvme1n1"
FORMAT_SSD = f"nvme format {SSD}"
FORMAT_OTHER = "nvme format /dev/nvme0n1"


@pytest.fixture(autouse=True)
def no_echo_delay(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tools_module, "_INPUT_ECHO_DELAY", 0.0)


@pytest.fixture
def bench(world: World) -> World:
    world.terminals.add(BENCH, "wsl:Ubuntu", workspace_id=world.workspace_id, role="test")
    world.terminals.add(DEV, "wsl:Ubuntu", workspace_id=world.workspace_id)
    return world


def designate(world: World, *devices: str, terminal_id: str = BENCH) -> None:
    world.terminals.set_test_devices(terminal_id, list(devices))


async def execute(
    world: World, name: str, arguments: dict[str, Any], channel: RecordingChannel, mode: Any
) -> ToolOutput:
    tools = studio_tools(world.scope)
    executor = ToolExecutor(ToolRegistry(tools), policy_for(tools), RunLimits())
    call_id = uuid.uuid4().hex
    ctx = ToolContext(run_id="r", session_id="s", call_id=call_id, principal=STUDIO_PRINCIPAL)
    call = ToolCall(id=call_id, name=name, arguments=json.dumps(arguments))
    return await executor.execute(call, ctx, gate=ToolApprovalGate(approvals=channel, mode=mode))


async def run_in(
    world: World, terminal_id: str, command: str, mode: str, *, answer: bool = True
) -> tuple[ToolOutput, RecordingChannel]:
    channel = RecordingChannel(answer)
    arguments = {"terminal_id": terminal_id, "command": command}
    return await execute(world, "terminal_run", arguments, channel, mode), channel


def ran(world: World) -> list[str]:
    return [command for _, command, _ in world.terminals.commands]


# --- 정책 함수 (순수) ---


def _op(*targets: str, unknown: bool = False) -> DeviceOp:
    return DeviceOp("nvme format", "포맷", targets, unknown)


@pytest.mark.parametrize(
    ("risk", "role", "designated", "force"),
    [
        # 파괴적이 아니면 역할·지정과 무관하게 force가 없다
        (CommandRisk(), "dev", None, False),
        (CommandRisk(), "test", None, False),
        (CommandRisk(), "test", (SSD,), False),
        (CommandRisk(), None, None, False),
        # dev와 모르는 환경은 지정이 있어도 언제나 force
        (CommandRisk((_op(SSD),)), "dev", (SSD,), True),
        (CommandRisk((_op(SSD),)), None, (SSD,), True),
        # test: 지정을 적용할 수 없음 / 지정 없음
        (CommandRisk((_op(SSD),)), "test", None, True),
        (CommandRisk((_op(SSD),)), "test", (), True),
        # test: 모두 포함되면 force가 없다(하위 장치 포함)
        (CommandRisk((_op(SSD),)), "test", (SSD,), False),
        (CommandRisk((_op(f"{SSD}p2"),)), "test", (SSD,), False),
        (CommandRisk((_op("/dev/nvme1n1", "/dev/ng1n1"),)), "test", ("/dev/nvme1",), False),
        (CommandRisk((_op(SSD), _op("disk:2"))), "test", (SSD, r"\\.\PhysicalDrive2"), False),
        # test: 하나라도 어긋나면 force
        (CommandRisk((_op(SSD), _op("/dev/nvme0n1"))), "test", (SSD,), True),
        (CommandRisk((_op(SSD, "/dev/nvme0n1"),)), "test", (SSD,), True),
        (CommandRisk((_op("/dev/nvme1"),)), "test", (SSD,), True),  # 반대 방향
        (CommandRisk((_op(SSD, unknown=True),)), "test", (SSD,), True),
        (CommandRisk((_op(),)), "test", (SSD,), True),  # 대상이 없는 op
        (CommandRisk((DeviceOp("?", "판정 불가", (), True),)), "test", (SSD,), True),
    ],
)
def test_decide_force(
    risk: CommandRisk, role: Any, designated: tuple[str, ...] | None, force: bool
) -> None:
    decision = decide(risk, role, designated)
    assert decision.force is force
    assert decision.refuse == ()
    assert not decision.clear_designation


def test_decide_reports_covered_targets_only_when_the_designation_applies() -> None:
    risk = CommandRisk((_op(SSD, "/dev/nvme0n1"),))
    decision = decide(risk, "test", (SSD,))
    assert decision.designation_applies
    assert decision.covered == frozenset({SSD})
    for role, designated in [("dev", (SSD,)), ("test", None), (None, (SSD,))]:
        other = decide(risk, role, designated)  # type: ignore[arg-type]
        assert other.covered == frozenset()
        assert not other.designation_applies


def test_decide_hops() -> None:
    remote = Hop("remote", "ssh", True)
    shell = Hop("container", "docker exec", True)
    inner = Hop("container", "docker exec", False)
    for role in ("dev", "test", None):
        assert decide(CommandRisk((), (remote,)), role, (SSD,)).refuse == ("ssh",)  # type: ignore[arg-type]
        # hop은 위험 판정과 무관하다
        assert not decide(CommandRisk((), (remote,)), role, None).force  # type: ignore[arg-type]
    both = decide(CommandRisk((), (remote, Hop("remote", "ssh", False), shell)), "test", (SSD,))
    assert both.refuse == ("ssh",)
    assert both.clear_designation
    assert decide(CommandRisk((), (shell,)), "dev", None).clear_designation
    assert not decide(CommandRisk((), (inner,)), "test", (SSD,)).clear_designation


# --- 역할, 지정, 대상, 모드 (실제 분류기, terminal_run) ---


@pytest.mark.parametrize(
    ("terminal", "devices", "command", "mode", "asks"),
    [
        # dev 환경: 파괴적이면 모두 허용에서도 묻는다
        (DEV, (), FORMAT_SSD, "bypass", True),
        (DEV, (), FORMAT_SSD, "ask", True),
        (DEV, (), "ls /dev", "bypass", False),
        # test 환경, 지정 없음
        (BENCH, (), FORMAT_SSD, "bypass", True),
        (BENCH, (), "ls /dev", "bypass", False),
        # test 환경, 지정에 포함
        (BENCH, (SSD,), FORMAT_SSD, "bypass", False),
        (BENCH, (SSD,), f"dd if=/dev/zero of={SSD}p2 bs=1M", "bypass", False),
        (BENCH, ("/dev/nvme1",), FORMAT_SSD, "bypass", False),
        (BENCH, ("/dev/nvme1",), "nvme reset /dev/nvme1", "bypass", False),
        (BENCH, (SSD, "/dev/sdb"), f"{FORMAT_SSD} && wipefs -a /dev/sdb1", "bypass", False),
        # 일반 모드는 포함돼도 묻는다
        (BENCH, (SSD,), FORMAT_SSD, "ask", True),
        (BENCH, (), "ls /dev", "ask", True),
        # test 환경, 지정에 포함되지 않음
        (BENCH, (SSD,), FORMAT_OTHER, "bypass", True),
        (BENCH, (SSD,), f"{FORMAT_SSD}; {FORMAT_OTHER}", "bypass", True),
        (BENCH, (SSD,), "nvme reset /dev/nvme1", "bypass", True),  # 컨트롤러는 포함하지 않음
        (BENCH, (f"{SSD}p1",), FORMAT_SSD, "bypass", True),
        # test 환경, 대상 모름
        (BENCH, (SSD,), "dd if=/dev/zero of=$DEV", "bypass", True),
        (BENCH, (SSD,), f"docker exec c {FORMAT_SSD}", "bypass", True),
    ],
)
async def test_role_designation_target_and_mode(
    bench: World, terminal: str, devices: tuple[str, ...], command: str, mode: str, asks: bool
) -> None:
    if devices:
        designate(bench, *devices, terminal_id=terminal)
    output, channel = await run_in(bench, terminal, command, mode)
    assert not output.is_error, output.content
    assert bool(channel.requests) is asks
    assert ran(bench) == [command]


async def test_card_shows_whether_each_target_is_designated(bench: World) -> None:
    designate(bench, SSD)
    _, channel = await run_in(bench, BENCH, f"{FORMAT_SSD}; {FORMAT_OTHER}", "bypass")
    details = channel.requests[0][1]
    assert details["사유"] == [
        f"nvme format: 미디어 포맷(데이터 삭제) (대상: {SSD} [테스트 SSD])",
        "nvme format: 미디어 포맷(데이터 삭제) (대상: /dev/nvme0n1 [지정 안 됨])",
    ]
    assert details["테스트 SSD"] == f"지정: {SSD}"

    # 일반 모드에서 묻는 포함된 호출: 모두 허용이면 묻지 않는다는 것을 보인다.
    _, channel = await run_in(bench, BENCH, FORMAT_SSD, "ask")
    details = channel.requests[0][1]
    assert details["사유"] == [f"nvme format: 미디어 포맷(데이터 삭제) (대상: {SSD} [테스트 SSD])"]
    assert "모두 허용 모드에서는 묻지 않음" in details["테스트 SSD"]


async def test_card_notes_why_the_designation_does_not_apply(bench: World) -> None:
    _, channel = await run_in(bench, BENCH, FORMAT_SSD, "bypass")
    assert channel.requests[0][1]["테스트 SSD"] == "지정 없음"
    assert "[지정 안 됨]" in channel.requests[0][1]["사유"][0]

    # dev 환경 카드에는 지정 표시가 없다
    _, channel = await run_in(bench, DEV, FORMAT_SSD, "bypass")
    details = channel.requests[0][1]
    assert "테스트 SSD" not in details
    assert details["사유"] == [f"nvme format: 미디어 포맷(데이터 삭제) (대상: {SSD})"]


async def test_user_controlled_terminal_does_not_use_the_designation(bench: World) -> None:
    designate(bench, SSD)
    bench.terminals.type_user(BENCH, "ls\r")  # 사용자가 마지막으로 조작했다
    output, channel = await run_in(bench, BENCH, FORMAT_SSD, "bypass")
    assert not output.is_error
    details = channel.requests[0][1]
    assert details["테스트 SSD"].startswith("적용 안 함: 사용자가 마지막으로")
    assert "[" not in details["사유"][0]
    # 에이전트 명령이 끝나면 다시 적용된다(controller가 none)
    _, channel = await run_in(bench, BENCH, FORMAT_SSD, "bypass")
    assert channel.requests == []


async def test_unclean_line_does_not_use_the_designation(bench: World) -> None:
    designate(bench, SSD)
    bench.scope.terminal_inputs.set_line(BENCH, TerminalLine("sudo "))
    channel = RecordingChannel(True)
    arguments = {"terminal_id": BENCH, "text": FORMAT_SSD}
    output = await execute(bench, "terminal_send_input", arguments, channel, "bypass")
    assert not output.is_error
    assert channel.requests[0][1]["테스트 SSD"].startswith("적용 안 함: 터미널 줄이")

    _, channel = await run_in(bench, BENCH, FORMAT_SSD, "bypass")
    assert channel.requests  # 남은 입력 때문에 판정 불가 op도 있다


async def test_send_input_on_a_clean_line_uses_the_designation(bench: World) -> None:
    designate(bench, SSD)
    channel = RecordingChannel(True)
    arguments = {"terminal_id": BENCH, "text": FORMAT_SSD}
    output = await execute(bench, "terminal_send_input", arguments, channel, "bypass")
    assert not output.is_error
    assert channel.requests == []
    assert bench.terminals.inputs == [(BENCH, f"{FORMAT_SSD}\r")]


async def test_send_input_after_a_timed_out_run_does_not_use_the_designation(
    bench: World,
) -> None:
    """시한을 넘겨 아직 도는 프로그램(다른 호스트·컨테이너 셸일 수 있다)에 보내는 입력.

    제어권은 none으로 돌아오고 에이전트가 보낸 줄도 비지 않았다고만 알 뿐이라, 서비스가 프롬프트로
    돌아왔다고 확인하기 전까지 지정을 적용하지 않는다. Ctrl-C로 줄을 비워도 마찬가지다.
    """
    designate(bench, SSD)
    bench.terminals.on_run = lambda terminal_id, command, timeout: CommandResult(
        output="", exit_code=None, timed_out=True
    )
    output, channel = await run_in(bench, BENCH, "python3 console.py", "bypass")
    assert not output.is_error
    assert channel.requests == []
    assert bench.terminals.agent_state(BENCH).prompt_unknown

    channel = RecordingChannel(True)
    arguments = {"terminal_id": BENCH, "text": FORMAT_SSD}
    output = await execute(bench, "terminal_send_input", arguments, channel, "bypass")
    assert not output.is_error
    details = channel.requests[0][1]
    assert details["테스트 SSD"].startswith("적용 안 함: 셸 프롬프트로 돌아왔는지")

    # Ctrl-C로 줄은 비웠지만 프로그램이 멈췄는지(프롬프트인지)는 모른다.
    channel = RecordingChannel(True)
    arguments = {"terminal_id": BENCH, "text": "\u0003", "press_enter": False}
    assert not (await execute(bench, "terminal_send_input", arguments, channel, "bypass")).is_error
    _, channel = await run_in(bench, BENCH, FORMAT_SSD, "bypass")
    assert channel.requests[0][1]["테스트 SSD"].startswith("적용 안 함: 셸 프롬프트로")

    # 에이전트 명령이 끝 표식과 함께 정상 종료하면 프롬프트로 돌아온 것이 확인된다.
    bench.terminals.on_run = lambda terminal_id, command, timeout: CommandResult(
        output="", exit_code=0
    )
    await run_in(bench, BENCH, "true", "bypass")
    _, channel = await run_in(bench, BENCH, FORMAT_SSD, "bypass")
    assert channel.requests == []


@pytest.mark.parametrize("tool", ["terminal_run", "terminal_send_input"])
@pytest.mark.parametrize("change", ["designation", "user", "prompt"])
async def test_state_change_while_waiting_to_type_types_nothing(
    bench: World, tool: str, change: str
) -> None:
    """판정과 입력 사이 대기 중에 지정·사용자 조작·프롬프트 상태가 바뀌면 입력하지 않는다."""
    designate(bench, SSD)
    terminals = bench.terminals

    def during_wait(terminal_id: str) -> None:
        terminals.before_write = None
        if change == "designation":
            terminals.set_test_devices(terminal_id, [SSD, "/dev/sdb"])
        elif change == "user":
            terminals.take_over(terminal_id)
            terminals._set_controller(terminal_id, "none")  # pyright: ignore[reportPrivateUsage]
        else:
            terminals._prompt_unknown.add(terminal_id)  # pyright: ignore[reportPrivateUsage]

    terminals.before_write = during_wait
    channel = RecordingChannel(True)
    key = "command" if tool == "terminal_run" else "text"
    output = await execute(bench, tool, {"terminal_id": BENCH, key: FORMAT_SSD}, channel, "bypass")
    assert channel.requests == []
    assert output.is_error
    assert "Nothing was typed" in output.content
    assert ran(bench) == []
    assert terminals.inputs == []


async def test_calls_that_did_not_rely_on_the_designation_have_no_write_guard(
    bench: World,
) -> None:
    """지정 덕에 묻지 않은 파괴적 호출만 입력 직전에 다시 확인한다."""
    designate(bench, SSD)
    terminals = bench.terminals

    def during_wait(terminal_id: str) -> None:
        terminals.set_test_devices(terminal_id, [])

    terminals.before_write = during_wait
    assert not (await run_in(bench, BENCH, "ls /dev", "bypass"))[0].is_error
    output, channel = await run_in(bench, BENCH, FORMAT_OTHER, "bypass")  # 물어서 승인받음
    assert channel.requests
    assert not output.is_error
    assert ran(bench) == ["ls /dev", FORMAT_OTHER]


async def test_exec_and_capture_runs_do_not_use_terminal_designations(bench: World) -> None:
    designate(bench, SSD)
    bench.environments.set_role("wsl:Ubuntu", "test")
    channel = RecordingChannel(True)
    arguments = {"environment_id": "wsl:Ubuntu", "command": FORMAT_SSD}
    assert not (await execute(bench, "exec_command", arguments, channel, "bypass")).is_error
    details = channel.requests[0][1]
    assert details["테스트 SSD"].startswith("적용 안 함: 테스트 SSD 지정은 기존 공유 터미널")


async def test_artifact_in_a_designated_terminal(bench: World) -> None:
    designate(bench, SSD)
    spec = ArtifactSpec(name="fmt", path="nvme", args=["format", SSD], environment_id="wsl:Ubuntu")
    bench.services.artifacts.create(bench.project.id, spec)
    channel = RecordingChannel(True)
    terminal_mode = {"name": "fmt", "mode": "terminal", "terminal_id": BENCH}
    assert not (await execute(bench, "artifact_run", terminal_mode, channel, "bypass")).is_error
    assert channel.requests == []
    assert ran(bench) == [f"nvme format {SSD}"]
    # 캡처 실행은 터미널 밖이라 지정을 쓰지 않는다
    capture = {"name": "fmt", "mode": "capture"}
    assert not (await execute(bench, "artifact_run", capture, channel, "bypass")).is_error
    assert len(channel.requests) == 1


async def test_terminal_list_shows_test_terminals_and_their_devices(bench: World) -> None:
    designate(bench, SSD, "disk:2")
    channel = RecordingChannel(True)
    output = (await execute(bench, "terminal_list", {}, channel, "ask")).content
    bench_line = next(line for line in output.splitlines() if f"id={BENCH}" in line)
    dev_line = next(line for line in output.splitlines() if f"id={DEV}" in line)
    assert bench_line.endswith(f"SSD test PC, test SSDs set by the user: {SSD}, disk:2")
    assert "test SSDs" not in dev_line


# --- 다른 호스트로 넘어가기 ---


@pytest.mark.parametrize("mode", ["ask", "bypass", "read_only"])
@pytest.mark.parametrize(
    ("name", "arguments"),
    [
        ("terminal_run", {"terminal_id": BENCH, "command": "ssh lab"}),
        ("terminal_run", {"terminal_id": DEV, "command": f"ssh root@lab {FORMAT_SSD}"}),
        ("terminal_send_input", {"terminal_id": BENCH, "text": "ssh -p 2222 lab"}),
        ("exec_command", {"environment_id": "wsl:Ubuntu", "command": "ssh lab uptime"}),
        ("exec_command", {"environment_id": "powershell", "command": "Enter-PSSession lab"}),
    ],
)
async def test_remote_hops_are_refused_without_asking(
    bench: World, name: str, arguments: dict[str, Any], mode: str
) -> None:
    designate(bench, SSD)
    channel = RecordingChannel(True)
    output = await execute(bench, name, arguments, channel, mode)
    assert output.is_error
    if mode == "read_only":
        # 계획 모드는 read_only 표식이 없는 명령 Tool을 분류하기 전에 거부한다.
        assert "not marked read-only" in output.content
    else:
        assert "logs in to another host" in output.content
        assert "terminal_open" in output.content
    assert channel.requests == []
    assert ran(bench) == [] and bench.terminals.inputs == [] and bench.exec.calls == []
    assert bench.terminals.test_devices(BENCH)[0] == (SSD,)


@pytest.mark.parametrize("mode", ["capture", "terminal"])
async def test_artifacts_may_log_in_to_another_host(bench: World, mode: str) -> None:
    """산출물 명령은 사용자가 등록한 것이라 원격 접속을 거부하지 않는다(위험 판정은 그대로)."""
    designate(bench, SSD)
    services = bench.services.artifacts
    services.create(
        bench.project.id,
        ArtifactSpec(name="up", path="ssh", args=["lab", "uptime"], environment_id="wsl:Ubuntu"),
    )
    services.create(
        bench.project.id,
        ArtifactSpec(
            name="wipe", path="ssh", args=["lab", *FORMAT_SSD.split()], environment_id="wsl:Ubuntu"
        ),
    )
    where = {"mode": mode} | ({"terminal_id": BENCH} if mode == "terminal" else {})

    channel = RecordingChannel(True)
    output = await execute(bench, "artifact_run", {"name": "up"} | where, channel, "bypass")
    assert not output.is_error, output.content
    assert channel.requests == []

    # 원격 안쪽의 장치 작업은 대상을 모른다: 지정한 장치와 이름이 같아도 "모두 허용"에서 묻는다.
    output = await execute(bench, "artifact_run", {"name": "wipe"} | where, channel, "bypass")
    assert not output.is_error, output.content
    assert len(channel.requests) == 1
    details = channel.requests[0][1]
    assert "[테스트 SSD]" not in str(details["사유"])
    if mode == "terminal":
        assert details["테스트 SSD"] == (
            "이 명령은 다른 호스트로 접속하므로 실행하면 이 터미널의 테스트 SSD 지정을 지운다"
        )

    ran_commands = ran(bench) + [call["command"] for call in bench.exec.calls]
    assert ran_commands == ["ssh lab uptime", f"ssh lab {FORMAT_SSD}"]
    if mode == "terminal":
        # 공유 터미널에 원격 셸이 남을 수 있어 입력하기 전에 지정을 지운다(이벤트 포함).
        assert bench.terminals.test_devices(BENCH)[0] == ()
        assert bench.terminals.cleared == [(BENCH, "remote_hop")]
    else:
        # 출력 캡처는 터미널 밖에서 돈다. 지정을 건드리지 않는다.
        assert bench.terminals.test_devices(BENCH)[0] == (SSD,)
        assert bench.terminals.cleared == []

    # 같은 명령을 exec_command로 보내면 여전히 거부한다.
    channel = RecordingChannel(True)
    arguments = {"environment_id": "wsl:Ubuntu", "command": "ssh lab uptime"}
    output = await execute(bench, "exec_command", arguments, channel, "bypass")
    assert output.is_error and "logs in to another host" in output.content
    assert channel.requests == []


async def test_copying_over_ssh_is_not_a_hop(bench: World) -> None:
    output, channel = await run_in(bench, BENCH, "scp build.bin lab:/tmp/", "bypass")
    assert not output.is_error
    assert channel.requests == []


# --- 컨테이너·VM 셸로 들어가기 ---


async def test_interactive_container_hop_runs_and_clears_the_designation(bench: World) -> None:
    designate(bench, SSD)
    output, channel = await run_in(bench, BENCH, "docker exec -it builder bash", "bypass")
    assert not output.is_error
    assert channel.requests == []
    assert ran(bench) == ["docker exec -it builder bash"]
    assert bench.terminals.test_devices(BENCH)[0] == ()
    assert bench.terminals.cleared == [(BENCH, "container_hop")]
    # 안쪽 셸에서는 지정이 없으므로 묻는다
    _, channel = await run_in(bench, BENCH, FORMAT_SSD, "bypass")
    assert channel.requests


async def test_container_hop_card_warns_and_denial_keeps_the_designation(bench: World) -> None:
    designate(bench, SSD)
    output, channel = await run_in(bench, BENCH, "wsl.exe", "ask", answer=False)
    assert output.is_error
    assert "지정을 지운다" in channel.requests[0][1]["테스트 SSD"]
    assert bench.terminals.test_devices(BENCH)[0] == (SSD,)

    output, _ = await run_in(bench, BENCH, "docker exec -it builder bash", "ask")
    assert not output.is_error
    assert bench.terminals.test_devices(BENCH)[0] == ()


async def test_container_hop_via_send_input_clears_too(bench: World) -> None:
    designate(bench, SSD)
    channel = RecordingChannel(True)
    arguments = {"terminal_id": BENCH, "text": "kubectl exec -it pod -- sh"}
    assert not (await execute(bench, "terminal_send_input", arguments, channel, "bypass")).is_error
    assert bench.terminals.cleared == [(BENCH, "container_hop")]


async def test_non_interactive_container_commands_keep_the_designation(bench: World) -> None:
    designate(bench, SSD)
    output, channel = await run_in(bench, BENCH, "docker exec builder make test", "bypass")
    assert not output.is_error
    assert channel.requests == []
    assert bench.terminals.test_devices(BENCH)[0] == (SSD,)


# --- 실행 직전 재판정 ---


async def test_designation_change_after_approval_stops_the_run(
    bench: World, tool_ctx: ToolContext
) -> None:
    designate(bench, SSD)
    tool = TerminalRunTool(bench.scope)
    args = TerminalRunInput(terminal_id=BENCH, command=FORMAT_SSD)
    assert not approval_of(tool, args, tool_ctx).force
    designate(bench, SSD)  # 같은 목록이어도 버전이 오른다
    with pytest.raises(ToolError, match="Nothing was run"):
        await tool.run(args, tool_ctx)
    assert ran(bench) == []


async def test_designation_removed_after_approval_stops_the_run(
    bench: World, tool_ctx: ToolContext
) -> None:
    designate(bench, SSD)
    tool = TerminalSendInputTool(bench.scope)
    args = TerminalSendInputInput(terminal_id=BENCH, text=FORMAT_SSD)
    assert not approval_of(tool, args, tool_ctx).force
    bench.terminals.clear_test_devices(BENCH, "container_hop")
    with pytest.raises(ToolError, match="Nothing was run"):
        await tool.run(args, tool_ctx)
    assert bench.terminals.inputs == []


async def test_role_change_after_approval_stops_the_run(
    bench: World, tool_ctx: ToolContext
) -> None:
    designate(bench, SSD)
    tool = TerminalRunTool(bench.scope)
    args = TerminalRunInput(terminal_id=BENCH, command=FORMAT_SSD)
    approval_of(tool, args, tool_ctx)
    bench.terminals.set_environment_role("wsl:Ubuntu", "dev")
    with pytest.raises(ToolError, match="Nothing was run"):
        await tool.run(args, tool_ctx)


async def test_user_touching_the_terminal_after_approval_stops_the_run(
    bench: World, tool_ctx: ToolContext
) -> None:
    designate(bench, SSD)
    tool = TerminalRunTool(bench.scope)
    args = TerminalRunInput(terminal_id=BENCH, command=FORMAT_SSD)
    assert not approval_of(tool, args, tool_ctx).force
    bench.terminals.take_over(BENCH)  # 이제 지정을 적용하지 않으므로 force다
    with pytest.raises(ToolError, match="Nothing was run"):
        await tool.run(args, tool_ctx)


async def test_unchanged_designation_runs_and_normal_commands_ignore_versions(
    bench: World, tool_ctx: ToolContext
) -> None:
    designate(bench, SSD)
    tool = TerminalRunTool(bench.scope)
    args = TerminalRunInput(terminal_id=BENCH, command=FORMAT_SSD)
    approval_of(tool, args, tool_ctx)
    await tool.run(args, tool_ctx)
    assert ran(bench) == [FORMAT_SSD]

    normal = TerminalRunInput(terminal_id=BENCH, command="ls /dev")
    other = tool_ctx.model_copy(update={"call_id": "second"})
    approval_of(tool, normal, other)
    designate(bench, "/dev/sdb")
    await tool.run(normal, other)
    assert ran(bench) == [FORMAT_SSD, "ls /dev"]


async def test_forced_approval_survives_only_with_the_same_designation(
    bench: World, tool_ctx: ToolContext
) -> None:
    # 지정 없이 사용자가 허용한 파괴적 호출도, 승인 뒤 지정이 바뀌면 다시 묻는다.
    tool = TerminalRunTool(bench.scope)
    args = TerminalRunInput(terminal_id=BENCH, command=FORMAT_SSD)
    assert approval_of(tool, args, tool_ctx).force
    designate(bench, SSD)
    with pytest.raises(ToolError, match="Nothing was run"):
        await tool.run(args, tool_ctx)
