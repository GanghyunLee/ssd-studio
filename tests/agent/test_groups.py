"""Group selection is per message and cannot turn a VM into its host."""

from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest
from agent_core import ToolContext, ToolError

from ssd_studio.agent.tools import (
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
)
from ssd_studio.models import CommandResult, LaunchSpec
from ssd_studio.services.artifacts import ArtifactSpec
from ssd_studio.terminal import TerminalService

from .conftest import ENVIRONMENTS, World, approval_of
from .test_context import context


def grouped(ctx: ToolContext, *ids: str, guest: bool = False) -> ToolContext:
    group = {
        "name": "Lab",
        "environments": [{"id": i, "version": None} for i in ids],
        "consoles": [{"id": "serial", "vm_id": "vm-1"}] if guest else [],
    }
    return ctx.model_copy(update={"run_client_context": {"target_group": group}})


async def test_group_targets_and_ordinary_turn_are_independent(
    world: World, tool_ctx: ToolContext
) -> None:
    world.terminals.add("unselected", workspace_id=world.workspace_id)
    world.terminals.add("linux", "wsl:Ubuntu", workspace_id=world.workspace_id)
    world.terminals.add("old", "ssh:lab", workspace_id=None, host_changed=True)
    world.terminals.add("foreign", "ssh:lab", workspace_id="other")
    ctx = grouped(tool_ctx, "wsl:Ubuntu", "ssh:lab")
    info = await context(world, {**ctx.run_client_context, "active_terminal_id": "unselected"})
    listing = await TerminalListTool(world.scope).run(NoInput(), ctx)
    for text in (info, listing):
        assert "Lab" in text and "ssh:lab" in text and "wsl:Ubuntu" in text
        assert "linux" in text and "unselected" not in text and "foreign" not in text
        assert "id=old" not in text and "viewing this terminal" not in text
    run = TerminalRunTool(world.scope)
    args = TerminalRunInput(terminal_id="linux", command="hostname")
    assert approval_of(run, args, ctx).details["환경 그룹"] == "Lab"
    await run.run(args, ctx)
    remote = TerminalOpenTool(world.scope)
    opened = TerminalOpenInput(environment_id="ssh:lab")
    approval_of(remote, opened, ctx)
    await remote.run(opened, ctx)
    assert world.terminals.commands == [("linux", "hostname", 900)]
    assert "unselected" in await TerminalListTool(world.scope).run(NoInput(), tool_ctx)


async def test_group_terminal_open_rechecks_resolved_ssh_target(
    world: World, tool_ctx: ToolContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    host, family = ENVIRONMENTS["ssh:lab"]
    selected = host.model_copy(update={"connection_version": "selected"})
    monkeypatch.setitem(ENVIRONMENTS, host.id, (selected, family))
    ctx = grouped(tool_ctx, host.id)
    group: Any = ctx.run_client_context["target_group"]
    group["environments"][0]["version"] = selected.connection_version

    # Simulate a host edit during asynchronous SSH configuration resolution.
    changed = selected.model_copy(update={"connection_version": "changed"})
    resolve = AsyncMock(return_value=(changed, LaunchSpec(["ssh", "other"], family)))
    backend = Mock()
    service = TerminalService(Mock(), resolve_user_launch=resolve, backend=backend)
    monkeypatch.setattr(world.terminals, "create", service.create)
    tool = TerminalOpenTool(world.scope)
    args = TerminalOpenInput(environment_id=host.id)
    approval_of(tool, args, ctx)
    with pytest.raises(ToolError, match="SSH 호스트 설정"):
        await tool.run(args, ctx)
    resolve.assert_awaited_once()
    backend.spawn.assert_not_called()


async def test_group_cannot_run_outside_targets(world: World, tool_ctx: ToolContext) -> None:
    world.terminals.add("outside", workspace_id=world.workspace_id)
    world.services.artifacts.create(
        world.project.id, ArtifactSpec(name="local", path="test.exe", environment_id="powershell")
    )
    ctx = grouped(tool_ctx, "ssh:lab")
    scope = world.scope
    calls: list[tuple[Any, Any]] = [
        (TerminalRunTool(scope), TerminalRunInput(terminal_id="outside", command="hostname")),
        (TerminalSendInputTool(scope), TerminalSendInputInput(terminal_id="outside", text="a")),
        (TerminalReadTool(scope), TerminalReadInput(terminal_id="outside")),
        (TerminalOpenTool(scope), TerminalOpenInput(environment_id="powershell")),
        (ExecCommandTool(scope), ExecCommandInput(environment_id="powershell", command="dir")),
        (ArtifactRunTool(scope), ArtifactRunInput(name="local")),
    ]
    for tool, args in calls:
        assert tool.approval(args, ctx) is None
        with pytest.raises(ToolError, match="outside"):
            await tool.run(args, ctx)
    assert not world.terminals.commands and not world.exec.calls


@pytest.mark.parametrize("case", ["empty", "duplicate", "missing", "other", "changed"])
async def test_stale_group_fails_closed(world: World, tool_ctx: ToolContext, case: str) -> None:
    world.terminals.add("serial", workspace_id="other", vm_id="vm-1")
    ctx = {
        "empty": grouped(tool_ctx),
        "duplicate": grouped(tool_ctx, "powershell", "powershell"),
        "missing": grouped(tool_ctx, "powershell", "wsl:gone"),
        "other": grouped(tool_ctx, "powershell", guest=True),
        "changed": grouped(tool_ctx, "powershell", "ssh:lab"),
    }[case]
    if case == "changed":
        group: Any = ctx.run_client_context["target_group"]
        group["environments"][1]["version"] = "old-version"
    assert "invalid" in await context(world, ctx.run_client_context)
    with pytest.raises(ToolError, match="invalid"):
        await ExecCommandTool(world.scope).run(
            ExecCommandInput(environment_id="powershell", command="dir"), ctx
        )
    assert not world.exec.calls


async def test_guest_only_forces_approval_and_rechecks_user_activity(
    world: World, tool_ctx: ToolContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.terminals.add("serial", workspace_id=world.workspace_id, vm_id="vm-1")
    ctx = grouped(tool_ctx, guest=True)
    tool = TerminalRunTool(world.scope)
    args = TerminalRunInput(terminal_id="serial", command="hostname")
    run = AsyncMock(return_value=CommandResult(exit_code=0, output="guest"))
    version = 1
    monkeypatch.setattr(world.terminals, "console_input_version", lambda _: version, raising=False)
    monkeypatch.setattr(world.terminals, "run_console_command", run, raising=False)
    with pytest.raises(ToolError, match="outside"):
        await ExecCommandTool(world.scope).run(
            ExecCommandInput(environment_id="powershell", command="hostname"), ctx
        )
    with pytest.raises(ToolError):
        await TerminalReadTool(world.scope).run(TerminalReadInput(terminal_id="serial"), ctx)
    with pytest.raises(ToolError):
        await tool.run(args, ctx)
    assert approval_of(tool, args, ctx).force
    version += 1
    with pytest.raises(ToolError):
        await tool.run(args, ctx)
    run.assert_not_called()
    approval = approval_of(tool, args, ctx)
    assert approval.force and "vm-1" in str(approval.details)
    assert "VM guest vm-1" in await tool.run(args, ctx)
    run.assert_awaited_once_with("serial", "hostname", 120, vm_id="vm-1", input_version=2)
    assert not world.exec.calls and not world.terminals.commands
