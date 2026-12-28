"""Dev Studio의 정책은 모의 셸과 승인 채널만 사용해 검증한다."""

from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
from agent_core import ContextRequest, ToolContext, ToolError

from ssd_studio.agent.claude_policy import claude_command_policy
from ssd_studio.agent.context import StudioContextProvider
from ssd_studio.agent.tools import (
    DevTerminalListInput,
    NoInput,
    TerminalListTool,
    TerminalOpenInput,
    TerminalOpenTool,
    studio_tools,
)
from ssd_studio.errors import UnavailableError
from ssd_studio.models import Workspace

from .conftest import RecordingChannel, World
from .test_claude_policy import request
from .test_disk_policy import SATA, SDA_REASON, ok
from .test_test_device_policy import execute, run_in


@pytest.fixture
def dev(world: World) -> World:
    world.scope = replace(world.scope, dev=True)
    world.terminals.add(
        "shell", "wsl:Ubuntu", workspace_id=world.workspace_id, cwd=world.workspace_path
    )
    world.terminals.set_test_devices("shell", ["/dev/sda"], require_disk_inventory=True)
    return world


async def test_only_shared_shells(dev: World, tool_ctx: ToolContext) -> None:
    dev.terminals.add("serial", workspace_id=dev.workspace_id, vm_id="guest")
    dev.terminals.add("runner", workspace_id=dev.workspace_id, artifact_id="example")
    tools = studio_tools(dev.scope)
    assert {t.name for t in tools} == {
        "terminal_list",
        "terminal_read",
        "terminal_open",
        "terminal_run",
        "terminal_send_input",
        "exec_command",
    }
    assert dev.scope.find_terminal("serial") is dev.scope.find_terminal("runner") is None
    opened = await TerminalOpenTool(dev.scope).run(
        TerminalOpenInput(environment_id="ssh:lab"), tool_ctx
    )
    listing = TerminalListTool(dev.scope)
    text = await listing.run(NoInput(), tool_ctx)
    assert "No matching workspace terminals in the default environment" in text
    assert "wsl:Ubuntu" not in text and "ssh:lab" not in text
    text = await listing.run(DevTerminalListInput(include_other_environments=True), tool_ctx)
    assert "shell" in text and "ssh:lab" in text
    assert "login directory" in text
    for word in ("disk", "vm", "serial", "runner", "/dev/sda", "ssd studio", "artifact"):
        assert word not in (text + opened + " ".join(t.description for t in tools)).lower()
    forged = tool_ctx.model_copy(update={"run_client_context": {"target_group": {}}})
    with pytest.raises(ToolError, match="unavailable"):
        await listing.run(NoInput(), forged)


@pytest.mark.parametrize(
    ("environment", "command", "force"),
    [
        ("powershell", "Format-Volume -DriveLetter C", True),
        ("powershell", "Clear-Disk -Number 0 -RemoveData", True),
        ("powershell", "Format-Volume -DriveLetter C -WhatIf", False),
        ("powershell", r"Set-Content C:\work\file.txt data", False),
        ("wsl:Ubuntu", "dd if=x of=/dev/sda", True),
        ("wsl:Ubuntu", "mkfs.ext4 /dev/nvme0n1p1", True),
        ("wsl:Ubuntu", "mkfs.ext4 target.img", False),
        ("wsl:Ubuntu", "dd if=x of=$DEV", False),
        ("wsl:Ubuntu", "check-args /dev/sda", False),
        ("wsl:Ubuntu", "ssh lab uptime", False),
        ("wsl:Ubuntu", "npm test > /dev/null", False),
    ],
)
async def test_explicit_writes_even_without_inventory(
    dev: World, environment: str, command: str, force: bool
) -> None:
    channel = RecordingChannel(False)
    args = {"environment_id": environment, "command": command}
    output = await execute(dev, "exec_command", args, channel, "bypass")
    assert bool(channel.requests) is force
    assert output.is_error is force
    assert [c["command"] for c in dev.exec.calls] == ([] if force else [command])

    tool = "PowerShell" if environment == "powershell" else "Bash"
    verdict = await claude_command_policy(dev.services, dev=True)(
        request(command, "acceptEdits", tool, subagent=True)
    )
    assert verdict and verdict.decision == ("ask" if force else "allow")


async def test_shared_shell_uses_cached_system_reason_without_allowlist(dev: World) -> None:
    dev.exec.result = ok(SATA)
    await dev.services.disks.inventory("wsl:Ubuntu")
    dev.exec.calls.clear()
    _, channel = await run_in(dev, "shell", "wipefs -a /dev/sda1", "bypass", answer=False)
    assert channel.requests[0][1]["시스템 디스크"] == [SDA_REASON]
    assert "허용 디스크" not in channel.requests[0][1]
    assert not dev.terminals.commands and not dev.exec.calls
    _, channel = await run_in(dev, "shell", "dd if=x of=$DEV", "bypass", answer=False)
    assert not channel.requests and not dev.exec.calls
    _, channel = await run_in(dev, "shell", "ssh lab", "bypass", answer=False)
    assert not channel.requests and dev.terminals.cleared == [("shell", "remote_hop")]


async def test_partial_input_from_ssd_is_classified_before_dev_enter(dev: World) -> None:
    ssd = replace(dev, scope=replace(dev.scope, dev=False))
    args = {"terminal_id": "shell", "text": "dd if=x of=", "press_enter": False}
    await execute(ssd, "terminal_send_input", args, RecordingChannel(True), "ask")
    channel = RecordingChannel(False)
    args.update(text="/dev/sda", press_enter=True)
    output = await execute(dev, "terminal_send_input", args, channel, "bypass")
    assert output.is_error and channel.requests
    assert dev.terminals.inputs == [("shell", "dd if=x of=")]


async def test_dev_context_uses_only_selected_worktree_and_valid_shell(
    dev: World, tool_ctx: ToolContext, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    checkout = tmp_path / "feature  checkout"
    checkout.mkdir()
    worktree = Workspace(
        id=dev.workspace_id,
        project_id=dev.project.id,
        path=str(checkout),
        kind="worktree",
        branch="feature",
        is_main=False,
    )
    monkeypatch.setattr(dev.services.projects, "workspaces", AsyncMock(return_value=[worktree]))
    scope = replace(dev.scope, workspace_path=str(checkout))
    dev.terminals.add("local-tab", workspace_id=dev.workspace_id, cwd=str(checkout))
    dev.terminals.add("local-home", workspace_id=dev.workspace_id)
    dev.terminals.add("wsl-home", "wsl:Ubuntu", workspace_id=dev.workspace_id)
    dev.terminals.add(
        "wsl-tab", "wsl:Ubuntu", workspace_id=dev.workspace_id, cwd=str(checkout / "src")
    )
    dev.terminals.add("wrong-root", workspace_id=dev.workspace_id, cwd=dev.project.path)
    dev.terminals.add("foreign", "ssh:lab", workspace_id="other")
    dev.terminals.add("finished", "ssh:lab", workspace_id=dev.workspace_id, status="exited")
    dev.terminals.add("remote", "ssh:lab", workspace_id=dev.workspace_id)
    dev.terminals.add("old-host", "ssh:lab", workspace_id=dev.workspace_id, host_changed=True)

    async def context(active: object) -> str:
        request = ContextRequest(
            run_id="r",
            session_id="s",
            principal=tool_ctx.principal,
            user_message="test",
            client_context={"active_terminal_id": active},
        )
        (item,) = await StudioContextProvider(scope).provide(request)
        assert str(checkout) in item.content and "branch feature" in item.content
        assert "Matching workspace terminals in the default environment" in item.content
        assert dev.project.path not in item.content
        return item.content

    for active in (
        "local-tab",
        "local-home",
        "wsl-home",
        "foreign",
        "wrong-root",
        "finished",
        None,
        ["shell"],
    ):
        body = await context(active)
        assert "powershell" in body and "local-tab" in body
        assert "wrong-root" not in body and "local-home" not in body
        assert "wsl" not in body.lower() and "ssh" not in body.lower()
    wsl = await context("wsl-tab")
    assert "wsl-tab" in wsl and "wsl-home" not in wsl
    assert "wsl:Ubuntu" in wsl and "powershell" not in wsl and "ssh:lab" not in wsl
    remote = await context("remote")
    assert "old-host" not in remote
    assert "ssh:lab" in remote and "wsl:Ubuntu" not in remote and "local-tab" not in remote
    listing = TerminalListTool(scope)
    text = await listing.run(NoInput(), tool_ctx)
    assert "local-tab" in text and "local-home" not in text and "wsl-home" not in text
    assert f"started in {checkout}" in text
    all_shells = await listing.run(DevTerminalListInput(include_other_environments=True), tool_ctx)
    assert "local-home" in all_shells and "wsl-home" in all_shells
    old_host = next(line for line in all_shells.splitlines() if "id=old-host " in line)
    assert "verify host before reuse" in old_host
    monkeypatch.setattr(
        dev.services.projects,
        "workspaces",
        AsyncMock(side_effect=UnavailableError(dev.project.path)),
    )
    request = ContextRequest(
        run_id="r", session_id="s", principal=tool_ctx.principal, user_message="test"
    )
    (item,) = await StudioContextProvider(scope).provide(request)
    assert str(checkout) in item.content and dev.project.path not in item.content


@pytest.mark.parametrize(
    ("name", "args"),
    [
        ("terminal_open", {"environment_id": "wsl:Ubuntu"}),
        ("terminal_run", {"terminal_id": "shell", "command": "pwd"}),
        ("terminal_send_input", {"terminal_id": "shell", "text": "y"}),
        ("terminal_read", {"terminal_id": "shell"}),
        ("exec_command", {"environment_id": "ssh:lab", "command": "pwd"}),
        ("exec_command", {"environment_id": "powershell", "command": "wsl.exe pwd"}),
        ("exec_command", {"environment_id": "powershell", "command": "cd ..; pwd"}),
        ("exec_command", {"environment_id": "powershell", "command": "git -C ../main status"}),
        ("exec_command", {"environment_id": "powershell", "command": "pwd", "cwd": "../main"}),
    ],
)
async def test_dev_target_switch_does_not_add_approval(
    dev: World, name: str, args: dict[str, Any]
) -> None:
    channel = RecordingChannel(False)
    result = await execute(dev, name, args, channel, "bypass")
    assert not channel.requests
    assert not result.is_error, result.content


@pytest.mark.parametrize("environment", ["powershell", "wsl:Ubuntu"])
async def test_dev_cwd_defaults_to_checkout_without_restricting_explicit_paths(
    dev: World, tmp_path: Path, environment: str
) -> None:
    checkout = tmp_path / "linked"
    (checkout / "src").mkdir(parents=True)
    dev.scope = replace(dev.scope, workspace_path=str(checkout))
    channel = RecordingChannel(False)
    directories = [
        (None, str(checkout)),
        ("src", str(checkout / "src")),
        ("~", "~"),
        ("~/project", "~/project"),
        (dev.project.path, dev.project.path),
    ]
    if environment == "wsl:Ubuntu":
        directories.append(("/home/other", "/home/other"))
    for cwd, expected in directories:
        args = {"environment_id": environment, "command": "pwd", "cwd": cwd}
        result = await execute(dev, "exec_command", args, channel, "bypass")
        assert not channel.requests and not result.is_error
        assert dev.exec.calls[-1]["cwd"] == expected
