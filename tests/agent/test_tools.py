"""Agent Tool: 서비스 호출, 승인 내용, 파괴적 명령의 강제 승인, Workspace 제한.

판정 불가 명령, 실행 시점의 재판정, 터미널 입력 줄은 `test_command_approval.py`에 있다.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
from agent_core import (
    CapabilityToolPolicy,
    RunLimits,
    Tool,
    ToolApprovalGate,
    ToolCall,
    ToolContext,
    ToolError,
    ToolExecutor,
    ToolOutput,
    ToolRegistry,
)
from agent_openai import parse_local_llm_config
from agent_server.composition import WebToolProfile
from agent_workspace import FS_READ_CAPABILITY, FS_WRITE_CAPABILITY
from pydantic import ValidationError

from ssd_studio.agent import command_policy as command_policy_module
from ssd_studio.agent import tools as tools_module
from ssd_studio.agent.capabilities import policy_for
from ssd_studio.agent.context import StudioContextProvider
from ssd_studio.agent.delegation import ChainTasks, ParallelTasks
from ssd_studio.agent.hub import tool_profile
from ssd_studio.agent.mount import STUDIO_PRINCIPAL
from ssd_studio.agent.providers import ClaudeProvider, CodexProvider, LocalProvider, OpenAIProvider
from ssd_studio.agent.scope import WorkspaceScope
from ssd_studio.agent.terminal_input import TerminalInputs
from ssd_studio.agent.tools import (
    CAP_ARTIFACT_PROPOSE,
    CAP_ARTIFACT_READ,
    CAP_ARTIFACT_RUN,
    CAP_EXEC,
    CAP_TERMINAL_CONTROL,
    CAP_TERMINAL_READ,
    ArtifactListTool,
    ArtifactProposalInput,
    ArtifactRunInput,
    ArtifactRunTool,
    ExecCommandInput,
    ExecCommandTool,
    NoInput,
    TerminalListTool,
    TerminalOpenInput,
    TerminalOpenTool,
    TerminalReadInput,
    TerminalReadTool,
    TerminalRunInput,
    TerminalRunTool,
    TerminalSendInputInput,
    TerminalSendInputTool,
    studio_tools,
)
from ssd_studio.errors import ConflictError, InvalidRequestError, UnavailableError
from ssd_studio.models import CommandResult, ExecResult, ShellCommand
from ssd_studio.services.artifacts import ArtifactSpec

from .conftest import RecordingChannel, approval_of

DESTRUCTIVE = "nvme format /dev/nvme0n1"
# 에이전트가 여는 터미널은 셸 터미널이다(산출물 터미널이 아니다).
SHELL = {"command": None, "artifact_id": None}
APPROVAL_TOOLS = {
    "terminal_open",
    "terminal_run",
    "terminal_send_input",
    "exec_command",
    "artifact_run",
}


@pytest.fixture
def ws(world: Any) -> str:
    world.terminals.add("t1", workspace_id=world.workspace_id, title="build")
    world.terminals.add("free", "ssh:lab", workspace_id=None, title="lab shell")
    world.terminals.add("other", workspace_id="another-workspace", title="secret")
    world.terminals.add("serial", "wsl:Ubuntu", workspace_id=world.workspace_id, vm_id="vm-1")
    return world.workspace_id


def artifact(world: Any, **changes: Any) -> None:
    spec: dict[str, Any] = {"name": "fwtool", "path": "/opt/fwtool", "environment_id": "wsl:Ubuntu"}
    world.services.artifacts.create(world.project.id, ArtifactSpec(**(spec | changes)))


# --- 등록과 정책 ---


def test_registered_tools_and_capabilities(world: Any) -> None:
    tools = studio_tools(world.scope)
    assert [tool.name for tool in tools] == [
        "terminal_list",
        "terminal_read",
        "terminal_open",
        "terminal_run",
        "terminal_send_input",
        "exec_command",
        "artifact_list",
        "artifact_propose",
        "artifact_run",
    ]
    policy = policy_for(tools)
    assert policy.allowed_capabilities == {
        CAP_TERMINAL_READ,
        CAP_TERMINAL_CONTROL,
        CAP_EXEC,
        CAP_ARTIFACT_READ,
        CAP_ARTIFACT_PROPOSE,
        CAP_ARTIFACT_RUN,
    }
    assert all(policy.is_allowed(tool, STUDIO_PRINCIPAL) for tool in tools)


def test_loop_providers_also_get_workspace_file_tools(world: Any) -> None:
    openai = OpenAIProvider.model_validate(
        {"id": "o", "kind": "openai", "base_url": "http://x/v1", "model": "m", "no_api_key": True}
    )
    loop = tool_profile(openai, world.scope)
    claude = tool_profile(ClaudeProvider(id="c", kind="claude"), world.scope)
    for profile in (loop, claude):
        assert not any(tool.defer_loading for tool in profile.tools.list())
    loop_names = {tool.name for tool in loop.tools.list()}
    claude_names = {tool.name for tool in claude.tools.list()}
    assert loop_names - claude_names == {
        "fs_read",
        "fs_write",
        "fs_edit",
        "fs_list",
        "fs_glob",
        "fs_grep",
    }
    assert {FS_READ_CAPABILITY, FS_WRITE_CAPABILITY} <= loop.tool_policy.allowed_capabilities  # type: ignore[attr-defined]
    local_names = {tool.name for tool in _local_profile(world).tools.list()}
    assert loop_names <= local_names
    codex = tool_profile(CodexProvider(id="c", kind="codex"), world.scope)
    for native in (claude, codex):
        assert not any(tool.name.startswith("fs_") for tool in native.tools.list())
        assert isinstance(native.tool_policy, CapabilityToolPolicy)
        assert {FS_READ_CAPABILITY, FS_WRITE_CAPABILITY}.isdisjoint(
            native.tool_policy.allowed_capabilities
        )
    assert "web.read" not in loop.tool_policy.allowed_capabilities  # type: ignore[attr-defined]


def _local_profile(world: Any) -> WebToolProfile:
    local = LocalProvider(id="l", kind="local", config=Path("local.yaml"))
    return tool_profile(local, world.scope)


async def test_workspace_batch_edit_uses_one_studio_approval(
    world: Any, tool_ctx: ToolContext
) -> None:
    profile = _local_profile(world)
    executor = ToolExecutor(profile.tools, profile.tool_policy, RunLimits())
    target = Path(world.workspace_path) / "change.txt"
    target.write_bytes(b"one\r\ntwo\r\n")
    arguments = {
        "path": target.name,
        "edits": [
            {"old_string": "one", "new_string": "two"},
            {"old_string": "two", "new_string": "three\nfour"},
        ],
    }
    call = ToolCall(id="call", name="fs_edit", arguments=json.dumps(arguments))
    for allow in (False, True):
        channel = RecordingChannel(answer=allow)
        output = await executor.execute(call, tool_ctx, gate=ToolApprovalGate(approvals=channel))
        assert output.is_error is not allow
        [(name, details)] = channel.requests
        assert name == "fs_edit" and details["edit_count"] == 2
        assert "-one" in details["diff"] and "+four" in details["diff"]
        assert target.read_bytes() == (b"two\r\nthree\r\nfour\r\n" if allow else b"one\r\ntwo\r\n")


@pytest.mark.parametrize("bypass", [False, True])
async def test_workspace_edit_approval_and_retry(
    world: Any, tool_ctx: ToolContext, bypass: bool
) -> None:
    profile = _local_profile(world)
    executor = ToolExecutor(profile.tools, profile.tool_policy, RunLimits())
    target = Path(world.workspace_path) / "nested.py"
    original = "name = “old”\r\nif flag:\r\n    x = 1  \r\n    run(x)\t\r\n"
    target.write_bytes(original.encode())
    edits = [
        {"old_string": '"old"', "new_string": '"new"'},
        {"old_string": "    x = 1\n    run(x)", "new_string": "    x = 3\n    run(x)"},
    ]
    args = json.dumps({"path": target.name, "edits": edits})
    call = ToolCall(id="batch", name="fs_edit", arguments=args)
    channel = RecordingChannel(answer=False)
    result = await executor.execute(call, tool_ctx, gate=ToolApprovalGate(approvals=channel))
    assert result.is_error and target.read_bytes() == original.encode()
    [(_, details)] = channel.requests
    assert details["occurrences"] == 2
    first, second = details["diff"].split("[2/2]")
    assert '-“old”\n+"new"' in first
    assert "-    x = 1  \n-    run(x)\t\n+    x = 3\n+    run(x)" in second
    retry = RecordingChannel(answer=True)
    gate = ToolApprovalGate(mode="bypass" if bypass else "ask", approvals=retry)
    result = await executor.execute(call, tool_ctx, gate=gate)
    assert not result.is_error, result.content
    assert retry.requests == ([] if bypass else channel.requests)
    assert target.read_bytes() == b'name = "new"\r\nif flag:\r\n    x = 3\r\n    run(x)\r\n'


async def test_workspace_edit_miss_and_exact_retry(world: Any, tool_ctx: ToolContext) -> None:
    profile = _local_profile(world)
    executor = ToolExecutor(profile.tools, profile.tool_policy, RunLimits())
    target = Path(world.workspace_path) / "nested.py"
    original = b"feature_enabled = False\r\nif ready:\r\n    run(1)\r\n    done()\r\n"
    target.write_bytes(original)
    edits = [
        {"old_string": "feature_enabled = False", "new_string": "feature_enabled = True"},
        {"old_string": "if ready:\n\trun(1)", "new_string": "if ready:\n    run(2)"},
    ]

    async def submit(allow: bool, runner: ToolExecutor = executor) -> ToolOutput:
        call = ToolCall(
            id="batch",
            name="fs_edit",
            arguments=json.dumps({"path": target.name, "edits": edits}),
        )
        channel = RecordingChannel(answer=allow)
        result = await runner.execute(call, tool_ctx, gate=ToolApprovalGate(approvals=channel))
        [(_, details)] = channel.requests
        assert ("diff" in details) == (not result.is_error)
        assert "done()" not in json.dumps(details) and "done()" not in result.content
        return result

    denied = await submit(False)
    assert denied.is_error and "run(1)" not in denied.content
    write_only = ToolExecutor(
        profile.tools,
        CapabilityToolPolicy(allowed_capabilities=frozenset({FS_WRITE_CAPABILITY})),
        RunLimits(),
    )
    hidden = await submit(True, write_only)
    assert hidden.is_error and "edits[1]" in hidden.content and "run(1)" not in hidden.content
    failure = await submit(True)
    assert failure.is_error and "edits[1]" in failure.content
    assert "     2\tif ready:\n     3\t    run(1)" in failure.content
    assert target.read_bytes() == original
    edits[1]["old_string"] = "if ready:\n    run(1)"
    assert not (await submit(True)).is_error
    expected = original.replace(b"False", b"True").replace(b"run(1)", b"run(2)")
    assert target.read_bytes() == expected
    repeated = await submit(True)
    assert repeated.is_error and "edits[0]" in repeated.content
    assert "already" in repeated.content
    assert target.read_bytes() == expected


async def test_workspace_batch_conflict_and_retry(world: Any, tool_ctx: ToolContext) -> None:
    profile = _local_profile(world)
    executor = ToolExecutor(profile.tools, profile.tool_policy, RunLimits())
    target = Path(world.workspace_path) / "settings.ini"
    original = b"mode = debug\r\nworkers = 2\r\n"
    target.write_bytes(original)
    edits = [
        {"old_string": "workers = 2", "new_string": "workers = 4"},
        {"old_string": "mode = debug", "new_string": "# prod\nmode = release"},
    ]

    class ConcurrentChange(RecordingChannel):
        async def request(self, tool_name: str, details: str) -> bool:
            target.write_bytes(original + b"extra = on\r\n")
            return await super().request(tool_name, details)

    call = ToolCall(
        id="edit", name="fs_edit", arguments=json.dumps({"path": target.name, "edits": edits})
    )
    channel = ConcurrentChange(True)
    result = await executor.execute(call, tool_ctx, gate=ToolApprovalGate(approvals=channel))
    assert result.is_error and "Revision mismatch" in result.content
    assert target.read_bytes() == original + b"extra = on\r\n"
    retry = RecordingChannel(True)
    result = await executor.execute(call, tool_ctx, gate=ToolApprovalGate(approvals=retry))
    assert not result.is_error and len(retry.requests) == 1
    assert target.read_bytes() == b"# prod\r\nmode = release\r\nworkers = 4\r\nextra = on\r\n"


async def test_workspace_edit_binds_preview_to_original(world: Any, tool_ctx: ToolContext) -> None:
    profile = _local_profile(world)
    executor = ToolExecutor(profile.tools, profile.tool_policy, RunLimits())
    target = Path(world.workspace_path) / "flags.txt"
    original = b"a=off;b=off;c=off\r\n"
    external = original + b"more"
    target.write_bytes(original)
    args = {"path": target.name, "old_string": "b=off", "new_string": "b=on"}
    call = ToolCall(id="edit", name="fs_edit", arguments=json.dumps(args))

    class ConcurrentChange(RecordingChannel):
        async def request(self, tool_name: str, details: str) -> bool:
            assert target.read_bytes() == original
            target.write_bytes(external)
            return await super().request(tool_name, details)

    channel = ConcurrentChange(True)
    result = await executor.execute(call, tool_ctx, gate=ToolApprovalGate(approvals=channel))
    assert result.is_error and "Revision mismatch" in result.content
    assert target.read_bytes() == external
    [(_, details)] = channel.requests
    assert details["occurrences"] == 1 and "-b=off\n+b=on" in details["diff"]
    retry = RecordingChannel(answer=True)
    result = await executor.execute(call, tool_ctx, gate=ToolApprovalGate(approvals=retry))
    [(name, _)] = retry.requests
    assert name == "fs_edit"
    assert not result.is_error and target.read_bytes() == external.replace(b"b=off", b"b=on")


def test_parallel_delegation_accepts_only_bounded_current_workspace_tasks() -> None:
    tasks = [str(i) for i in range(8)]
    assert ParallelTasks.model_validate({"tasks": tasks}).tasks == tasks
    for args in (
        {"tasks": ["one"]},
        {"tasks": ["one", "  "]},
        {"tasks": [*tasks, "extra"]},
        {"tasks": tasks, "target": "another-model"},
        {"tasks": tasks, "workspace": "other"},
    ):
        with pytest.raises(ValidationError):
            ParallelTasks.model_validate(args)


def test_local_team_steps_reject_custom_roles_and_target_overrides() -> None:
    step = {"agent": "scout", "task": "Inspect callers"}
    for invalid in ({"agent": "worker"}, {"target": "remote"}, {"workspace": ".."}, {"task": " "}):
        for schema, key in ((ParallelTasks, "tasks"), (ChainTasks, "chain")):
            with pytest.raises(ValidationError):
                schema.model_validate({key: [step, {**step, **invalid}]})


async def test_parallel_delegation_blocks_target_groups_and_duplicate_work(
    world: Any, tool_ctx: ToolContext
) -> None:
    config = LocalProvider(id="l", kind="local", config=Path("model.yaml"))
    profile = tool_profile(config, world.scope, codex_delegation_available=True)
    tool = next(t for t in profile.tools.list() if t.name == "delegate_parallel")
    delegate = AsyncMock()
    ctx = tool_ctx.model_copy(
        update={"delegate": delegate, "run_client_context": {"agent_team": True}}
    )
    with pytest.raises(ToolError, match="distinct"):
        await tool.run(tool.input_model(tasks=["task", " task "]), ctx)
    group = ctx.model_copy(update={"run_client_context": {"target_group": {}}})
    with pytest.raises(ToolError, match="unavailable"):
        await tool.run(tool.input_model(tasks=["task", "second"]), group)
    chain = next(t for t in profile.tools.list() if t.name == "delegate_chain")
    assert chain.is_read_only and tool.is_read_only
    steps = [
        {"agent": "scout", "task": "Find tests"},
        {"agent": "planner", "task": "Plan {previous}"},
    ]
    for flag in (None, False, "true", 1):
        ordinary = ctx.model_copy(update={"run_client_context": {"agent_team": flag}})
        with pytest.raises(ToolError, match="unavailable"):
            await tool.run(tool.input_model(tasks=steps), ordinary)
        with pytest.raises(ToolError, match="unavailable"):
            await chain.run(chain.input_model(chain=steps), ordinary)
    with pytest.raises(ToolError, match="unavailable"):
        await chain.run(chain.input_model(chain=steps), group)
    delegate.assert_not_awaited()


def test_codex_gets_studio_tools_and_distinct_delegation_profiles(world: Any) -> None:
    openai = OpenAIProvider.model_validate(
        {"id": "o", "kind": "openai", "base_url": "http://x/v1", "model": "m", "no_api_key": True}
    )
    local = parse_local_llm_config(
        "default_model: m\nproviders:\n  lab:\n    base_url: http://x/v1\n    models: [{id: m}]\n"
    )
    loop = tool_profile(openai, world.scope)
    codex = tool_profile(
        CodexProvider(id="c", kind="codex"),
        world.scope,
        local_targets={"lab": ("Lab", local)},
        codex_delegation_available=True,
    )
    assert {tool.name for tool in codex.tools.list()} == (
        {tool.name for tool in studio_tools(world.scope)} | {"delegate_task"}
    )
    assert not any(tool.defer_loading for tool in codex.tools.list())
    assert [type(provider) for provider in codex.context_providers] == [StudioContextProvider]
    assert codex.delegated_local_configs == {"lab": local}
    assert codex.delegated is not None and codex.delegated_codex is not None
    assert codex.codex_max_native_calls == "unlimited"
    assert codex.delegated_codex.codex_max_native_calls == "unlimited"
    assert codex.delegated_codex.codex_read_only_shell
    assert loop.codex_max_native_calls is None
    file_tools = {"fs_read", "fs_list", "fs_glob", "fs_grep"}
    assert codex.codex_unlimited_tools == {tool.name for tool in codex.tools.list()}
    assert not codex.delegated_codex.codex_unlimited_tools
    assert not loop.codex_unlimited_tools and not codex.delegated.codex_unlimited_tools
    assert {tool.name for tool in codex.delegated.tools.list()} == file_tools | {"qa_run_fixture"}
    assert not codex.delegated_codex.tools.list()


def test_only_read_tools_run_without_approval(world: Any, ws: str, tool_ctx: ToolContext) -> None:
    artifact(world)
    samples: dict[str, Any] = {
        "terminal_list": NoInput(),
        "terminal_read": TerminalReadInput(terminal_id="t1"),
        "terminal_open": TerminalOpenInput(environment_id="powershell"),
        "terminal_run": TerminalRunInput(terminal_id="t1", command="dir"),
        "terminal_send_input": TerminalSendInputInput(terminal_id="t1", text="y"),
        "exec_command": ExecCommandInput(environment_id="powershell", command="dir"),
        "artifact_list": NoInput(),
        "artifact_propose": ArtifactProposalInput(
            name="fwtool", path="fwtool.exe", environment_id="powershell"
        ),
        "artifact_run": ArtifactRunInput(name="fwtool"),
    }
    asking = {
        tool.name
        for tool in studio_tools(world.scope)
        if tool.approval(samples[tool.name], tool_ctx) is not None
    }
    assert asking == APPROVAL_TOOLS


def test_descriptions_carry_the_required_guidance(world: Any) -> None:
    described = {tool.name: tool.description for tool in studio_tools(world.scope)}
    assert "Never type passwords" in described["terminal_send_input"]
    assert "key authentication" in described["exec_command"]
    assert "shared login" in described["exec_command"]
    for tool in studio_tools(world.scope):
        assert tool.description.isascii()
        for prop in tool.spec().input_schema.get("properties", {}).values():
            assert prop.get("description"), tool.name


# --- terminal_list / terminal_read ---


async def test_terminal_list_shows_only_reachable_terminals(
    world: Any, ws: str, tool_ctx: ToolContext
) -> None:
    text = await TerminalListTool(world.scope).run(NoInput(), tool_ctx)
    assert text.splitlines() == [
        "Terminals of this workspace (2):",
        '- id=t1 | "build" | PowerShell [local] | running | controller=none',
        '- id=free | "lab shell" | lab1 [remote: root@10.0.0.5] | running | controller=none'
        " | environment_id=ssh:lab | SSH separate logins | last disk inventory: not checked"
        " | last VM status check: not checked",
    ]
    assert "secret" not in text


async def test_terminal_read_returns_recent_output(
    world: Any, ws: str, tool_ctx: ToolContext
) -> None:
    world.terminals.output["t1"] = "PS> make\nok\n"
    text = await TerminalReadTool(world.scope).run(TerminalReadInput(terminal_id="t1"), tool_ctx)
    assert text.splitlines() == [
        'Target: terminal "build" [id t1] — PowerShell [local] (running)',
        "Last 200 lines of output:",
        "PS> make",
        "ok",
    ]


@pytest.mark.parametrize("terminal_id", ["other", "missing", "serial"])
async def test_unshared_terminals_do_not_exist_for_the_tools(
    world: Any, ws: str, tool_ctx: ToolContext, terminal_id: str
) -> None:
    scope = world.scope
    calls: list[tuple[Tool[Any], Any]] = [
        (TerminalReadTool(scope), TerminalReadInput(terminal_id=terminal_id)),
        (TerminalRunTool(scope), TerminalRunInput(terminal_id=terminal_id, command="dir")),
        (TerminalSendInputTool(scope), TerminalSendInputInput(terminal_id=terminal_id, text="y")),
    ]
    for tool, args in calls:
        with pytest.raises(ToolError, match="was not found in this workspace"):
            await tool.run(args, tool_ctx)
    assert world.terminals.commands == [] and world.terminals.inputs == []


# --- terminal_open ---


async def test_terminal_open_starts_in_the_workspace(
    world: Any, ws: str, tool_ctx: ToolContext
) -> None:
    tool = TerminalOpenTool(world.scope)
    args = TerminalOpenInput(environment_id="wsl:Ubuntu", title="fw build")
    request = approval_of(tool, args, tool_ctx)
    assert request.force is False
    assert request.details == {
        "작업": "터미널 열기",
        "대상": "Ubuntu (WSL) · WSL",
        "작업 디렉터리": world.workspace_path,
        "제목": "fw build",
    }
    text = await tool.run(args, tool_ctx)
    assert world.terminals.created == [
        {"environment_id": "wsl:Ubuntu", "cwd": world.workspace_path, "title": "fw build", **SHELL}
    ]
    created = world.terminals.get("new1")
    assert created.workspace_id == ws
    assert text == (
        'Opened terminal. Target: terminal "fw build" [id new1] — Ubuntu (WSL) [wsl], '
        f"started in {world.workspace_path}"
    )


async def test_terminal_open_over_ssh_uses_the_remote_login_directory(
    world: Any, tool_ctx: ToolContext
) -> None:
    tool = TerminalOpenTool(world.scope)
    args = TerminalOpenInput(environment_id="ssh:lab")
    details = approval_of(tool, args, tool_ctx).details
    assert details["대상"] == "lab1 · 원격(SSH) — root@10.0.0.5"
    assert details["작업 디렉터리"] == "(환경 기본 위치)"
    text = await tool.run(args, tool_ctx)
    assert world.terminals.created[0]["cwd"] is None
    assert "password" in text and "lab1 [remote: root@10.0.0.5]" in text


async def test_terminal_open_reports_unknown_environment(world: Any, tool_ctx: ToolContext) -> None:
    tool = TerminalOpenTool(world.scope)
    args = TerminalOpenInput(environment_id="qemu:vm1")
    assert approval_of(tool, args, tool_ctx).details["대상"] == "확인할 수 없는 실행 환경: qemu:vm1"
    with pytest.raises(ToolError, match="qemu:vm1"):
        await tool.run(args, tool_ctx)


# --- terminal_run ---


async def test_terminal_run_returns_output_and_exit_code(
    world: Any, ws: str, tool_ctx: ToolContext
) -> None:
    world.terminals.on_run = lambda *_: CommandResult(output="building\nFAILED\n", exit_code=2)
    tool = TerminalRunTool(world.scope)
    args = TerminalRunInput(terminal_id="t1", command="make all", timeout_seconds=30)

    request = approval_of(tool, args, tool_ctx)
    assert request.force is False
    assert request.details == {
        "작업": "터미널에서 명령 실행",
        "대상": "PowerShell · 로컬 PC",
        "터미널": "build (t1)",
        "명령": "make all",
    }

    text = await tool.run(args, tool_ctx)
    assert world.terminals.commands == [("t1", "make all", 30.0)]
    assert text.splitlines() == [
        'Target: terminal "build" [id t1] — PowerShell [local]',
        "Exit code: 2",
        "Output:",
        "building",
        "FAILED",
    ]


@pytest.mark.parametrize(("requested", "expected"), [(None, 900.0), (3600, 3600.0)])
async def test_terminal_run_waits_for_wsl_builds(
    world: Any, tool_ctx: ToolContext, requested: int | None, expected: float
) -> None:
    world.terminals.add("wsl-shell", "wsl:Ubuntu", workspace_id=world.workspace_id)
    world.terminals.on_run = lambda *_: CommandResult(output="", exit_code=None, timed_out=True)
    args = TerminalRunInput(terminal_id="wsl-shell", command="make all", timeout_seconds=requested)

    text = await TerminalRunTool(world.scope).run(args, tool_ctx)

    assert world.terminals.commands == [("wsl-shell", "make all", expected)]
    assert f"Timed out after {expected:g}s" in text
    assert "is still running" in text


@pytest.mark.parametrize(
    ("result", "expected"),
    [
        (
            CommandResult(output="half", exit_code=None, timed_out=True),
            "Timed out after 120s: the command was not stopped and is still running. Until it "
            "finishes, terminal_run on this terminal is refused (terminal_busy). Do not run the "
            "command again: check its progress with terminal_read. terminal_send_input still works",
        ),
        (
            CommandResult(output="half", exit_code=None, interrupted=True),
            "Interrupted: the user took control of this terminal",
        ),
        (CommandResult(output="", exit_code=None), "Exit code: unknown"),
        (CommandResult(output="x", exit_code=0, truncated=True), "Output truncated"),
    ],
)
async def test_terminal_run_states_how_the_command_ended(
    world: Any, ws: str, tool_ctx: ToolContext, result: CommandResult, expected: str
) -> None:
    world.terminals.on_run = lambda *_: result
    text = await TerminalRunTool(world.scope).run(
        TerminalRunInput(terminal_id="t1", command="sleep 999"), tool_ctx
    )
    assert expected in text
    assert text.startswith('Target: terminal "build" [id t1] — PowerShell [local]')


async def test_long_output_keeps_its_end(world: Any, ws: str, tool_ctx: ToolContext) -> None:
    world.terminals.on_run = lambda *_: CommandResult(
        output="start\n" + "x" * 40_000 + "\nlast line", exit_code=0
    )
    text = await TerminalRunTool(world.scope).run(
        TerminalRunInput(terminal_id="t1", command="big"), tool_ctx
    )
    assert len(text) < RunLimits().max_tool_result_chars
    assert "start" in text and text.endswith("last line")
    assert "characters omitted" in text and "Output truncated" in text


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        ("user_typing", "The user is typing in this terminal, so nothing was sent. Do not retry"),
        (
            "terminal_busy",
            "nothing was sent. Do not re-run the command: check its progress with terminal_read "
            "and call terminal_run again only after it has finished. terminal_send_input still",
        ),
        ("agent_in_control", "under agent control"),
        (
            "user_takeover",
            "The user took control of this terminal, so nothing was typed. Do not retry on your "
            "own: tell the user",
        ),
        ("terminal_exited", "has exited. Open a new one with terminal_open"),
    ],
)
async def test_terminal_conflicts_become_actionable_messages(
    world: Any, ws: str, tool_ctx: ToolContext, code: str, expected: str
) -> None:
    world.terminals.error = ConflictError("서비스 메시지", code=code)
    calls: list[tuple[Tool[Any], Any]] = [
        (TerminalRunTool(world.scope), TerminalRunInput(terminal_id="t1", command="dir")),
        (TerminalSendInputTool(world.scope), TerminalSendInputInput(terminal_id="t1", text="y")),
    ]
    for tool, args in calls:
        with pytest.raises(ToolError) as raised:
            await tool.run(args, tool_ctx)
        assert expected in str(raised.value) and "서비스 메시지" in str(raised.value)


async def test_other_service_errors_pass_their_message_through(
    world: Any, ws: str, tool_ctx: ToolContext
) -> None:
    world.terminals.error = InvalidRequestError("cmd 환경은 여러 줄 명령을 지원하지 않는다.")
    with pytest.raises(ToolError, match="여러 줄 명령"):
        await TerminalRunTool(world.scope).run(
            TerminalRunInput(terminal_id="t1", command="a\nb"), tool_ctx
        )


# --- 파괴적 명령 ---


def test_device_commands_keep_warning_without_forcing_approval(
    world: Any, ws: str, tool_ctx: ToolContext
) -> None:
    artifact(world, name="nvme-cli", path="nvme", args=["format"])
    requests = {
        "terminal_run": approval_of(
            TerminalRunTool(world.scope),
            TerminalRunInput(terminal_id="free", command=f"sudo {DESTRUCTIVE}"),
            tool_ctx,
        ),
        "terminal_send_input": approval_of(
            TerminalSendInputTool(world.scope),
            TerminalSendInputInput(terminal_id="free", text=DESTRUCTIVE),
            tool_ctx,
        ),
        "exec_command": approval_of(
            ExecCommandTool(world.scope),
            ExecCommandInput(environment_id="ssh:lab", command=DESTRUCTIVE),
            tool_ctx,
        ),
        "artifact_run": approval_of(
            ArtifactRunTool(world.scope),
            ArtifactRunInput(name="nvme-cli", args=["/dev/nvme0n1"]),
            tool_ctx,
        ),
    }
    for name, request in requests.items():
        assert request.force is False, name
        assert "경고" in request.details, name
        assert request.details["사유"] == [
            "nvme format: 미디어 포맷(데이터 삭제) (대상: /dev/nvme0n1)"
        ], name
    assert requests["terminal_run"].details["대상"] == "lab1 · 원격(SSH) — root@10.0.0.5"
    assert requests["artifact_run"].details["명령"] == "nvme format /dev/nvme0n1"


def test_shell_specific_patterns_use_the_target_shell(
    world: Any, ws: str, tool_ctx: ToolContext
) -> None:
    command = "Clear-Disk -Number 1 -RemoveData"
    request = approval_of(
        ExecCommandTool(world.scope),
        ExecCommandInput(environment_id="powershell", command=command),
        tool_ctx,
    )
    assert request.force is False and "disk:1" in str(request.details["사유"])


def test_classifier_failure_retains_warning(
    world: Any,
    ws: str,
    tool_ctx: ToolContext,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    # 분류기 예외가 Tool 승인 확인 실패로 번지면 그 명령은 영구히 실행할 수 없다. 사용자가 정한다.
    # 일반 승인에 판정 불가 사유를 남긴다.
    def broken(command: str, shell_family: str, /) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr(command_policy_module, "classify_command", broken)
    requests = [
        approval_of(
            TerminalRunTool(world.scope), TerminalRunInput(terminal_id="t1", command="ls"), tool_ctx
        ),
        approval_of(
            TerminalSendInputTool(world.scope),
            TerminalSendInputInput(terminal_id="missing", text="y"),
            tool_ctx,
        ),
        approval_of(
            ExecCommandTool(world.scope),
            ExecCommandInput(environment_id="ssh:lab", command="ls"),
            tool_ctx,
        ),
    ]
    for request in requests:
        assert request.force is False
        assert request.details["사유"] == ["명령을 분류하지 못했다(분류기 오류: RuntimeError)"]
        assert request.details["경고"] == (
            "이 명령이 저장 장치에 쓰는지 확인할 수 없습니다. 쓰기 대상을 확인하세요."
        )
    assert "RuntimeError" in caplog.text
    assert "boom" not in caplog.text


def test_unavailable_targets_do_not_leak_terminal_details(
    world: Any, ws: str, tool_ctx: ToolContext
) -> None:
    # 다른 Workspace의 터미널은 확인할 수 없는 대상과 같다. 제목 같은 정보도 새지 않는다.
    request = approval_of(
        TerminalRunTool(world.scope), TerminalRunInput(terminal_id="other", command="dir"), tool_ctx
    )
    assert request.force is False
    assert request.details["터미널"] == "확인할 수 없는 터미널: other"
    assert "secret" not in json.dumps(request.details, ensure_ascii=False)

    unknown: list[tuple[Tool[Any], Any]] = [
        (
            TerminalRunTool(world.scope),
            TerminalRunInput(terminal_id="missing", command=DESTRUCTIVE),
        ),
        (
            ExecCommandTool(world.scope),
            ExecCommandInput(environment_id="ssh:gone", command=DESTRUCTIVE),
        ),
        (ArtifactRunTool(world.scope), ArtifactRunInput(name="nvme", args=["format", "/dev/sda"])),
    ]
    for tool, args in unknown:
        request = approval_of(tool, args, tool_ctx)
        assert request is not None and request.force is False, tool.name


async def execute(
    world: Any, name: str, arguments: dict[str, Any], channel: RecordingChannel, mode: Any
) -> Any:
    tools = studio_tools(world.scope)
    executor = ToolExecutor(ToolRegistry(tools), policy_for(tools), RunLimits())
    ctx = ToolContext(run_id="r", session_id="s", call_id="c", principal=STUDIO_PRINCIPAL)
    call = ToolCall(id="c", name=name, arguments=json.dumps(arguments))
    return await executor.execute(call, ctx, gate=ToolApprovalGate(approvals=channel, mode=mode))


async def test_exec_stdin_file_is_part_of_approval(world: Any, tool_ctx: ToolContext) -> None:
    args = {"stdin_file": "out/app", "command": "cat > app", "environment_id": "ssh:lab"}
    channel = RecordingChannel(answer=False)
    denied = await execute(world, "exec_command", args, channel, "ask")
    assert denied.is_error and "did not approve" in denied.content
    assert channel.requests[0][1]["표준 입력 (Workspace 파일)"] == "out/app"
    tool = ExecCommandTool(world.scope)
    approved = ExecCommandInput.model_validate(args)
    assert tool.approval(approved, tool_ctx)
    with pytest.raises(ToolError, match="changed after"):
        await tool.run(approved.model_copy(update={"stdin_file": "other"}), tool_ctx)
    with pytest.raises(ToolError, match="changed after"):
        await tool.run(approved, tool_ctx)
    assert not world.exec.calls
    result = await execute(world, "exec_command", args, channel, "bypass")
    assert not result.is_error
    assert world.exec.calls[0]["stdin_file"] == (world.scope.workspace_path, "out/app")


async def test_bypass_with_allowlist_asks_for_unlisted_devices(world: Any, ws: str) -> None:
    world.terminals.set_test_devices("t1", [])
    channel = RecordingChannel(answer=False)
    normal = await execute(
        world, "terminal_run", {"terminal_id": "t1", "command": "nvme list"}, channel, "bypass"
    )
    assert not normal.is_error and channel.requests == []
    assert world.terminals.commands == [("t1", "nvme list", 120.0)]

    denied = await execute(
        world, "terminal_run", {"terminal_id": "t1", "command": DESTRUCTIVE}, channel, "bypass"
    )
    assert denied.is_error and "was not executed" in denied.content
    ((tool_name, details),) = channel.requests
    assert tool_name == "terminal_run" and details["명령"] == DESTRUCTIVE and details["사유"]
    assert len(world.terminals.commands) == 1

    channel.answer = True
    allowed = await execute(
        world,
        "exec_command",
        {"environment_id": "wsl:Ubuntu", "command": DESTRUCTIVE},
        channel,
        "bypass",
    )
    assert not allowed.is_error and world.exec.calls[0]["command"] == DESTRUCTIVE


async def test_ask_mode_asks_for_every_command_and_never_for_reads(world: Any, ws: str) -> None:
    channel = RecordingChannel(answer=True)
    await execute(world, "terminal_list", {}, channel, "ask")
    await execute(world, "terminal_read", {"terminal_id": "t1"}, channel, "ask")
    await execute(world, "artifact_list", {}, channel, "ask")
    assert channel.requests == []
    await execute(world, "terminal_run", {"terminal_id": "t1", "command": "dir"}, channel, "ask")
    assert [name for name, _ in channel.requests] == ["terminal_run"]


async def test_runs_that_cannot_ask_do_not_execute(world: Any, ws: str) -> None:
    tools = studio_tools(world.scope)
    executor = ToolExecutor(ToolRegistry(tools), policy_for(tools), RunLimits())
    ctx = ToolContext(run_id="r", session_id="s", call_id="c", principal=STUDIO_PRINCIPAL)
    call = ToolCall(id="c", name="terminal_run", arguments='{"terminal_id":"t1","command":"dir"}')
    output = await executor.execute(call, ctx)
    assert output.is_error and world.terminals.commands == []


# --- terminal_send_input ---


async def test_send_input_types_text_and_returns_the_screen(
    world: Any, ws: str, tool_ctx: ToolContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tools_module, "_INPUT_ECHO_DELAY", 0)
    world.terminals.output["t1"] = "Proceed? [y/N] y\ndone\n"
    tool = TerminalSendInputTool(world.scope)
    args = TerminalSendInputInput(terminal_id="t1", text="y")
    assert approval_of(tool, args, tool_ctx).details == {
        "작업": "터미널에 입력 전송",
        "대상": "PowerShell · 로컬 PC",
        "터미널": "build (t1)",
        "입력": "y<Enter>",
    }
    text = await tool.run(args, tool_ctx)
    assert world.terminals.inputs == [("t1", "y\r")]
    assert "Sent 1 characters and Enter" in text and text.endswith("Proceed? [y/N] y\ndone")


async def test_send_input_shows_control_characters_in_the_approval(
    world: Any, ws: str, tool_ctx: ToolContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tools_module, "_INPUT_ECHO_DELAY", 0)
    tool = TerminalSendInputTool(world.scope)
    args = TerminalSendInputInput(terminal_id="t1", text="\x03", press_enter=False)
    assert approval_of(tool, args, tool_ctx).details["입력"] == "<Ctrl-C>"
    await tool.run(args, tool_ctx)
    assert world.terminals.inputs == [("t1", "\x03")]
    await tool.run(TerminalSendInputInput(terminal_id="t1"), tool_ctx)
    assert world.terminals.inputs[-1] == ("t1", "\r")
    with pytest.raises(ValidationError):
        TerminalSendInputInput(terminal_id="t1", text="", press_enter=False)


# --- exec_command ---


async def test_exec_command_separates_stdout_and_stderr(world: Any, tool_ctx: ToolContext) -> None:
    world.exec.result = ExecResult(exit_code=3, stdout="a\n", stderr="warn\n", duration_ms=40)
    tool = ExecCommandTool(world.scope)
    args = ExecCommandInput(environment_id="wsl:Ubuntu", command="make", timeout_seconds=60)
    assert approval_of(tool, args, tool_ctx).details == {
        "작업": "명령 실행(비대화형)",
        "대상": "Ubuntu (WSL) · WSL",
        "작업 디렉터리": world.workspace_path,
        "명령": "make",
    }
    text = await tool.run(args, tool_ctx)
    assert world.exec.calls == [
        {
            "environment_id": "wsl:Ubuntu",
            "command": "make",
            "cwd": world.workspace_path,
            "timeout": 60.0,
        }
    ]
    assert text.splitlines() == [
        f"Target: Ubuntu (WSL) [wsl], cwd={world.workspace_path}",
        "Exit code: 3 (40 ms)",
        "stdout:",
        "a",
        "stderr:",
        "warn",
    ]


async def test_exec_command_over_ssh_does_not_use_the_local_workspace_path(
    world: Any, tool_ctx: ToolContext
) -> None:
    world.exec.result = ExecResult(
        exit_code=None, stdout="", stderr="", duration_ms=5000, timed_out=True, truncated=True
    )
    tool = ExecCommandTool(world.scope)
    text = await tool.run(ExecCommandInput(environment_id="ssh:lab", command="uptime"), tool_ctx)
    assert world.exec.calls[0]["cwd"] is None
    assert text.splitlines() == [
        "Target: lab1 [remote: root@10.0.0.5], cwd=(login directory)",
        "Timed out after 120s; no exit code. The SSH channel or client was closed, but the command "
        "may still be running on the remote host. Check from a shared terminal logged in to that "
        "host (for example with ps) before running it again.",
        "Output truncated.",
        "stdout:",
        "(empty)",
        "stderr:",
        "(empty)",
    ]
    await tool.run(
        ExecCommandInput(environment_id="ssh:lab", command="ls", cwd="/var/log"), tool_ctx
    )
    assert world.exec.calls[1]["cwd"] == "/var/log"


@pytest.mark.parametrize(
    ("environment_id", "expected"),
    [
        ("powershell", "The process and its children on this PC were killed."),
        ("wsl:Ubuntu", "whether the command inside the WSL distribution also stopped is not known"),
        ("ssh:lab", "the command may still be running on the remote host"),
    ],
)
async def test_exec_timeout_says_only_what_is_known_for_the_target(
    world: Any, tool_ctx: ToolContext, environment_id: str, expected: str
) -> None:
    world.exec.result = ExecResult(
        exit_code=None, stdout="", stderr="", duration_ms=1000, timed_out=True
    )
    text = await ExecCommandTool(world.scope).run(
        ExecCommandInput(environment_id=environment_id, command="sleep 999", timeout_seconds=1),
        tool_ctx,
    )
    assert "Timed out after 1s; no exit code." in text and expected in text
    assert ("killed" in text) == (environment_id != "ssh:lab")


async def test_exec_command_reports_service_errors(world: Any, tool_ctx: ToolContext) -> None:
    tool = ExecCommandTool(world.scope)
    with pytest.raises(ToolError, match="ssh:gone"):
        await tool.run(ExecCommandInput(environment_id="ssh:gone", command="ls"), tool_ctx)

    async def unavailable(*args: Any, **kwargs: Any) -> ExecResult:
        raise UnavailableError("ssh 클라이언트를 찾을 수 없다.")

    world.exec.run = unavailable
    with pytest.raises(ToolError, match="ssh 클라이언트"):
        await tool.run(ExecCommandInput(environment_id="ssh:lab", command="ls"), tool_ctx)


async def test_exec_command_defaults_to_longer_wsl_wait(world: Any, tool_ctx: ToolContext) -> None:
    args = ExecCommandInput(environment_id="wsl:Ubuntu", command="make all")

    await ExecCommandTool(world.scope).run(args, tool_ctx)

    assert world.exec.calls[0]["timeout"] == 900.0


def test_timeouts_are_bounded_and_covered_by_the_tool_timeout() -> None:
    with pytest.raises(ValidationError):
        TerminalRunInput(terminal_id="t", command="x", timeout_seconds=3601)
    with pytest.raises(ValidationError):
        ExecCommandInput(environment_id="e", command="x", timeout_seconds=0)
    for tool_class in (TerminalRunTool, ExecCommandTool, ArtifactRunTool):
        assert tool_class.timeout is not None and tool_class.timeout > 3600


# --- 산출물 ---


async def test_artifact_list_describes_registered_artifacts(
    world: Any, tool_ctx: ToolContext
) -> None:
    tool = ArtifactListTool(world.scope)
    assert await tool.run(NoInput(), tool_ctx) == "No artifacts are registered for this project."
    artifact(world, args=["--json"], description="펌웨어 도구")
    text = await tool.run(NoInput(), tool_ctx)
    assert text.splitlines() == [
        "Artifacts of this project (1):",
        '- name="fwtool" | environment=wsl:Ubuntu (Ubuntu (WSL) [wsl]) | path=/opt/fwtool '
        "| default args=--json | 펌웨어 도구",
    ]


async def test_artifact_run_capture_uses_the_service_command_line(
    world: Any, tool_ctx: ToolContext
) -> None:
    artifact(world, args=["--json"])
    tool = ArtifactRunTool(world.scope)
    args = ArtifactRunInput(name="fwtool", args=["id ctrl", "/dev/nvme0"])
    command = "/opt/fwtool --json 'id ctrl' /dev/nvme0"
    request = approval_of(tool, args, tool_ctx)
    # 규칙이 없는 도구의 장치 경로도 일반 승인에는 표시한다.
    assert request.force is False
    assert request.details == {
        "작업": "산출물 실행",
        "산출물": "fwtool",
        "대상": "Ubuntu (WSL) · WSL",
        "방식": "출력 캡처(터미널에 표시하지 않음)",
        "작업 디렉터리": world.workspace_path,
        "명령": command,
        "경고": "저장 장치의 데이터를 지우거나 바꿀 수 있습니다. 대상 장치를 확인하세요.",
        "사유": ["fwtool: 장치 경로를 인수로 받는 실행(내부는 분석하지 않음) (대상: /dev/nvme0)"],
    }
    text = await tool.run(args, tool_ctx)
    assert world.exec.calls == [
        {
            "environment_id": "wsl:Ubuntu",
            "command": command,
            "cwd": world.workspace_path,
            "timeout": 900.0,
        }
    ]
    assert text.splitlines()[:3] == [
        f"Command: {command}",
        f"Target: Ubuntu (WSL) [wsl], cwd={world.workspace_path}",
        "Exit code: 0 (12 ms)",
    ]


async def test_artifact_run_in_a_shared_terminal(
    world: Any, ws: str, tool_ctx: ToolContext
) -> None:
    artifact(world, environment_id="powershell", path="C:\\tools\\fw tool.exe")
    tool = ArtifactRunTool(world.scope)
    args = ArtifactRunInput(name="fwtool", mode="terminal", terminal_id="t1")
    command = "& 'C:\\tools\\fw tool.exe'"
    details = approval_of(tool, args, tool_ctx).details
    assert details["방식"] == "공유 터미널" and details["터미널"] == "build (t1)"
    assert details["명령"] == command
    text = await tool.run(args, tool_ctx)
    assert world.terminals.commands == [("t1", command, 120.0)]
    assert text.splitlines()[:3] == [
        f"Command: {command}",
        'Target: terminal "build" [id t1] — PowerShell [local]',
        "Exit code: 0",
    ]


async def test_artifact_run_opens_a_terminal_in_this_workspace_when_none_is_given(
    world: Any, ws: str, tool_ctx: ToolContext
) -> None:
    artifact(world)
    tool = ArtifactRunTool(world.scope)
    args = ArtifactRunInput(name="fwtool", mode="terminal")
    assert approval_of(tool, args, tool_ctx).details["방식"] == "새 공유 터미널"
    await tool.run(args, tool_ctx)
    assert world.terminals.created == [
        {"environment_id": "wsl:Ubuntu", "cwd": world.workspace_path, "title": "fwtool", **SHELL}
    ]
    assert world.terminals.get("new1").workspace_id == ws
    assert world.terminals.commands == [("new1", "/opt/fwtool", 900.0)]


async def test_artifact_run_uses_the_build_of_the_tools_own_workspace(
    world: Any, tool_ctx: ToolContext
) -> None:
    # 프로젝트 루트가 아닌 Workspace(git worktree)에 묶인 Tool.
    worktree = Path(world.workspace_path).parent / "proj-worktrees" / "feature"
    scope = WorkspaceScope(
        world.services, world.project.id, "worktree-id", str(worktree), TerminalInputs()
    )
    artifact(world, name="local-build", environment_id="powershell", path="build/fwtool.exe")
    artifact(world, name="wsl-build", path="./build/fwtool")
    artifact(world, name="on-path", path="nvme")
    tool = ArtifactRunTool(scope)

    local = ArtifactRunInput(name="local-build", mode="terminal")
    local_command = approval_of(tool, local, tool_ctx).details["명령"]
    assert str(worktree / "build" / "fwtool.exe") in str(local_command)
    assert approval_of(tool, local, tool_ctx).details["작업 디렉터리"] == str(worktree)
    await tool.run(local, tool_ctx)
    # 승인 내용에 보인 줄 그대로, 이 Workspace의 새 터미널에서 실행한다.
    assert world.terminals.created == [
        {"environment_id": "powershell", "cwd": str(worktree), "title": "local-build", **SHELL}
    ]
    assert world.terminals.get("new1").workspace_id == "worktree-id"
    assert world.terminals.commands == [("new1", local_command, 120.0)]

    wsl = ArtifactRunInput(name="wsl-build", args=["--version"])
    wsl_command = approval_of(tool, wsl, tool_ctx).details["명령"]
    root_command = approval_of(ArtifactRunTool(world.scope), wsl, tool_ctx).details["명령"]
    assert "/proj-worktrees/feature/build/fwtool --version" in str(wsl_command)
    assert wsl_command != root_command and "/proj/build/fwtool" in str(root_command)
    await tool.run(wsl, tool_ctx)
    assert world.exec.calls == [
        {
            "environment_id": "wsl:Ubuntu",
            "command": wsl_command,
            "cwd": str(worktree),
            "timeout": 900.0,
        }
    ]

    # PATH에서 찾는 이름은 Workspace와 무관하다.
    assert approval_of(tool, ArtifactRunInput(name="on-path"), tool_ctx).details["명령"] == "nvme"


async def test_artifact_run_rejects_unusable_terminals(
    world: Any, ws: str, tool_ctx: ToolContext
) -> None:
    artifact(world)
    artifact(world, name="remote-tool", environment_id="ssh:lab")
    tool = ArtifactRunTool(world.scope)
    with pytest.raises(ToolError, match="belongs to environment 'wsl:Ubuntu'"):
        await tool.run(ArtifactRunInput(name="fwtool", mode="terminal", terminal_id="t1"), tool_ctx)
    for terminal_id in ("other", "serial"):
        with pytest.raises(ToolError, match="was not found in this workspace"):
            await tool.run(
                ArtifactRunInput(name="fwtool", mode="terminal", terminal_id=terminal_id), tool_ctx
            )
    with pytest.raises(ToolError, match="already logged in"):
        await tool.run(ArtifactRunInput(name="remote-tool", mode="terminal"), tool_ctx)
    assert world.terminals.commands == [] and world.terminals.created == []
    # 로그인된 SSH 터미널을 지정하면 실행한다.
    await tool.run(
        ArtifactRunInput(name="remote-tool", mode="terminal", terminal_id="free"), tool_ctx
    )
    assert world.terminals.commands == [("free", "/opt/fwtool", 120.0)]


async def test_artifact_run_resolves_names_and_ids(world: Any, tool_ctx: ToolContext) -> None:
    artifact(world)
    artifact(world)
    tool = ArtifactRunTool(world.scope)
    with pytest.raises(ToolError, match="No artifact named 'nope'"):
        await tool.run(ArtifactRunInput(name="nope"), tool_ctx)
    with pytest.raises(ToolError, match="Several artifacts are named 'fwtool'"):
        await tool.run(ArtifactRunInput(name="fwtool"), tool_ctx)
    first = world.services.artifacts.list(world.project.id)[0]
    await tool.run(ArtifactRunInput(name=first.id), tool_ctx)
    assert len(world.exec.calls) == 1


async def test_artifact_run_rejects_arguments_the_shell_cannot_carry(
    world: Any, tool_ctx: ToolContext
) -> None:
    artifact(world)
    tool = ArtifactRunTool(world.scope)
    args = ArtifactRunInput(name="fwtool", args=["a\nnvme format /dev/nvme0n1"])
    request = approval_of(tool, args, tool_ctx)
    # 명령을 만들 수 없어도 승인을 건너뛰지 않고, 알 수 있는 내용으로 보수적으로 분류한다.
    assert "명령을 만들 수 없음" in str(request.details["확인"]) and request.force is False
    with pytest.raises(ToolError, match="제어 문자"):
        await tool.run(args, tool_ctx)
    assert world.exec.calls == []


# --- 산출물 터미널과 command 산출물 (docs 9) ---


def command_artifact(world: Any, command: str, **changes: Any) -> None:
    spec: dict[str, Any] = {
        "name": "smoke",
        "kind": "command",
        "command": command,
        "environment_id": "powershell",
    }
    world.services.artifacts.create(world.project.id, ArtifactSpec(**(spec | changes)))


@pytest.fixture
def artifact_terminal(world: Any, ws: str) -> str:
    """사용자가 + 메뉴에서 실행한 산출물 터미널."""
    command_artifact(world, "make test")
    [registered] = world.services.artifacts.list(world.project.id)
    world.terminals.add(
        "run1",
        workspace_id=ws,
        title="smoke",
        artifact_id=registered.id,
        command="make test",
    )
    return "run1"


def test_only_lookup_tools_are_read_only(world: Any) -> None:
    # 계획 모드에서 노출·실행되는 Tool(docs 6.1). 명령을 실행하거나 터미널을 여는 Tool은 빠진다.
    tools = studio_tools(world.scope)
    assert {tool.name for tool in tools if tool.is_read_only} == {
        "terminal_list",
        "terminal_read",
        "artifact_list",
    }


async def test_lookup_tools_run_in_plan_mode_without_asking(
    world: Any, ws: str, artifact_terminal: str
) -> None:
    channel = RecordingChannel(answer=False)
    calls = [
        ("terminal_list", {}),
        ("terminal_read", {"terminal_id": "t1", "lines": 5}),
        ("artifact_list", {}),
    ]
    for name, arguments in calls:
        result = await execute(world, name, arguments, channel, "read_only")
        assert not result.is_error, (name, result.content)
    assert channel.requests == []
    assert world.terminals.commands == [] and world.terminals.inputs == []
    assert world.exec.calls == []


@pytest.mark.parametrize(
    ("environment_id", "path", "proposed_path", "cwd"),
    [
        ("powershell", r"out\Release\flash tool.exe", r"out\Release\flash tool.exe", None),
        ("wsl:Ubuntu", "flash-tool", "./flash-tool", None),
        ("ssh:lab", "/opt/build-debug/flash-tool", "/opt/build-debug/flash-tool", "/opt"),
    ],
)
async def test_propose_artifact_without_writes_or_exec(
    world: Any, environment_id: str, path: str, proposed_path: str, cwd: str | None
) -> None:
    arguments = {"name": "Flash tool", "path": path, "environment_id": environment_id, "cwd": cwd}
    channel = RecordingChannel(answer=False)
    result = await execute(world, "artifact_propose", arguments, channel, "ask")
    assert not result.is_error
    assert json.loads(result.content) == {
        **arguments,
        "kind": "artifact_proposal",
        "path": proposed_path,
    }
    assert world.services.artifacts.list(world.project.id) == []
    assert channel.requests == [] and world.exec.calls == [] and world.terminals.commands == []

    artifact(world, name="Saved entry", environment_id=environment_id, path=proposed_path, cwd=cwd)
    result = await execute(world, "artifact_propose", arguments, channel, "bypass")
    assert not result.is_error and "already registered as 'Saved entry'" in result.content
    assert len(world.services.artifacts.list(world.project.id)) == 1


@pytest.mark.parametrize(
    ("environment_id", "path", "mode", "error"),
    [
        ("ssh:other", "/out/tool", "ask", "registered execution environment"),
        ("wsl:Ubuntu", "./out/bad\npath", "bypass", "Check the executable"),
        ("powershell", "./out/tool.exe", "read_only", "not marked read-only"),
    ],
)
async def test_rejects_unusable_artifact_proposals(
    world: Any, environment_id: str, path: str, mode: Any, error: str
) -> None:
    result = await execute(
        world,
        "artifact_propose",
        {"name": "Tool", "path": path, "environment_id": environment_id},
        RecordingChannel(answer=True),
        mode,
    )
    assert result.is_error and error in result.content
    assert world.services.artifacts.list(world.project.id) == []


async def test_artifact_terminals_refuse_commands_before_asking(
    world: Any, artifact_terminal: str
) -> None:
    channel = RecordingChannel(answer=True)
    for mode in ("ask", "bypass", "read_only"):
        # 계획 모드는 read_only 표식이 없는 Tool을 그보다 먼저 거부한다.
        expected = "not marked read-only" if mode == "read_only" else "is not a shell"
        result = await execute(
            world,
            "terminal_run",
            {"terminal_id": artifact_terminal, "command": DESTRUCTIVE},
            channel,
            mode,
        )
        assert result.is_error and expected in result.content, mode
        result = await execute(
            world,
            "artifact_run",
            {"name": "smoke", "mode": "terminal", "terminal_id": artifact_terminal},
            channel,
            mode,
        )
        assert result.is_error and expected in result.content, mode
    assert channel.requests == [] and world.terminals.commands == []
    tool = TerminalRunTool(world.scope)
    args = TerminalRunInput(terminal_id=artifact_terminal, command="dir")
    ctx = ToolContext(run_id="r", session_id="s", call_id="x", principal=STUDIO_PRINCIPAL)
    assert tool.approval(args, ctx) is None
    with pytest.raises(ToolError, match="terminal_send_input"):
        await tool.run(args, ctx)


async def test_artifact_terminals_can_be_read_and_answered(
    world: Any, artifact_terminal: str, tool_ctx: ToolContext
) -> None:
    world.terminals.output[artifact_terminal] = "Continue? [y/N]"
    text = await TerminalReadTool(world.scope).run(
        TerminalReadInput(terminal_id=artifact_terminal), tool_ctx
    )
    assert "Continue? [y/N]" in text
    tool = TerminalSendInputTool(world.scope)
    args = TerminalSendInputInput(terminal_id=artifact_terminal, text="y")
    request = approval_of(tool, args, tool_ctx)
    # 지정이 없는 test 터미널이다. 입력 자체는 장치 작업이 아니라 묻는 것은 일반 승인이다.
    assert request.force is False and request.details["입력"] == "y<Enter>"
    await tool.run(args, tool_ctx)
    assert world.terminals.inputs == [(artifact_terminal, "y\r")]


async def test_terminal_list_marks_artifact_terminals(
    world: Any, artifact_terminal: str, tool_ctx: ToolContext
) -> None:
    world.terminals.add(
        "run2", workspace_id=world.workspace_id, title="old", artifact_id="gone", command="x"
    )
    text = await TerminalListTool(world.scope).run(NoInput(), tool_ctx)
    assert (
        f'- id={artifact_terminal} | "smoke" | PowerShell [local] | running | controller=none '
        "| runs artifact 'smoke' (not a shell)" in text.splitlines()
    )
    assert "runs artifact 'old' (not a shell)" in text
    assert "allowed disks set by the user" not in text.split("runs artifact", 1)[1].splitlines()[0]


async def test_artifact_list_shows_command_lines(world: Any, tool_ctx: ToolContext) -> None:
    command_artifact(world, "Get-Disk | Format-List\nexit 0", cwd="C:\\work")
    text = await ArtifactListTool(world.scope).run(NoInput(), tool_ctx)
    assert text.splitlines()[1] == (
        '- name="smoke" | environment=powershell (PowerShell [local]) '
        "| command=Get-Disk | Format-List ⏎ exit 0 | cwd=C:\\work"
    )


async def test_command_artifacts_run_their_saved_line_in_every_mode(
    world: Any, ws: str, tool_ctx: ToolContext
) -> None:
    line = "Clear-Disk -Number 2 -RemoveData"
    command_artifact(world, line)
    tool = ArtifactRunTool(world.scope)
    for args in (
        ArtifactRunInput(name="smoke"),
        ArtifactRunInput(name="smoke", mode="terminal"),
        ArtifactRunInput(name="smoke", mode="terminal", terminal_id="t1"),
    ):
        request = approval_of(tool, args, tool_ctx)
        assert request.details["명령"] == line and request.force is False, args.mode
        assert "disk:2" in str(request.details["사유"])
        await tool.run(args, tool_ctx)
    assert world.exec.calls[0]["command"] == line
    assert [command for _, command, _ in world.terminals.commands] == [line, line]
    # 추가 인수는 받지 않는다: 묻지 않고 실행하지 않는다.
    extra = ArtifactRunInput(name="smoke", args=["-Confirm:$false"])
    assert tool.approval(extra, tool_ctx) is None
    with pytest.raises(ToolError, match="takes no extra arguments"):
        await tool.run(extra, tool_ctx)
    assert len(world.exec.calls) == 1 and len(world.terminals.commands) == 2


async def test_command_artifacts_keep_the_remote_hop_exception(
    world: Any, ws: str, tool_ctx: ToolContext
) -> None:
    command_artifact(world, "ssh lab 'nvme list'", environment_id="wsl:Ubuntu", name="remote")
    tool = ArtifactRunTool(world.scope)
    args = ArtifactRunInput(name="remote")
    request = approval_of(tool, args, tool_ctx)
    assert request.force is False and request.details["명령"] == "ssh lab 'nvme list'"
    await tool.run(args, tool_ctx)
    assert world.exec.calls[-1]["command"] == "ssh lab 'nvme list'"
    # 같은 명령을 exec_command로 보내면 묻지 않고 거부한다.
    exec_args = ExecCommandInput(environment_id="wsl:Ubuntu", command="ssh lab 'nvme list'")
    assert ExecCommandTool(world.scope).approval(exec_args, tool_ctx) is None


async def test_sudo_handoff_does_not_invite_secrets_or_send_input(
    world: Any, ws: str, tool_ctx: ToolContext
) -> None:
    world.terminals.on_run = lambda *_: CommandResult(
        output="hidden", exit_code=None, needs_user_input=True
    )
    tool = TerminalRunTool(world.scope)
    args = TerminalRunInput(terminal_id="t1", command="sudo apt install -y fio")
    text = await tool.run(args, tool_ctx)
    assert "Never ask for a password in chat" in text and "Do not send input" in text
    assert "hidden" not in text and "Timed out" not in text
    world.terminals.add("t1", "ssh:lab", workspace_id=ws, sudo_prompt=True, controller="user")
    read = TerminalReadTool(world.scope)
    assert "Never ask" in await read.run(
        TerminalReadInput(terminal_id="t1", wait_for_output_seconds=60), tool_ctx
    )
    with pytest.raises(ToolError, match="Never ask"):
        await TerminalSendInputTool(world.scope).run(
            TerminalSendInputInput(terminal_id="t1", text="test"), tool_ctx
        )
    assert not world.terminals.inputs
    world.terminals.add(
        "t1",
        "ssh:lab",
        workspace_id=ws,
        controller="user",
        shell_command=ShellCommand(source="agent", status="completed", exit_code=0),
    )
    assert "completed (exit code 0)" in await read.run(
        TerminalReadInput(terminal_id="t1"), tool_ctx
    )
