"""Dev Studio의 정책은 모의 셸과 승인 채널만 사용해 검증한다."""

from dataclasses import replace

import pytest
from agent_core import ToolContext, ToolError

from ssd_studio.agent.claude_policy import claude_command_policy
from ssd_studio.agent.tools import (
    NoInput,
    TerminalListTool,
    TerminalOpenInput,
    TerminalOpenTool,
    studio_tools,
)

from .conftest import RecordingChannel, World
from .test_claude_policy import request
from .test_disk_policy import SATA, SDA_REASON, ok
from .test_test_device_policy import execute, run_in


@pytest.fixture
def dev(world: World) -> World:
    world.scope = replace(world.scope, dev=True)
    world.terminals.add("shell", "wsl:Ubuntu", workspace_id=world.workspace_id)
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
    assert "shell" in text and "ssh:lab" in text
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
