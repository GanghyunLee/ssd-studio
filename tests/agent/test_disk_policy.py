"""캐시된 디스크 목록의 Tool·Claude 정책 반영 (docs 7.3, 7.5, 7.7): 시스템 디스크, 별칭 대응,
`terminal_list` 표시. 실제 분류기로 판정하고 장치 명령은 가짜 터미널에 문자열로만 보낸다.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from agent_claude import CommandRequest

from ssd_studio.agent import tools as tools_module
from ssd_studio.agent.claude_policy import ClaudeCommandPolicy, ask_reason
from ssd_studio.models import ExecResult
from ssd_studio.safety import CommandRisk, DeviceOp
from ssd_studio.services import disks as disks_module
from ssd_studio.services import environments as environments_module

from .conftest import RecordingChannel, World
from .test_test_device_policy import BENCH, DEV, designate, execute, ran, run_in

DATA = Path(__file__).parents[1] / "data" / "disks"
SATA = (DATA / "linux_sata.txt").read_text(encoding="utf-8")
CT_BY_ID = "/dev/disk/by-id/ata-CT1000MX500SSD1_2219E5F1A2B3"
SDA_REASON = "/dev/sda: / ← /dev/sda2; /boot/efi ← /dev/sda1"


def ok(stdout: str) -> ExecResult:
    return ExecResult(exit_code=0, stdout=stdout, stderr="", duration_ms=5)


@pytest.fixture(autouse=True)
def no_echo_delay(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tools_module, "_INPUT_ECHO_DELAY", 0.0)


@pytest.fixture
async def bench(world: World) -> World:
    """WSL test·dev 터미널과 그 machine의 캐시된 목록(SATA 표본, 버전 1)."""
    world.terminals.add(BENCH, "wsl:Ubuntu", workspace_id=world.workspace_id)
    world.terminals.add(DEV, "wsl:Ubuntu", workspace_id=world.workspace_id)
    world.exec.result = ok(SATA)
    assert (await world.services.disks.inventory("wsl:Ubuntu")).version == 1
    world.exec.calls.clear()
    return world


async def test_system_disk_target_asks_even_when_designated(bench: World) -> None:
    designate(bench, "/dev/sda", "/dev/sdb")
    _, channel = await run_in(bench, BENCH, "wipefs -a /dev/sdb1", "bypass")
    assert channel.requests == []

    _, channel = await run_in(bench, BENCH, "wipefs -a /dev/sda1 /dev/sdb1", "bypass")
    details = channel.requests[0][1]
    (reason,) = details["사유"]
    assert "/dev/sda1 [허용 디스크] [시스템 디스크], /dev/sdb1 [허용 디스크])" in reason
    assert details["시스템 디스크"] == [SDA_REASON]
    assert details["허용 디스크"] == (
        "지정: /dev/sda, /dev/sdb — 지정에 포함되지만 시스템 디스크라 묻는다(/dev/sda1)"
    )
    assert ran(bench) == ["wipefs -a /dev/sdb1", "wipefs -a /dev/sda1 /dev/sdb1"]
    assert bench.exec.calls == []  # Tool은 목록을 조회하지 않는다


async def test_dev_terminal_card_shows_the_system_disk(bench: World) -> None:
    _, channel = await run_in(bench, DEV, "wipefs -a /dev/sda", "bypass")
    details = channel.requests[0][1]
    assert "(대상: /dev/sda [시스템 디스크])" in details["사유"][0]
    assert details["시스템 디스크"] == [SDA_REASON]
    _, channel = await run_in(bench, DEV, "wipefs -a /dev/sdb", "bypass")
    assert channel.requests == []


async def test_disabling_allowlist_ignores_saved_devices_but_keeps_system_check(
    bench: World,
) -> None:
    disks = bench.services.disks
    picked = disks.set_test_devices(BENCH, [CT_BY_ID], version=0, disks_version=1)
    disabled = disks.set_test_devices(
        BENCH, [CT_BY_ID], version=picked.test_devices_version, disk_allowlist_enabled=False
    )
    for command in ("wipefs -a /dev/sdc", "dd if=img of=$DEV"):
        output, channel = await run_in(bench, BENCH, command, "bypass", answer=False)
        assert not output.is_error and not channel.requests
    output, channel = await run_in(bench, BENCH, "wipefs -a /dev/sda2", "bypass", answer=False)
    assert output.is_error and channel.requests[0][1]["시스템 디스크"] == [SDA_REASON]
    assert "허용 디스크" not in channel.requests[0][1]
    assert (
        "allowed disks"
        not in (await execute(bench, "terminal_list", {}, RecordingChannel(True), "bypass")).content
    )

    disks.set_test_devices(
        BENCH, [CT_BY_ID], version=disabled.test_devices_version, disk_allowlist_enabled=True
    )
    _, channel = await run_in(bench, BENCH, "wipefs -a /dev/sdb1", "bypass")
    assert not channel.requests
    _, channel = await run_in(bench, BENCH, "wipefs -a /dev/sdc", "bypass")
    assert channel.requests


async def test_aliases_apply_only_to_a_designation_bound_to_a_list(bench: World) -> None:
    # 사용자가 목록 없이 터미널 지정만 바꾼 상태(장치 식별 기록 없음): 문자열 규칙만
    designate(bench, CT_BY_ID)
    _, channel = await run_in(bench, BENCH, "wipefs -a /dev/sdb1", "bypass")
    assert "/dev/sdb1 [지정 안 됨]" in channel.requests[0][1]["사유"][0]

    # 화면이 보던 목록(버전 1)에서 골랐다: 바로 별칭을 쓴다.
    disks = bench.services.disks
    version = bench.terminals.test_devices(BENCH)[1]
    disks.set_test_devices(BENCH, [CT_BY_ID], version=version, disks_version=1)
    _, channel = await run_in(bench, BENCH, "wipefs -a /dev/sdb1", "bypass")
    assert channel.requests == [], json.dumps(channel.requests, ensure_ascii=False)
    _, channel = await run_in(bench, BENCH, "wipefs -a /dev/sdb1", "ask")
    assert "/dev/sdb1 [허용 디스크]" in channel.requests[0][1]["사유"][0]

    # 새 이름을 직접 입력: 다음 조회 목록부터 쓴다.
    version = bench.terminals.test_devices(BENCH)[1]
    disks.set_test_devices(BENCH, [CT_BY_ID, "/dev/sdc"], version=version)
    _, channel = await run_in(bench, BENCH, "wipefs -a /dev/sdb1", "bypass")
    assert channel.requests
    await disks.inventory("wsl:Ubuntu", refresh=True)
    _, channel = await run_in(bench, BENCH, "wipefs -a /dev/sdb1", "bypass")
    assert channel.requests == []
    # 칩 삭제(목록 버전 없이 줄이기만): 기록과 최소 버전을 그대로 둬 별칭을 계속 쓴다.
    version = bench.terminals.test_devices(BENCH)[1]
    disks.set_test_devices(BENCH, [CT_BY_ID], version=version)
    _, channel = await run_in(bench, BENCH, "wipefs -a /dev/sdb1", "bypass")
    assert channel.requests == []


@pytest.mark.parametrize("change", ["refresh", "forget"])
async def test_list_change_before_the_write_is_stale(
    bench: World, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    """별칭 대응 덕에 묻지 않은 호출은 판정 때 목록 버전을 입력 직전에 다시 비교한다."""
    disks = bench.services.disks
    disks.set_test_devices(BENCH, [CT_BY_ID], version=0, disks_version=1)
    terminals = bench.terminals
    original = terminals.run_command

    async def run_command(terminal_id: str, command: str, **kwargs: Any) -> Any:
        # 판정 뒤 입력 전에 목록이 바뀐다(같은 장치로 다시 조회했거나 SSH 호스트를 고침).
        if change == "refresh":
            assert (await disks.inventory("wsl:Ubuntu", refresh=True)).version == 2
        else:
            disks.forget("wsl:Ubuntu")
        return await original(terminal_id, command, **kwargs)

    monkeypatch.setattr(terminals, "run_command", run_command)
    output, channel = await run_in(bench, BENCH, "wipefs -a /dev/sdb1", "bypass")
    assert channel.requests == []
    assert output.is_error
    assert "Nothing was typed" in output.content
    assert ran(bench) == []
    assert bench.terminals.test_devices(BENCH) == ((CT_BY_ID,), 1)  # 지정은 그대로다


async def test_failed_refresh_keeps_the_last_good_list(bench: World) -> None:
    disks = bench.services.disks
    disks.set_test_devices(
        BENCH, [CT_BY_ID, "/dev/sda"], version=0, disks_version=1, require_disk_inventory=True
    )
    bench.exec.result = ExecResult(exit_code=1, stdout="", stderr="x", duration_ms=1)
    failed = await disks.inventory("wsl:Ubuntu", refresh=True)
    assert failed.error is not None
    assert failed.last_good is not None and failed.last_good.version == 1
    # 지정한 시스템 디스크는 마지막 성공 목록으로 계속 묻는다.
    _, channel = await run_in(bench, BENCH, "wipefs -a /dev/sda1", "bypass")
    assert channel.requests[0][1]["시스템 디스크"] == [SDA_REASON]
    # 별칭 대응은 쓰지 않는다(문자열 규칙만).
    _, channel = await run_in(bench, BENCH, "wipefs -a /dev/sdb1", "bypass")
    assert channel.requests[0][1]["허용 디스크"] == "적용 안 함: 현재 디스크 목록을 확인할 수 없음"


@pytest.fixture
def checked_devices(bench: World) -> World:
    bench.services.disks.set_test_devices(
        BENCH, ["/dev/sdb"], version=0, disks_version=1, require_disk_inventory=True
    )
    return bench


@pytest.mark.parametrize("tool", ["terminal_run", "terminal_send_input", "artifact_run"])
async def test_shared_write_rechecks_the_same_device_without_asking(
    checked_devices: World, tool: str
) -> None:
    world = checked_devices
    command = "wipefs -a /dev/sdb /dev/sdb1"
    arguments = {"terminal_id": BENCH}
    if tool == "artifact_run":
        from ssd_studio.services.artifacts import ArtifactSpec

        world.services.artifacts.create(
            world.project.id,
            ArtifactSpec(name="wipe", kind="command", command=command, environment_id="wsl:Ubuntu"),
        )
        arguments.update(name="wipe", mode="terminal")
    else:
        arguments["command" if tool == "terminal_run" else "text"] = command
    channel = RecordingChannel(False)
    output = await execute(world, tool, arguments, channel, "bypass")
    assert not output.is_error, output.content
    assert channel.requests == []
    assert [call["environment_id"] for call in world.exec.calls] == ["wsl:Ubuntu"]
    if tool == "terminal_send_input":
        assert world.terminals.inputs == [(BENCH, command + "\r")]
    else:
        assert ran(world) == [command]


@pytest.mark.parametrize(
    ("result", "reason", "cleared"),
    [
        (ok(SATA.replace("2219E5F1A2B3", "different-serial")), "장치가 바뀐", True),
        (
            ok(SATA.replace('"2219E5F1A2B3"', "null").replace('"0x500a0751e5f1a2b3"', "null")),
            "식별값을 확인할 수 없음",
            True,
        ),
        (
            ExecResult(exit_code=1, stdout="", stderr="connection lost", duration_ms=1),
            "connection lost",
            False,
        ),
        (
            ExecResult(exit_code=None, stdout="", stderr="", duration_ms=1, timed_out=True),
            "초 안에 끝나지",
            False,
        ),
    ],
)
async def test_fresh_disk_check_failure_requires_approval(
    checked_devices: World, result: ExecResult, reason: str, cleared: bool
) -> None:
    world = checked_devices
    world.exec.result = result
    output, channel = await run_in(world, BENCH, "wipefs -a /dev/sdb", "bypass", answer=False)
    assert output.is_error
    assert reason in channel.requests[0][1]["허용 디스크"]
    assert ran(world) == []
    assert len(world.exec.calls) == 1
    assert world.terminals.cleared == ([(BENCH, "device_changed")] if cleared else [])


async def test_fresh_system_disk_check_preserves_warning(checked_devices: World) -> None:
    world = checked_devices
    world.exec.result = ok(SATA.replace(r"/mnt/test\040ssd", "/boot"))
    output, channel = await run_in(world, BENCH, "wipefs -a /dev/sdb", "bypass", answer=False)
    assert output.is_error and ran(world) == []
    assert channel.requests[0][1]["시스템 디스크"] == ["/dev/sdb: /boot ← /dev/sdb1"]


@pytest.mark.parametrize("change", ["inventory", "agent_input", "system_inventory"])
async def test_recheck_cannot_be_replaced_after_the_decision(
    checked_devices: World, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    world = checked_devices
    original = world.terminals.run_command
    if change == "system_inventory":
        world.exec.result = ok(SATA.replace(r"/mnt/test\040ssd", "/boot"))

    async def run_command(terminal_id: str, command: str, **kwargs: Any) -> Any:
        if change == "agent_input":
            await original(terminal_id, "pwd")
        else:
            await world.services.disks.inventory("wsl:Ubuntu", refresh=True)
        return await original(terminal_id, command, **kwargs)

    monkeypatch.setattr(world.terminals, "run_command", run_command)
    output, channel = await run_in(world, BENCH, "wipefs -a /dev/sdb", "bypass")
    assert output.is_error and "Nothing was typed" in output.content
    assert ran(world) == (["pwd"] if change == "agent_input" else [])
    assert bool(channel.requests) is (change == "system_inventory")


async def test_read_and_already_asked_calls_skip_the_disk_query(checked_devices: World) -> None:
    world = checked_devices
    for command, mode, asks in [
        ("wipefs /dev/sdb", "bypass", False),
        ("wipefs -a /dev/sdb /dev/sda", "bypass", True),
        ("wipefs -a /dev/sdb", "ask", True),
    ]:
        _, channel = await run_in(world, BENCH, command, mode, answer=False)
        assert bool(channel.requests) is asks
    assert world.exec.calls == []


@pytest.mark.parametrize("change", ["user_input", "agent_command", "allowlist", "ssh_settings"])
async def test_change_during_disk_recheck_prevents_the_write(
    checked_devices: World, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    world = checked_devices
    disks, terminals = world.services.disks, world.terminals
    terminal_id = BENCH
    if change == "ssh_settings":
        terminal_id = "ssh-bench"
        environment_id = "ssh:lab"
        terminals.add(terminal_id, environment_id, workspace_id=world.workspace_id)
        monkeypatch.setattr(
            world.services.environments, "ssh_shared_launch", lambda *_: None, raising=False
        )
        inventory = await disks.inventory(environment_id)
        disks.set_test_devices(
            terminal_id,
            ["/dev/sdb"],
            version=0,
            disks_version=inventory.version,
            require_disk_inventory=True,
        )

    started, resume = asyncio.Event(), asyncio.Event()
    original = world.exec.run

    async def run(*args: Any, **kwargs: Any) -> ExecResult:
        started.set()
        await resume.wait()
        return await original(*args, **kwargs)

    monkeypatch.setattr(world.exec, "run", run)
    async with asyncio.timeout(3), asyncio.TaskGroup() as tasks:
        pending = tasks.create_task(run_in(world, terminal_id, "wipefs -a /dev/sdb", "bypass"))
        await started.wait()
        if change == "user_input":
            terminals.type_user(terminal_id, "echo changed")
        elif change == "agent_command":
            await terminals.run_command(terminal_id, "pwd")
        elif change == "allowlist":
            disks.set_test_devices(terminal_id, [], version=1, disk_allowlist_enabled=False)
        else:
            disks.forget(terminals.get(terminal_id).environment.id)
            terminals.clear_test_devices(terminal_id, "host_changed")
        resume.set()
        output, channel = await pending
    assert output.is_error and "Nothing was run" in output.content
    assert channel.requests == []
    assert ran(world) == (["pwd"] if change == "agent_command" else [])


async def test_unknown_ssh_environment_requires_approval_without_a_query(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.terminals.add(BENCH, "ssh:lab", workspace_id=world.workspace_id)
    world.terminals.set_test_devices(BENCH, ["/dev/sdb"], require_disk_inventory=True)
    agent_state = world.terminals.agent_state
    monkeypatch.setattr(
        world.terminals,
        "agent_state",
        lambda terminal_id: replace(agent_state(terminal_id), environment_unknown=True),
    )
    output, channel = await run_in(world, BENCH, "wipefs -a /dev/sdb", "bypass", answer=False)
    assert output.is_error and ran(world) == []
    assert "실행 환경" in channel.requests[0][1]["허용 디스크"]
    assert world.exec.calls == []


async def test_exact_path_needs_a_current_verified_list_unless_check_is_off(bench: World) -> None:
    disks = bench.services.disks
    terminal = bench.terminals.get(BENCH)
    assert not terminal.require_disk_inventory
    command = "wipefs -a /dev/sdb"

    manual = disks.set_test_devices(BENCH, ["/dev/sdb"], version=0)
    _, channel = await run_in(bench, BENCH, command, "bypass")
    assert not channel.requests

    checked = disks.set_test_devices(
        BENCH, manual.test_devices, version=manual.test_devices_version, require_disk_inventory=True
    )
    _, channel = await run_in(bench, BENCH, command, "bypass")
    assert channel.requests

    empty = disks.set_test_devices(BENCH, [], version=checked.test_devices_version)
    picked = disks.set_test_devices(
        BENCH, ["/dev/sdb"], version=empty.test_devices_version, disks_version=1
    )
    _, channel = await run_in(bench, BENCH, command, "bypass")
    assert not channel.requests
    _, channel = await run_in(bench, BENCH, "wipefs -a /dev/sdb99", "bypass")
    assert channel.requests  # A matching disk prefix alone does not confirm the target.

    bench.exec.result = ExecResult(exit_code=1, stdout="", stderr="connection lost", duration_ms=1)
    assert (await disks.inventory(terminal.environment.id, refresh=True)).error
    _, channel = await run_in(bench, BENCH, command, "bypass")
    assert channel.requests

    unchecked = disks.set_test_devices(
        BENCH,
        picked.test_devices,
        version=picked.test_devices_version,
        require_disk_inventory=False,
    )
    _, channel = await run_in(bench, BENCH, command, "bypass")
    assert not channel.requests
    disks.set_test_devices(
        BENCH,
        unchecked.test_devices,
        version=unchecked.test_devices_version,
        require_disk_inventory=True,
    )
    _, channel = await run_in(bench, BENCH, command, "bypass")
    assert channel.requests


async def test_failure_without_an_earlier_success_is_like_no_list(world: World) -> None:
    world.terminals.add(BENCH, "wsl:Ubuntu", workspace_id=world.workspace_id)
    world.exec.result = ExecResult(exit_code=1, stdout="", stderr="x", duration_ms=1)
    failed = await world.services.disks.inventory("wsl:Ubuntu")
    assert failed.error is not None and failed.last_good is None
    assert world.services.disks.index_for("wsl:Ubuntu") is None
    designate(world, "/dev/sda")
    _, channel = await run_in(world, BENCH, "wipefs -a /dev/sda1", "bypass")
    assert channel.requests == []  # 시스템 디스크인지 모른다(목록이 없을 때와 같다)


async def test_disks_changed_check_order(bench: World) -> None:
    from ssd_studio.errors import ConflictError

    with pytest.raises(ConflictError) as raised:
        bench.services.disks.set_test_devices(BENCH, ["/dev/sdb"], version=0, disks_version=0)
    assert raised.value.code == "disks_changed"
    assert bench.terminals.test_devices(BENCH) == ((), 0)


async def test_terminal_list_shows_model_serial_and_system_disk(bench: World) -> None:
    designate(bench, "/dev/sdb", "/dev/sda1", "/dev/sdz")
    output = await execute(bench, "terminal_list", {}, RecordingChannel(True), "bypass")
    line = next((line for line in output.content.splitlines() if BENCH in line), output.content)
    assert line.endswith(
        "allowed disks set by the user: /dev/sdb (CT1000MX500SSD1, S/N 2219E5F1A2B3), "
        "/dev/sda1 (Samsung SSD 860 EVO 500GB, S/N S3Z1NB0K123456A) "
        "[system disk: destructive ops always ask], /dev/sdz (inventory check: optional)"
    )
    assert bench.exec.calls == []


async def test_terminal_list_without_a_list(world: World) -> None:
    world.terminals.add(BENCH, "wsl:Ubuntu", workspace_id=world.workspace_id)
    designate(world, "/dev/sdb")
    output = await execute(world, "terminal_list", {}, RecordingChannel(True), "bypass")
    assert any(
        line.endswith("allowed disks set by the user: /dev/sdb (inventory check: optional)")
        for line in output.content.splitlines()
    )
    assert world.exec.calls == []


# --- Claude 셸 정책 ---

WINDOWS = json.dumps(
    {
        "disks": [
            {"Number": 0, "Model": "CT250P2SSD8", "SerialNumber": "A", "IsBoot": True},
            {"Number": 2, "Model": "Samsung SSD 850 PRO", "SerialNumber": "B"},
        ],
        "partitions": [
            {"DiskNumber": 0, "PartitionNumber": 3, "DriveLetter": "C", "IsBoot": True},
        ],
        "warnings": [],
    }
)
BOOT_REASON = r"\\.\PhysicalDrive0: 부팅 디스크(IsBoot, C:)"


def _request(command: str, tool: str) -> CommandRequest:
    return CommandRequest(
        tool_name=tool,
        command=command,
        permission_mode="acceptEdits",
        session_id="s",
        run_id="r",
        subagent=False,
    )


async def test_claude_ask_reason_names_the_system_disk(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(disks_module, "_IS_WINDOWS", True)
    monkeypatch.setattr(environments_module, "_IS_WINDOWS", True)
    policy = ClaudeCommandPolicy(world.services)
    command = "Clear-Disk -Number 0 -RemoveData"
    before = await policy(_request(command, "PowerShell"))
    assert before is not None and before.decision == "allow"
    assert "시스템 디스크" not in (before.reason or "")  # 목록이 없으면 지금처럼

    world.exec.result = ok(WINDOWS)
    await world.services.disks.inventory("powershell")
    verdict = await policy(_request(command, "PowerShell"))
    assert verdict is not None and verdict.decision == "ask"
    assert (verdict.reason or "").endswith(f" — 시스템 디스크: {BOOT_REASON}")
    other = await policy(_request("Clear-Disk -Number 2 -RemoveData", "PowerShell"))
    assert other is not None and other.decision == "allow"
    # Windows의 Bash는 Git Bash 이름(/dev/sda = 디스크 0)으로 본다.
    bash = await policy(_request("dd if=/dev/zero of=/dev/sda3 bs=1M", "Bash"))
    assert bash is not None and (bash.reason or "").endswith(f" — 시스템 디스크: {BOOT_REASON}")
    # 다시 조회가 실패해도 마지막 성공 목록으로 판정한다.
    world.exec.result = ExecResult(exit_code=1, stdout="", stderr="x", duration_ms=1)
    assert (await world.services.disks.inventory("powershell", refresh=True)).error
    after = await policy(_request(command, "PowerShell"))
    assert after is not None and (after.reason or "").endswith(f" — 시스템 디스크: {BOOT_REASON}")


def test_ask_reason_includes_system_disk_reasons() -> None:
    risk = CommandRisk((DeviceOp("Clear-Disk", "디스크 지우기", ("disk:0",)),))
    reason = ask_reason(risk, [BOOT_REASON, "x"])
    assert reason == (
        f"위험한 장치 작업: 디스크 지우기 (대상: disk:0) — 시스템 디스크: {BOOT_REASON}; x"
    )
    assert ask_reason(risk) == "위험한 장치 작업: 디스크 지우기 (대상: disk:0)"
