"""명령 Tool의 승인: 판정 불가·파괴적 명령의 강제 승인, 실행 시점의 재판정, 공유 터미널의 입력 줄.

앞부분은 `risks` 픽스처가 명령별 분류 결과를 정해 연동 규칙만 검사한다(분류기 예외와 잘못된 반환값
포함). "터미널 입력"과 "실제 분류기" 부분은 분류기를 바꾸지 않고 실제 판정으로 검사한다. 파괴적
명령의 실제 분류 검사는 `test_tools.py`에 있다.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import Callable
from typing import Any, cast

import pytest
from agent_core import (
    RunLimits,
    Tool,
    ToolApprovalGate,
    ToolApprovalRequest,
    ToolCall,
    ToolContext,
    ToolError,
    ToolExecutor,
    ToolOutput,
    ToolRegistry,
)

from ssd_studio.agent import command_policy as command_policy_module
from ssd_studio.agent import command_tool, terminal_input
from ssd_studio.agent import tools as tools_module
from ssd_studio.agent.capabilities import policy_for
from ssd_studio.agent.mount import STUDIO_PRINCIPAL
from ssd_studio.agent.terminal_input import CLEAN_LINE, TerminalInputs, TerminalLine
from ssd_studio.agent.tools import (
    ArtifactRunInput,
    ArtifactRunTool,
    ExecCommandInput,
    ExecCommandTool,
    TerminalRunInput,
    TerminalRunTool,
    TerminalSendInputInput,
    TerminalSendInputTool,
    studio_tools,
)
from ssd_studio.errors import ConflictError, UnavailableError
from ssd_studio.models import CommandResult, Environment, ShellFamily
from ssd_studio.safety import CommandRisk, DeviceOp
from ssd_studio.services.artifacts import ArtifactSpec

from .conftest import ENVIRONMENTS, RecordingChannel, World

# 판정 불가 op(`?`)와 장치 도구 op. 연동 규칙만 보므로 사유 문구는 임의다.
LOG = DeviceOp("?", "리다이렉트 대상 $LOG의 값을 알 수 없음", (), True)
TARGET = DeviceOp("?", "dd 출력 대상 $TARGET의 값을 알 수 없음", (), True)
JOB = DeviceOp("?", "fio 작업 파일의 내용을 볼 수 없음", (), True)
DESTROY = DeviceOp("nvme format", "nvme format: 미디어 포맷(데이터 삭제)", ("/dev/nvme0n1",))
DESTROY_SHOWN = "nvme format: 미디어 포맷(데이터 삭제) (대상: /dev/nvme0n1)"  # 카드의 사유 표시

LOGGED = "make > $LOG"
WIPE = "nvme format $DEV > $LOG"
LOG_TOOL = "/opt/logtool"

UNDECIDABLE_WARNING = "이 명령이 저장 장치에 쓰는지 확인할 수 없습니다. 쓰기 대상을 확인하세요."
DESTRUCTIVE_WARNING = "저장 장치의 데이터를 지우거나 바꿀 수 있습니다. 대상 장치를 확인하세요."
LINE_MIXED = "줄 편집·제어 키가 보이는 글자와 섞여 있어 셸이 실행할 줄이 보낸 글과 다를 수 있음"
LINE_AFTER_MIXED = "앞서 보낸 입력에 줄 편집·제어 키가 섞여 있어 셸 줄에 무엇이 남았는지 알 수 없음"
LINE_AFTER_CONTROL = (
    "방향키·편집 키 등 제어 키를 보낸 뒤라 이전 명령을 다시 실행하거나 편집된 줄을 실행할 수 있음"
)
LINE_USER = (
    "사용자가 이 터미널에 입력했거나 제어권을 가져간 뒤라 줄에 사용자의 글자가 남아 있을 수 있음"
)
LINE_TOO_LONG = "이 터미널에 보낸 글이 4096자를 넘어 셸이 실행할 글을 다 확인할 수 없음"
LINE_CANCELLED = "입력을 보내다 취소되어 터미널에 무엇이 전달됐는지 알 수 없음"
LINE_LEFT_OVER = (
    "에이전트가 앞서 이 터미널에 보낸 입력이 셸 줄에 남아 있으면 명령 앞에 이어 붙음(실행 중인 "
    "프로그램이 이미 읽었으면 무관)"
)


Result = CommandRisk | Callable[[], object]


@pytest.fixture(autouse=True)
def no_echo_delay(monkeypatch: pytest.MonkeyPatch) -> None:
    """terminal_send_input이 화면을 돌려주기 전에 기다리지 않게 한다."""
    monkeypatch.setattr(tools_module, "_INPUT_ECHO_DELAY", 0.0)


@pytest.fixture
def risks(monkeypatch: pytest.MonkeyPatch) -> dict[str, Result]:
    """명령별 분류 결과. 함수를 넣으면 분류기 대신 불린다(예외, 잘못된 반환값 검사용).

    Tool과 같은 방식(위치 인자 두 개)으로만 부를 수 있다. 표에 없는 명령은 실제 분류기로 넘기지 않고
    `normal`이다. `terminal_send_input`이 붙이는 끝 줄바꿈은 떼고 찾는다.
    """
    table: dict[str, Result] = {
        LOGGED: CommandRisk((LOG,)),
        WIPE: CommandRisk((DESTROY, LOG)),
        LOG_TOOL: CommandRisk((LOG,)),
    }

    def classify(command: str, shell_family: ShellFamily, /) -> object:
        result = table.get(command.removesuffix("\n"), CommandRisk())
        return result if isinstance(result, CommandRisk) else result()

    monkeypatch.setattr(command_policy_module, "classify_command", classify)
    return table


@pytest.fixture
def ws(world: World) -> str:
    world.terminals.add("t1", workspace_id=world.workspace_id, title="build")
    world.terminals.add("t2", workspace_id=world.workspace_id, title="second")
    world.terminals.add("u1", "wsl:Ubuntu", workspace_id=world.workspace_id, title="ubuntu")
    # 누적 입력의 판정 불가도 승인하는 선택적 제한을 u1에 적용한다.
    world.terminals.set_test_devices("u1", [])
    world.terminals.add("other", workspace_id="another-workspace", title="secret")
    return world.workspace_id


@pytest.fixture
def shells(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """셸 종류별 공유 터미널: u1(POSIX, WSL), p1(PowerShell), c1(cmd)."""
    cmd = Environment(id="cmd", kind="cmd", label="Command Prompt", location="local")
    monkeypatch.setitem(ENVIRONMENTS, "cmd", (cmd, "cmd"))
    for terminal_id, environment_id in [("u1", "wsl:Ubuntu"), ("p1", "powershell"), ("c1", "cmd")]:
        world.terminals.add(terminal_id, environment_id, workspace_id=world.workspace_id)


def artifact(world: World, **changes: Any) -> str:
    spec: dict[str, Any] = {"name": "logtool", "path": LOG_TOOL, "environment_id": "wsl:Ubuntu"}
    return world.services.artifacts.create(world.project.id, ArtifactSpec(**(spec | changes))).id


def fresh(ctx: ToolContext) -> ToolContext:
    """같은 세션의 새 호출(승인 기록이 없는 호출 id)."""
    return ctx.model_copy(update={"call_id": uuid.uuid4().hex})


def approval_of(tool: Tool[Any], args: Any, ctx: ToolContext) -> ToolApprovalRequest:
    request = tool.approval(args, ctx)
    assert request is not None, tool.name
    return request


async def approved_run(tool: Tool[Any], args: Any, ctx: ToolContext) -> None:
    """승인을 거쳐 실행한다. 묻는지는 보지 않는다(분류기 판정과 무관한 준비 단계에 쓴다)."""
    approval_of(tool, args, ctx)
    await tool.run(args, ctx)


def finishes(output: str = "") -> Callable[[str, str, float], CommandResult]:
    return lambda terminal_id, command, timeout: CommandResult(output=output, exit_code=0)


def times_out(terminal_id: str, command: str, timeout: float) -> CommandResult:
    return CommandResult(output="", exit_code=None, timed_out=True)


async def execute(
    world: World, name: str, arguments: dict[str, Any], channel: RecordingChannel, mode: Any
) -> ToolOutput:
    """승인 게이트를 거쳐 호출한다(Runtime이 부르는 순서와 같다)."""
    tools = studio_tools(world.scope)
    executor = ToolExecutor(ToolRegistry(tools), policy_for(tools), RunLimits())
    call_id = uuid.uuid4().hex
    ctx = ToolContext(run_id="r", session_id="s", call_id=call_id, principal=STUDIO_PRINCIPAL)
    call = ToolCall(id=call_id, name=name, arguments=json.dumps(arguments))
    return await executor.execute(call, ctx, gate=ToolApprovalGate(approvals=channel, mode=mode))


def asked(channel: RecordingChannel) -> list[dict[str, Any]]:
    return [details for _, details in channel.requests]


# --- 판정에 따른 승인 요청 ---


def test_undecidable_calls_keep_warning_and_force_only_with_allowlist(
    world: World, ws: str, tool_ctx: ToolContext, risks: Any
) -> None:
    artifact(world)
    scope = world.scope
    calls: list[tuple[Tool[Any], Any]] = [
        (TerminalRunTool(scope), TerminalRunInput(terminal_id="t1", command=LOGGED)),
        (TerminalSendInputTool(scope), TerminalSendInputInput(terminal_id="t1", text=LOGGED)),
        (ExecCommandTool(scope), ExecCommandInput(environment_id="powershell", command=LOGGED)),
        (ArtifactRunTool(scope), ArtifactRunInput(name="logtool")),
        (
            ArtifactRunTool(scope),
            ArtifactRunInput(name="logtool", mode="terminal", terminal_id="u1"),
        ),
        # 대상을 확인할 수 없어도 일반 승인에는 경고를 남긴다. 없는 터미널, 다른 Workspace의 터미널,
        # 없는 실행 환경, 승인 시점에 아직 없는 새 터미널, 다른 실행 환경의 터미널(t1).
        (TerminalRunTool(scope), TerminalRunInput(terminal_id="missing", command=LOGGED)),
        (TerminalRunTool(scope), TerminalRunInput(terminal_id="other", command=LOGGED)),
        (TerminalSendInputTool(scope), TerminalSendInputInput(terminal_id="missing", text=LOGGED)),
        (ExecCommandTool(scope), ExecCommandInput(environment_id="ssh:gone", command=LOGGED)),
        (ArtifactRunTool(scope), ArtifactRunInput(name="logtool", mode="terminal")),
        (
            ArtifactRunTool(scope),
            ArtifactRunInput(name="logtool", mode="terminal", terminal_id="t1"),
        ),
    ]
    for tool, args in calls:
        for _ in range(2):  # 다시 평가해도 같은 결과다
            request = approval_of(tool, args, tool_ctx)
            assert request.force is (getattr(args, "terminal_id", None) == "u1"), (tool.name, args)
            # 파괴적이라고 말하지 않는다. 무엇을 알 수 없는지 사유로 보여 준다.
            assert request.details["경고"] == UNDECIDABLE_WARNING, (tool.name, args)
            assert request.details["사유"] == [LOG.reason], (tool.name, args)


def test_destructive_findings_come_first_and_normal_commands_are_not_forced(
    world: World, ws: str, tool_ctx: ToolContext, risks: Any
) -> None:
    tool = TerminalRunTool(world.scope)
    request = approval_of(tool, TerminalRunInput(terminal_id="t1", command=WIPE), tool_ctx)
    assert request.force is False and request.details["경고"] == DESTRUCTIVE_WARNING
    # 판정 불가 사유가 함께 있으면 근거 뒤에 붙인다.
    assert request.details["사유"] == [DESTROY_SHOWN, LOG.reason]

    request = approval_of(tool, TerminalRunInput(terminal_id="t1", command="echo hi"), tool_ctx)
    assert request.force is False
    assert "경고" not in request.details and "사유" not in request.details


@pytest.mark.parametrize(
    ("name", "arguments"),
    [
        ("terminal_run", {"terminal_id": "t1", "command": LOGGED}),
        ("exec_command", {"environment_id": "wsl:Ubuntu", "command": LOGGED}),
        ("artifact_run", {"name": "logtool"}),
        ("artifact_run", {"name": "logtool", "mode": "terminal", "terminal_id": "u1"}),
    ],
    ids=["terminal_run", "exec_command", "artifact_run capture", "artifact_run terminal"],
)
async def test_undecidable_calls_follow_mode_and_allowlist(
    world: World, ws: str, risks: Any, name: str, arguments: dict[str, Any]
) -> None:
    artifact(world)
    channel = RecordingChannel(answer=True)
    # u1은 허용 목록을 켰으므로 모두 허용에서도 묻는다.
    for mode in ("bypass", "bypass", "ask"):
        assert not (await execute(world, name, arguments, channel, mode)).is_error
    expected = 3 if arguments.get("terminal_id") == "u1" else 1
    assert [details["경고"] for details in asked(channel)] == [UNDECIDABLE_WARNING] * expected

    # 거절하면 실행하지 않는다. 계획(읽기 전용) 모드에서는 묻지 않고 실행하지 않는다.
    channel.answer = False
    denied = await execute(world, name, arguments, channel, "ask")
    assert denied.is_error and len(channel.requests) == expected + 1
    planned = await execute(world, name, arguments, channel, "read_only")
    assert (
        planned.is_error
        and "read-only" in planned.content
        and len(channel.requests) == expected + 1
    )
    assert len(world.terminals.commands) + len(world.exec.calls) == 3


# --- 분류 실패 ---


def test_classifier_failures_and_malformed_results_are_asked(
    world: World,
    ws: str,
    tool_ctx: ToolContext,
    risks: dict[str, Result],
    caplog: pytest.LogCaptureFixture,
) -> None:
    def boom() -> object:
        raise RuntimeError("boom")

    failures: list[tuple[Callable[[], object], str]] = [
        (boom, "RuntimeError"),
        (lambda: "normal", "TypeError"),
        (lambda: None, "TypeError"),
        (lambda: CommandRisk(cast(Any, [DESTROY])), "TypeError"),
        (lambda: CommandRisk(cast(Any, (DESTROY.reason,))), "TypeError"),
        # 문자열 하나를 대상 목록 자리에 주면 글자 단위로 보여 주게 된다.
        (lambda: CommandRisk((DeviceOp("dd", "x", cast(Any, "/dev/sda")),)), "TypeError"),
        (lambda: CommandRisk((DeviceOp("dd", "x", (), cast(Any, "yes")),)), "TypeError"),
    ]
    tool = TerminalRunTool(world.scope)
    args = TerminalRunInput(terminal_id="t1", command=LOGGED)
    world.terminals.set_test_devices("t1", [])
    for failure, error in failures:
        risks[LOGGED] = failure
        request = approval_of(tool, args, tool_ctx)
        assert request.force is True, error
        assert request.details["경고"] == UNDECIDABLE_WARNING, error
        assert request.details["사유"] == [f"명령을 분류하지 못했다(분류기 오류: {error})"], error
    # 명령 글과 예외 메시지(비밀값이 섞일 수 있다)는 로그에 남기지 않고 예외 종류만 남긴다.
    assert "RuntimeError" in caplog.text
    assert "boom" not in caplog.text
    assert LOGGED not in caplog.text


def test_unknown_shell_family_merges_the_ops_of_all_shells(
    world: World, ws: str, tool_ctx: ToolContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    by_family: dict[str, Result] = {
        "posix": CommandRisk((LOG,)),
        "powershell": CommandRisk((TARGET, LOG)),
        "cmd": CommandRisk(),
    }

    def classify(command: str, shell_family: ShellFamily, /) -> object:
        result = by_family[shell_family]
        return result if isinstance(result, CommandRisk) else result()

    monkeypatch.setattr(command_policy_module, "classify_command", classify)
    tool = TerminalRunTool(world.scope)
    missing = TerminalRunInput(terminal_id="missing", command="anything")
    request = approval_of(tool, missing, tool_ctx)
    assert request.force is False and request.details["경고"] == UNDECIDABLE_WARNING
    assert request.details["사유"] == [LOG.reason, TARGET.reason]

    # 한 셸에서라도 장치 도구 op가 있으면 파괴적 경고다. 판정 불가 사유는 그 뒤에 붙는다.
    by_family["cmd"] = CommandRisk((DESTROY, JOB))
    request = approval_of(tool, missing, tool_ctx)
    assert request.force is False and request.details["경고"] == DESTRUCTIVE_WARNING
    assert request.details["사유"] == [DESTROY_SHOWN, LOG.reason, TARGET.reason, JOB.reason]

    # 다른 셸의 분류가 실패해도 찾은 파괴적 근거는 남는다.
    def boom() -> object:
        raise RuntimeError("boom")

    by_family["posix"] = boom
    request = approval_of(tool, missing, tool_ctx)
    assert request.force is False and request.details["경고"] == DESTRUCTIVE_WARNING
    failed = "명령을 분류하지 못했다(분류기 오류: RuntimeError)"
    assert request.details["사유"] == [
        DESTROY_SHOWN,
        failed,
        TARGET.reason,
        LOG.reason,
        JOB.reason,
    ]

    # 터미널은 있는데 셸 종류를 확인하지 못해도 모든 셸 문법으로 검사한다.
    by_family["posix"] = CommandRisk((LOG,))
    by_family["cmd"] = CommandRisk()

    def unknown_family(terminal_id: str) -> ShellFamily:
        raise UnavailableError("셸 종류를 확인하지 못했다.")

    monkeypatch.setattr(world.terminals, "shell_family", unknown_family)
    t1 = TerminalRunInput(terminal_id="t1", command="anything")
    request = approval_of(tool, t1, tool_ctx)
    assert request.force is False and request.details["사유"] == [LOG.reason, TARGET.reason]
    # 모든 셸에서 normal이면 묻지 않는다.
    by_family["posix"] = by_family["powershell"] = CommandRisk()
    assert approval_of(tool, t1, tool_ctx).force is False


# --- 실행 시작 때의 재판정 ---


async def test_input_whose_line_changed_after_approval_is_not_sent(
    world: World, ws: str, tool_ctx: ToolContext
) -> None:
    send = TerminalSendInputTool(world.scope)
    answer = TerminalSendInputInput(terminal_id="u1", text="y")
    assert approval_of(send, answer, tool_ctx).force is False
    # 승인과 보내기 사이에 사용자가 터미널에 입력했다. 줄에 사용자의 글자가 남았을 수 있다.
    world.terminals.type_user("u1", "ab")
    with pytest.raises(ToolError, match="Call the tool again"):
        await send.run(answer, tool_ctx)
    assert world.terminals.inputs == []


@pytest.mark.parametrize("edited_path", ["/opt/other", LOG_TOOL], ids=["same level", "riskier"])
@pytest.mark.parametrize("terminal", [False, True], ids=["capture", "terminal"])
async def test_an_artifact_edited_after_approval_is_not_run(
    world: World, ws: str, tool_ctx: ToolContext, risks: Any, edited_path: str, terminal: bool
) -> None:
    artifact_id = artifact(world, path="/opt/harmless")
    runner = ArtifactRunTool(world.scope)
    if terminal:
        args = ArtifactRunInput(name="logtool", mode="terminal", terminal_id="u1")
    else:
        args = ArtifactRunInput(name="logtool")
    assert approval_of(runner, args, tool_ctx).force is False
    # 승인 카드에 보인 명령 줄과 다르면 판정 단계가 같아도 실행하지 않는다.
    spec = ArtifactSpec(name="logtool", path=edited_path, environment_id="wsl:Ubuntu")
    world.services.artifacts.update(world.project.id, artifact_id, spec)
    with pytest.raises(ToolError, match="Call the tool again"):
        await runner.run(args, tool_ctx)
    assert world.exec.calls == [] and world.terminals.commands == []


@pytest.mark.parametrize(
    "changes",
    [{"cwd": "/srv/other"}, {"environment_id": "ssh:lab"}],
    ids=["cwd", "environment"],
)
@pytest.mark.parametrize("terminal", [False, True], ids=["capture", "terminal"])
async def test_an_artifact_moved_after_approval_is_not_run(
    world: World,
    ws: str,
    tool_ctx: ToolContext,
    risks: Any,
    changes: dict[str, Any],
    terminal: bool,
) -> None:
    artifact_id = artifact(world, path="/opt/harmless")
    runner = ArtifactRunTool(world.scope)
    if terminal:
        args = ArtifactRunInput(name="logtool", mode="terminal", terminal_id="u1")
    else:
        args = ArtifactRunInput(name="logtool")
    assert approval_of(runner, args, tool_ctx).force is False
    # 명령 줄은 같아도 실행 환경이나 작업 디렉터리가 승인 카드와 다르면 실행하지 않는다.
    spec: dict[str, Any] = {
        "name": "logtool",
        "path": "/opt/harmless",
        "environment_id": "wsl:Ubuntu",
    }
    world.services.artifacts.update(world.project.id, artifact_id, ArtifactSpec(**(spec | changes)))
    with pytest.raises(ToolError, match="Call the tool again"):
        await runner.run(args, tool_ctx)
    assert world.exec.calls == [] and world.terminals.commands == []


async def test_a_forced_command_is_not_run_when_input_was_typed_after_approval(
    world: World, ws: str, tool_ctx: ToolContext, risks: Any
) -> None:
    run = TerminalRunTool(world.scope)
    logged = TerminalRunInput(terminal_id="t1", command=LOGGED)
    world.terminals.set_test_devices("t1", [])
    assert approval_of(run, logged, tool_ctx).force is True  # 사용자가 카드를 보고 허용한다
    # 카드가 떠 있는 동안 다른 세션이 Enter 없이 입력을 보냈다. 명령이 그 뒤에 이어 붙는다.
    other = tool_ctx.model_copy(update={"run_id": "run-other", "session_id": "other"})
    send = TerminalSendInputTool(world.scope)
    await send.run(TerminalSendInputInput(terminal_id="t1", text="abc", press_enter=False), other)
    with pytest.raises(ToolError, match="Call the tool again"):
        await run.run(logged, tool_ctx)
    assert world.terminals.commands == []


async def test_evicted_approval_records_only_run_calls_that_need_no_question(
    world: World, ws: str, tool_ctx: ToolContext, risks: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(command_tool, "_MAX_APPROVED", 2)
    tool = TerminalRunTool(world.scope)
    logged = TerminalRunInput(terminal_id="t1", command=LOGGED)
    echo = TerminalRunInput(terminal_id="t1", command="echo hi")
    calls = [fresh(tool_ctx) for _ in range(4)]
    approval_of(tool, logged, calls[0])
    approval_of(tool, echo, calls[1])
    approval_of(tool, logged, calls[2])
    approval_of(tool, logged, calls[3])  # 가장 오래된 두 기록이 밀려난다
    with pytest.raises(ToolError, match="Call the tool again"):
        await tool.run(logged, calls[0])  # 물어야 하는 호출은 기록 없이 실행하지 않는다
    await tool.run(echo, calls[1])  # 묻지 않아도 되는 호출은 실행한다
    await tool.run(logged, calls[3])
    assert [command for _, command, _ in world.terminals.commands] == ["echo hi", LOGGED]


async def test_a_command_that_became_riskier_after_approval_is_not_run(
    world: World, ws: str, tool_ctx: ToolContext, risks: dict[str, Result]
) -> None:
    tool = TerminalRunTool(world.scope)
    logged = TerminalRunInput(terminal_id="t1", command=LOGGED)
    request = approval_of(tool, logged, tool_ctx)
    assert request.force is False and request.details["경고"] == UNDECIDABLE_WARNING
    # 같은 명령 줄이어도 실행 때 파괴적으로 판정되면 사용자가 본 경고와 다르므로 실행하지 않는다.
    risks[LOGGED] = CommandRisk((DESTROY, LOG))
    with pytest.raises(ToolError, match="Call the tool again"):
        await tool.run(logged, tool_ctx)
    assert world.terminals.commands == []


async def test_a_call_without_an_approval_record_only_runs_when_it_needs_no_question(
    world: World, ws: str, tool_ctx: ToolContext, risks: Any
) -> None:
    tool = TerminalRunTool(world.scope)
    await tool.run(TerminalRunInput(terminal_id="t1", command="echo hi"), fresh(tool_ctx))
    with pytest.raises(ToolError, match="Call the tool again"):
        await tool.run(TerminalRunInput(terminal_id="t1", command=LOGGED), fresh(tool_ctx))
    assert [command for _, command, _ in world.terminals.commands] == ["echo hi"]


# --- 터미널에 보낸 입력의 기억 ---


@pytest.mark.parametrize(
    ("outcome", "after"),
    [
        ("finished", CLEAN_LINE),
        ("timed_out", TerminalLine("abc")),
        ("interrupted", TerminalLine("abc")),
        ("no_exit", TerminalLine("abc")),
        ("error", TerminalLine("abc")),
        ("cancelled", TerminalLine("abc", LINE_CANCELLED)),
    ],
)
async def test_only_a_finished_terminal_command_clears_the_sent_input(
    world: World, ws: str, tool_ctx: ToolContext, outcome: str, after: TerminalLine
) -> None:
    def ends(terminal_id: str, command: str, timeout: float) -> CommandResult:
        if outcome == "timed_out":
            return CommandResult(output="", exit_code=None, timed_out=True)
        if outcome == "interrupted":
            return CommandResult(output="", exit_code=None, interrupted=True)
        if outcome == "no_exit":
            return CommandResult(output="", exit_code=None)
        if outcome == "cancelled":
            raise asyncio.CancelledError
        return CommandResult(output="", exit_code=0)

    send = TerminalSendInputTool(world.scope)
    abc = TerminalSendInputInput(terminal_id="t1", text="abc", press_enter=False)
    await approved_run(send, abc, fresh(tool_ctx))
    world.terminals.on_run = ends
    if outcome == "error":
        # 서비스는 입력하기 전에만 오류를 낸다.
        world.terminals.error = ConflictError("busy", code="terminal_busy")
    run = TerminalRunTool(world.scope)
    echo = TerminalRunInput(terminal_id="t1", command="echo hi")
    if outcome in ("cancelled", "error"):
        with pytest.raises((asyncio.CancelledError, ToolError)):
            await approved_run(run, echo, fresh(tool_ctx))
    else:
        await approved_run(run, echo, fresh(tool_ctx))
    # 정상 종료(끝 표식 확인)만 깨끗한 프롬프트로 본다. 취소되면 명령을 입력했는지 모른다.
    assert world.scope.terminal_inputs.line("t1") == after


async def test_input_that_may_not_have_been_sent_makes_the_terminal_unknown(
    world: World, ws: str, tool_ctx: ToolContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    inputs = world.scope.terminal_inputs
    send = TerminalSendInputTool(world.scope)
    answer = TerminalSendInputInput(terminal_id="u1", text="y")
    # 서비스가 보내기 전에 거부하면 보낸 글은 그대로다.
    world.terminals.error = ConflictError("busy", code="agent_in_control")
    with pytest.raises(ToolError):
        await approved_run(send, answer, fresh(tool_ctx))
    assert inputs.line("u1").clean
    world.terminals.error = None

    # 보내다 취소되면 무엇이 전달됐는지 모른다. Ctrl-C 전까지 묻는다.
    async def cancelled(terminal_id: str, text: str, *, guard: object = None) -> None:
        raise asyncio.CancelledError

    monkeypatch.setattr(world.terminals, "send_agent_input", cancelled)
    with pytest.raises(asyncio.CancelledError):
        await approved_run(send, answer, fresh(tool_ctx))
    assert inputs.line("u1") == TerminalLine("y\n", LINE_CANCELLED)
    request = approval_of(send, answer, fresh(tool_ctx))
    assert request.force is True and request.details["사유"] == [LINE_CANCELLED]


async def test_exec_skips_terminal_snapshots_when_no_input_is_tracked(
    world: World, tool_ctx: ToolContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unexpected_list() -> None:
        pytest.fail("No terminal input to prune")

    monkeypatch.setattr(world.terminals, "list", unexpected_list)
    tool = ExecCommandTool(world.scope)
    await approved_run(tool, ExecCommandInput(environment_id="ssh:lab", command="echo"), tool_ctx)


async def test_input_sent_to_closed_terminals_is_forgotten(
    world: World, ws: str, tool_ctx: ToolContext
) -> None:
    inputs = world.scope.terminal_inputs
    send = TerminalSendInputTool(world.scope)
    for terminal_id in ("t1", "t2"):
        abc = TerminalSendInputInput(terminal_id=terminal_id, text="abc", press_enter=False)
        await approved_run(send, abc, fresh(tool_ctx))
    await world.terminals.close("t2")
    # 다음 승인 평가에서 살아 있는 터미널 밖의 상태를 지운다.
    run = TerminalRunTool(world.scope)
    approval_of(run, TerminalRunInput(terminal_id="missing", command="echo"), tool_ctx)
    assert inputs.line("t1") == TerminalLine("abc") and inputs.line("t2").clean


def test_terminal_inputs_keep_only_lines_that_are_not_clean() -> None:
    inputs = TerminalInputs(max_terminals=1)
    for index in range(3):
        inputs.set_line(f"clean{index}", CLEAN_LINE)  # 깨끗한 줄은 두지 않으므로 한도와 무관
    inputs.set_line("a", TerminalLine("abc"))
    inputs.set_line("a", TerminalLine("abcd"))  # 같은 터미널은 수를 늘리지 않는다
    assert inputs.line("a") == TerminalLine("abcd") and inputs.line("z").clean
    inputs.set_line("a", CLEAN_LINE)
    inputs.set_line("b", TerminalLine("", "x"))
    assert inputs.line("a").clean and inputs.line("b") == TerminalLine("", "x")
    inputs.retain(["a"])
    assert inputs.line("b").clean


def test_terminal_inputs_distrust_every_terminal_when_they_overflow(
    caplog: pytest.LogCaptureFixture,
) -> None:
    inputs = TerminalInputs(max_terminals=2)
    inputs.set_line("a", TerminalLine("abc"))
    inputs.set_line("b", TerminalLine("", "x"))
    assert inputs.line("z").clean
    # 넘치면 어느 것도 골라 버릴 수 없다(버린 터미널을 깨끗한 줄로 잘못 보게 된다). 모두 알 수 없는
    # 것으로 보고, 비워도 되돌리지 않는다.
    inputs.set_line("c", TerminalLine("abc"))
    assert not inputs.has_lines
    assert "한도(2)" in caplog.text
    for terminal_id in ("a", "c", "z"):
        assert inputs.line(terminal_id).unknown is not None
    inputs.set_line("a", CLEAN_LINE)
    assert inputs.line("a").unknown is not None
    # 넘친 뒤로는 새로 두지 않는다(다시 넘쳐 경고하지 않는다).
    for terminal_id in ("d", "e", "f"):
        inputs.set_line(terminal_id, TerminalLine("abc"))
    assert len([r for r in caplog.records if "한도(2)" in r.getMessage()]) == 1


# --- 터미널 입력(실제 분류기, "모두 허용" 모드) ---


async def type_into(
    world: World,
    channel: RecordingChannel,
    text: str,
    *,
    press_enter: bool = True,
    terminal_id: str = "u1",
) -> ToolOutput:
    arguments = {"terminal_id": terminal_id, "text": text, "press_enter": press_enter}
    output = await execute(world, "terminal_send_input", arguments, channel, "bypass")
    assert not output.is_error, output.content
    return output


async def test_fragments_of_one_line_are_classified_together(world: World, ws: str) -> None:
    channel = RecordingChannel(answer=True)
    await type_into(world, channel, "dd if=/dev/zero of=/de", press_enter=False)
    assert asked(channel) == []  # 조각만으로는 normal이다
    await type_into(world, channel, "v/nvme0n1 bs=1M")
    [card] = asked(channel)
    assert card["경고"] == DESTRUCTIVE_WARNING
    assert any("/dev/nvme0n1" in reason for reason in card["사유"])
    assert card["줄에 남은 입력"] == "dd if=/dev/zero of=/de"
    assert [text for _, text in world.terminals.inputs] == [
        "dd if=/dev/zero of=/de",
        "v/nvme0n1 bs=1M\r",
    ]


async def test_a_line_typed_one_character_at_a_time_is_classified_as_a_whole(
    world: World, ws: str
) -> None:
    channel = RecordingChannel(answer=True)
    for char in "dd if=/dev/zero of=/dev/":
        await type_into(world, channel, char, press_enter=False)
    assert asked(channel) == []  # 장치 이름이 붙기 전에는 normal이다
    for char in "sda":
        await type_into(world, channel, char, press_enter=False)
    # 장치 경로가 이어진 뒤로는 줄 끝이 없어도 매번 파괴적으로 묻는다.
    assert [card["경고"] for card in asked(channel)] == [DESTRUCTIVE_WARNING] * 3
    assert asked(channel)[0]["줄에 남은 입력"] == "dd if=/dev/zero of=/dev/"
    await type_into(world, channel, "")  # Enter만
    assert len(channel.requests) == 4
    card = asked(channel)[-1]
    assert card["입력"] == "<Enter>" and card["경고"] == DESTRUCTIVE_WARNING
    assert card["줄에 남은 입력"] == "dd if=/dev/zero of=/dev/sda"


@pytest.mark.parametrize(
    ("terminal_id", "first", "second"),
    [
        ("u1", "cat a >\\", "/dev/sda"),
        ("u1", "dd if=/dev/zero \\", "of=/dev/sda"),
        ("u1", "d\\", "d if=/dev/zero of=/dev/sda"),
        ("u1", "echo x >\\", "/dev/sda"),
        ("c1", "for^", "mat D: /q /y"),
        ("c1", "disk^", "part /s w.txt"),
    ],
)
async def test_continued_lines_are_classified_together(
    world: World, shells: None, terminal_id: str, first: str, second: str
) -> None:
    world.terminals.set_test_devices(terminal_id, [])
    # 줄 끝에서 보낸 글을 비우면 이어 쓰기 상태의 다음 줄이 따로 분류되어 묻지 않고 실행된다.
    channel = RecordingChannel(answer=True)
    await type_into(world, channel, first, terminal_id=terminal_id)
    assert asked(channel) == []  # 첫 줄만으로는 normal이다
    await type_into(world, channel, second, terminal_id=terminal_id)
    [card] = asked(channel)
    assert card["경고"] == DESTRUCTIVE_WARNING
    assert card["줄에 남은 입력"] == first + "<Enter>"


async def test_sent_input_is_kept_until_ctrl_c_or_a_finished_command(world: World, ws: str) -> None:
    channel = RecordingChannel(answer=True)
    # 줄 끝에서 비우지 않는다. 한 번 파괴적으로 판정된 글이 남아 이후 입력도 묻는다(의도한 동작).
    await type_into(world, channel, "dd if=/dev/zero of=/dev/sda")
    await type_into(world, channel, "y")
    assert [card["경고"] for card in asked(channel)] == [DESTRUCTIVE_WARNING] * 2
    # Ctrl-C만 보내면 비운다(묻지 않는다).
    await type_into(world, channel, "\x03", press_enter=False)
    await type_into(world, channel, "y")
    assert len(channel.requests) == 2

    # 시한을 넘긴 명령은 비우지 않는다(실행 중인 프로그램이 입력을 읽었는지 모른다).
    await type_into(world, channel, "dd if=/dev/zero of=/dev/sda")
    world.terminals.on_run = times_out
    sleep = {"terminal_id": "u1", "command": "sleep 100"}
    assert not (await execute(world, "terminal_run", sleep, channel, "bypass")).is_error
    assert asked(channel)[-1]["사유"] == [LINE_LEFT_OVER]  # 남은 글 때문에 묻는다
    await type_into(world, channel, "y")
    assert len(channel.requests) == 5 and asked(channel)[-1]["경고"] == DESTRUCTIVE_WARNING

    # 에이전트 명령이 정상 종료하면(끝 표식 확인) 깨끗한 프롬프트라 비운다.
    world.terminals.on_run = finishes()
    echo = {"terminal_id": "u1", "command": "echo hi"}
    assert not (await execute(world, "terminal_run", echo, channel, "bypass")).is_error
    assert len(channel.requests) == 6 and asked(channel)[-1]["사유"] == [LINE_LEFT_OVER]
    await type_into(world, channel, "y")
    assert len(channel.requests) == 6


async def test_control_keys_followed_by_a_line_end_are_asked(world: World, ws: str) -> None:
    channel = RecordingChannel(answer=True)
    # 방향키·Ctrl-P(이전 명령), Ctrl-Y(붙여넣기) 뒤의 줄 끝은 이전 명령이나 편집된 줄을 실행할 수
    # 있다. 같은 입력 안의 Enter도 같다.
    for keys in ("\x1b[A", "\x1bOA", "\x10", "\x19"):
        await type_into(world, channel, keys)
        assert asked(channel)[-1]["사유"] == [LINE_AFTER_CONTROL], repr(keys)
        await type_into(world, channel, "\x03", press_enter=False)
    assert len(channel.requests) == 4

    # 나눠 보내도 같다. 줄 끝이 없는 방향키는 줄을 실행하지 않으므로 묻지 않는다.
    await type_into(world, channel, "\x1b[A", press_enter=False)
    await type_into(world, channel, "\x1b[B", press_enter=False)
    assert len(channel.requests) == 4
    await type_into(world, channel, "")
    assert len(channel.requests) == 5 and asked(channel)[-1]["줄에 남은 입력"] == "(알 수 없음)"
    # Ctrl-C 전까지 계속 알 수 없다(줄 끝으로 돌아오지 않는다).
    await type_into(world, channel, "y")
    assert len(channel.requests) == 6 and asked(channel)[-1]["사유"] == [LINE_AFTER_CONTROL]
    # 알 수 없는 상태에서 줄을 실행할 수 있는 제어 키(Ctrl-O)도 묻는다.
    await type_into(world, channel, "\x0f", press_enter=False)
    assert len(channel.requests) == 7
    await type_into(world, channel, "\x03", press_enter=False)
    await type_into(world, channel, "y")
    assert len(channel.requests) == 7


async def test_line_editing_keys_mixed_with_text_are_asked(world: World, ws: str) -> None:
    channel = RecordingChannel(answer=True)
    # 보이는 글자와 백스페이스가 섞이면 분류한 글과 실행될 줄이 다르다.
    await type_into(world, channel, "dd if=/dev/zero of=/tmp/x" + "\x7f" * 6 + "/dev/sda")
    [card] = asked(channel)
    assert card["경고"] == UNDECIDABLE_WARNING and card["사유"] == [LINE_MIXED]
    # 그 뒤로는 알 수 없는 상태라 평범한 답도 묻는다.
    await type_into(world, channel, "y")
    assert len(channel.requests) == 2 and asked(channel)[-1]["사유"] == [LINE_AFTER_MIXED]

    # 나눠 보내도 같다: 보낸 글 뒤의 편집 키는 묻지 않지만 그 뒤의 글자와 줄 끝은 묻는다.
    await type_into(world, channel, "\x03", press_enter=False)
    await type_into(world, channel, "dd if=/dev/zero of=/tmp/x", press_enter=False)
    await type_into(world, channel, "\x7f" * 6, press_enter=False)
    assert len(channel.requests) == 2
    await type_into(world, channel, "/dev/sda")
    assert len(channel.requests) == 3 and asked(channel)[-1]["사유"] == [LINE_AFTER_CONTROL]
    shown = "(알 수 없음. 아는 부분: dd if=/dev/zero of=/tmp/x)"
    assert asked(channel)[-1]["줄에 남은 입력"] == shown

    # 엄격한 CSI·SS3가 아닌 ESC(Alt 조합, OSC)는 ESC 하나만 제어 입력이고 뒤 글자는 보이는 글자로
    # 남아 섞임으로 묻는다. OSC 안의 글도 분류한다.
    for text in ("\x1bb", "\x1b]0;dd if=/dev/zero of=/dev/sda", "\x1b[A --force"):
        await type_into(world, channel, "\x03", press_enter=False)
        before = len(channel.requests)
        await type_into(world, channel, text)
        assert len(channel.requests) == before + 1, repr(text)
        assert LINE_MIXED in asked(channel)[-1]["사유"], repr(text)
    assert asked(channel)[-2]["경고"] == DESTRUCTIVE_WARNING


async def test_plain_answers_are_still_not_asked(world: World, ws: str) -> None:
    channel = RecordingChannel(answer=False)  # 묻는다면 거절되어 실패한다
    await type_into(world, channel, "y")
    await type_into(world, channel, "n")
    await type_into(world, channel, "\x03", press_enter=False)  # Ctrl-C만
    await type_into(world, channel, "\x04", press_enter=False)  # Ctrl-D만
    await type_into(world, channel, "\x03", press_enter=False)
    await type_into(world, channel, "\t", press_enter=False)  # Tab만
    await type_into(world, channel, "\x1b[B", press_enter=False)  # 방향키만
    await type_into(world, channel, "\x03")  # Ctrl-C 뒤 Enter
    await type_into(world, channel, "q", press_enter=False)
    assert asked(channel) == []
    assert len(world.terminals.inputs) == 9


async def test_user_input_makes_the_terminal_unknown_until_ctrl_c(world: World, ws: str) -> None:
    channel = RecordingChannel(answer=True)
    world.terminals.type_user("u1", "ab")  # 사용자가 무엇인가 쳤다
    await type_into(world, channel, "y")
    [card] = asked(channel)
    assert card["경고"] == UNDECIDABLE_WARNING and card["사유"] == [LINE_USER]
    assert card["줄에 남은 입력"] == "(알 수 없음)"
    # 에이전트 입력이 제어권을 돌려줘도("none") 줄은 Ctrl-C 전까지 알 수 없다.
    assert world.terminals.get("u1").controller == "none"
    await type_into(world, channel, "y")
    assert len(channel.requests) == 2 and asked(channel)[-1]["사유"] == [LINE_USER]
    await type_into(world, channel, "\x03", press_enter=False)
    await type_into(world, channel, "y")
    assert len(channel.requests) == 2


async def test_terminal_run_after_sent_input_is_asked(world: World, ws: str) -> None:
    channel = RecordingChannel(answer=True)
    await type_into(world, channel, "dd if=/dev/zero of=/de", press_enter=False)
    echo = {"terminal_id": "u1", "command": "echo hi"}
    assert not (await execute(world, "terminal_run", echo, channel, "bypass")).is_error
    [card] = asked(channel)
    assert card["경고"] == UNDECIDABLE_WARNING and card["사유"] == [LINE_LEFT_OVER]
    assert card["줄에 남은 입력"] == "dd if=/dev/zero of=/de"
    # 명령이 정상 종료해 보낸 글을 비웠다.
    assert not (await execute(world, "terminal_run", echo, channel, "bypass")).is_error
    assert len(channel.requests) == 1

    # 사용자가 줄 끝 없이 입력했으면 서비스가 그 줄만 지운다. 에이전트가 남긴 이어 쓰기 상태는
    # 남으므로 묻는다. 제어권만 가져간 경우(줄을 지우지 않음)도 묻는다.
    users = [
        lambda: world.terminals.type_user("u1", "ls"),
        lambda: world.terminals.take_over("u1"),
    ]
    for user in users:
        await type_into(world, channel, "cat a >\\")
        before = len(channel.requests)
        user()
        assert not (await execute(world, "terminal_run", echo, channel, "bypass")).is_error
        assert len(channel.requests) == before + 1
        assert asked(channel)[-1]["사유"] == [LINE_LEFT_OVER]
    assert world.terminals.line_clears == ["u1"]

    # 에이전트가 보낸 글이 없으면 사용자가 치다 만 줄은 서비스가 지우므로 묻지 않는다.
    world.terminals.type_user("u1", "ls")
    before = len(channel.requests)
    assert not (await execute(world, "terminal_run", echo, channel, "bypass")).is_error
    assert len(channel.requests) == before and world.terminals.line_clears == ["u1", "u1"]


async def test_sent_input_longer_than_the_limit_is_asked(world: World, ws: str) -> None:
    channel = RecordingChannel(answer=True)
    await type_into(world, channel, "a" * 4000, press_enter=False)
    assert asked(channel) == []
    await type_into(world, channel, "a" * 200, press_enter=False)
    [card] = asked(channel)
    assert card["경고"] == UNDECIDABLE_WARNING and card["사유"] == [LINE_TOO_LONG]
    # 잘라 버리고 계속하지 않는다. Ctrl-C 전까지 알 수 없는 상태로 묻는다.
    await type_into(world, channel, "")
    assert len(channel.requests) == 2 and asked(channel)[-1]["사유"] == [LINE_TOO_LONG]
    await type_into(world, channel, "\x03", press_enter=False)
    await type_into(world, channel, "y")
    assert len(channel.requests) == 2


@pytest.mark.parametrize(
    ("text", "units"),
    [
        ("ab\r\ncd\re\n", ["a", "b", "\n", "c", "d", "\n", "e", "\n"]),
        ("\x1b[A\x1b[1;5C\x1bOB\x1b[3~", ["\x1b[A", "\x1b[1;5C", "\x1bOB", "\x1b[3~"]),
        ("\x1b[200~x", ["\x1b[200~", "x"]),
        # 엄격한 CSI·SS3가 아니면 ESC 하나만 단위이고 뒤 글자는 그대로 남는다(줄 끝을 삼키지
        # 않는다).
        ("\x1b]0;t\x07\r", ["\x1b", "]", "0", ";", "t", "\x07", "\n"]),
        ("\x1bb", ["\x1b", "b"]),
        ("\x1b[1;", ["\x1b", "[", "1", ";"]),
        ("\x1b[\r", ["\x1b", "[", "\n"]),
        ("\x1bO\n", ["\x1b", "O", "\n"]),
        ("\x1b", ["\x1b"]),
    ],
)
def test_input_units(text: str, units: list[str]) -> None:
    assert terminal_input._input_units(text) == units


@pytest.mark.parametrize(
    ("before", "text", "classified", "reason", "after"),
    [
        # 줄 끝은 "\n"으로 이어 붙인다. 끝 개행과 press_enter의 "\r"이 겹치면 줄 끝이 둘이다.
        (CLEAN_LINE, "ls\r", "ls\n", None, TerminalLine("ls\n")),
        (CLEAN_LINE, "ls\n\r", "ls\n\n", None, TerminalLine("ls\n\n")),
        (CLEAN_LINE, "ls\r\n", "ls\n", None, TerminalLine("ls\n")),
        (CLEAN_LINE, "ls", "ls", None, TerminalLine("ls")),
        (CLEAN_LINE, "한\r\r\n글", "한\n\n글", None, TerminalLine("한\n\n글")),
        (TerminalLine("a", "x"), "", "a", None, TerminalLine("a", "x")),
        (CLEAN_LINE, "a\x9fb", "ab", LINE_MIXED, TerminalLine("ab", LINE_AFTER_MIXED)),
        (CLEAN_LINE, "a\x0bb", "ab", LINE_MIXED, TerminalLine("ab", LINE_AFTER_MIXED)),
        (
            TerminalLine("cat a >\\\n"),
            "x\r",
            "cat a >\\\nx\n",
            None,
            TerminalLine("cat a >\\\nx\n"),
        ),
        # Ctrl-C는 비운다(알 수 없는 상태도). 제어 입력만 있는 입력 안에서도 그 자리에서 비운다.
        (TerminalLine("abc", "x"), "\x03", "", None, CLEAN_LINE),
        (TerminalLine("abc", "x"), "\x03\r", "\n", None, TerminalLine("\n")),
        (TerminalLine("abc"), "\x1b[A\x03", "", None, CLEAN_LINE),
        # 줄을 실행하지 않는 제어 입력만: 묻지 않고 알 수 없는 상태가 된다.
        (CLEAN_LINE, "\x1b[A", "", None, TerminalLine("", LINE_AFTER_CONTROL)),
        (TerminalLine("ab"), "\t", "ab", None, TerminalLine("ab", LINE_AFTER_CONTROL)),
        (TerminalLine("", "x"), "\x04", "", None, TerminalLine("", "x")),
        # 그 뒤의 줄 끝은 묻는다(같은 입력 안도).
        (
            CLEAN_LINE,
            "\x1b[A\r",
            "\n",
            LINE_AFTER_CONTROL,
            TerminalLine("\n", LINE_AFTER_CONTROL),
        ),
        # 줄을 실행할 수 있는 제어 입력: 알 수 없는 상태에서만 묻는다.
        (CLEAN_LINE, "\x0f", "", None, TerminalLine("", LINE_AFTER_CONTROL)),
        (TerminalLine("", "x"), "\x0f", "", "x", TerminalLine("", LINE_AFTER_CONTROL)),
        (
            TerminalLine("", "x"),
            "\x1b[13;28;13;1;0;1_",
            "",
            "x",
            TerminalLine("", LINE_AFTER_CONTROL),
        ),
        # 보이는 글자와 섞이면 묻고 알 수 없는 상태가 된다. 분류할 글은 보이는 글자로 만든다.
        (CLEAN_LINE, "ab\x7fc\r", "abc\n", LINE_MIXED, TerminalLine("abc\n", LINE_AFTER_MIXED)),
        (CLEAN_LINE, "x\x03y", "xy", LINE_MIXED, TerminalLine("xy", LINE_AFTER_MIXED)),
        (
            CLEAN_LINE,
            "\x1b]0;rm\x07\r",
            "]0;rm\n",
            LINE_MIXED,
            TerminalLine("]0;rm\n", LINE_AFTER_MIXED),
        ),
        # 알 수 없는 상태의 글자는 묻고, 아는 만큼 이어 붙인다.
        (TerminalLine("ab", "x"), "c", "abc", "x", TerminalLine("abc", "x")),
    ],
)
def test_compose_input(
    before: TerminalLine, text: str, classified: str, reason: str | None, after: TerminalLine
) -> None:
    composed = terminal_input.compose_input(before, text)
    assert (composed.text, composed.unknown, composed.after) == (classified, reason, after)


def test_compose_input_keeps_the_tail_of_input_over_the_limit() -> None:
    sent = "a" * 4000 + "b" * 200
    composed = terminal_input.compose_input(TerminalLine("a" * 4000), "b" * 200)
    assert (composed.text, composed.unknown) == (sent, LINE_TOO_LONG)
    assert composed.after == TerminalLine(sent[-4096:], LINE_TOO_LONG)


# --- 실제 분류기 ---


async def test_build_after_agent_input_needs_no_forced_approval(world: World, shells: None) -> None:
    channel = RecordingChannel(answer=False)
    await type_into(world, channel, "y")
    build = {"terminal_id": "u1", "command": "cmake --build build -j 8"}
    result = await execute(world, "terminal_run", build, channel, "bypass")
    assert not result.is_error and not channel.requests
    assert [cmd for _, cmd, _ in world.terminals.commands] == [build["command"]]
    assert (await execute(world, "terminal_run", build, channel, "ask")).is_error
    assert len(channel.requests) == 1


@pytest.mark.parametrize("command", ["dd if=fw.bin of=$TARGET", "sudo nvme format $DEV"])
async def test_real_unknown_target_commands_are_not_forced_by_default(
    world: World, shells: None, command: str
) -> None:
    channel = RecordingChannel(answer=True)
    # 대상이 불명확하다는 이유로 강제 승인하지 않는다.
    calls: list[tuple[str, dict[str, Any]]] = [
        ("terminal_run", {"terminal_id": "u1", "command": command}),
        ("exec_command", {"environment_id": "wsl:Ubuntu", "command": command}),
        ("terminal_send_input", {"terminal_id": "u1", "text": command}),
    ]
    for name, arguments in calls:
        for _ in range(2):
            assert not (await execute(world, name, arguments, channel, "bypass")).is_error
    assert channel.requests == []
    assert [c for _, c, _ in world.terminals.commands] == [command, command]
    assert len(world.exec.calls) == 2 and len(world.terminals.inputs) == 2


@pytest.mark.parametrize(
    ("terminal_id", "command", "destructive"),
    [
        # 출처를 모르는 변수로의 일반 쓰기는 범위 밖이다(묻지 않는다).
        ("u1", "make > $LOG 2>&1", False),
        ("u1", "LOG=$(pick); make > $LOG", False),
        ("p1", "Get-Content a > $LOG", False),
        ("p1", "Get-Content a > $env:LOG", False),
        ("c1", "type a > %LOG%", False),
        # 장치 도구의 대상 자리가 모르는 값이면 대상 모름으로 분류한다.
        ("u1", "dd if=fw.bin of=$TARGET", True),
        ("u1", "dd of=$(cat target)", True),
        # 같은 줄에서 값을 정하면 값이 보인다.
        ("u1", "LOG=/dev/nvme0n1; make > $LOG", True),
        ("u1", "make > $LOG; dd if=/dev/zero of=/dev/sda", True),
        # 대입과 source 자체는 쓰지 않는다.
        ("u1", "LOG=/dev/nvme0n1", False),
        ("u1", "source ./env.sh", False),
    ],
)
def test_real_classification_decides_the_request(
    world: World,
    shells: None,
    tool_ctx: ToolContext,
    terminal_id: str,
    command: str,
    destructive: bool,
) -> None:
    request = approval_of(
        TerminalRunTool(world.scope),
        TerminalRunInput(terminal_id=terminal_id, command=command),
        tool_ctx,
    )
    assert not request.force
    assert request.details.get("경고") == (DESTRUCTIVE_WARNING if destructive else None)
