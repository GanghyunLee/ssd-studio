"""로컬 모의 시리얼 연결로 콘솔 수명과 접근 제한을 확인한다."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from typing import Any

import pytest

from ssd_studio.errors import ConflictError, NotFoundError
from ssd_studio.models import Environment, LaunchSpec
from ssd_studio.terminal.session import TerminalSession

ENVIRONMENT = Environment(id="wsl:Test", kind="wsl", label="Test", location="wsl")


async def test_console_passes_raw_bytes_and_only_accepts_user_input(
    harness: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    key = "STUDIO_TEST_CONSOLE_KEY"
    monkeypatch.setenv(key, "protected")
    monkeypatch.setenv("WSLENV", f"{key}/u:STUDIO_TEST_VISIBLE/u")
    data = "입력\r\x03\x1b"
    spec = LaunchSpec(
        [
            sys.executable,
            "-u",
            "-c",
            f"import os, sys; print('pipe:', sys.stdin.isatty(), sys.stdout.isatty()); "
            f"print('env:', os.environ.get({key!r}), os.environ.get('WSLENV')); "
            f"print('input:', sys.stdin.buffer.read({len(data.encode())}).hex()); "
            "sys.stdin.buffer.read()",
        ],
        "posix",
        unset_env=(key,),
    )
    service = harness.service
    console = await service.create_console(
        environment=ENVIRONMENT, vm_id="vm-1", workspace_id="workspace", spec=spec
    )
    assert (console.vm_id, console.controller, console.artifact_id) == ("vm-1", "user", None)
    assert service.list("workspace") == [console]
    screen = await harness.wait_screen(console.id, "env: None STUDIO_TEST_VISIBLE/u")
    assert "pipe: False False" in screen

    with pytest.raises(ConflictError) as disk:
        service.set_test_devices(console.id, ["/dev/sda"])
    with pytest.raises(ConflictError) as run:
        await service.run_command(console.id, "echo should not run")
    with pytest.raises(ConflictError) as send:
        await service.send_agent_input(console.id, "should not reach serial")
    with pytest.raises(ConflictError) as rerun:
        service.rerun_artifact(console.id)
    assert {e.value.code for e in (disk, run, send, rerun)} == {"not_shell_terminal"}

    service.resize(console.id, 100, 25)
    await service.write_user_input(console.id, data)
    await harness.wait_screen(console.id, "input: " + data.encode().hex())
    await service.close(console.id)
    with pytest.raises(NotFoundError):
        service.get(console.id)


async def test_console_reuses_one_live_connection_and_reopens_after_close(
    harness: Any, tmp_path: Path
) -> None:
    disconnected = tmp_path / "disconnected"
    script = (
        "import sys; from pathlib import Path; print('serial ready', flush=True); "
        "sys.stdin.buffer.read(); "
        f"Path({str(disconnected)!r}).touch()"
    )
    spec = LaunchSpec([sys.executable, "-c", script], "posix")
    service = harness.service
    request = dict(environment=ENVIRONMENT, vm_id="vm-1", workspace_id=None, spec=spec)
    first, second = await asyncio.gather(
        service.create_console(**request), service.create_console(**request)
    )
    assert first.id == second.id
    await harness.wait_screen(first.id, "serial ready")
    with pytest.raises(ConflictError) as blocked:
        await service.create_console(**(request | {"workspace_id": "other-workspace"}))
    assert blocked.value.code == "vm_console_in_use"
    alias = ENVIRONMENT.model_copy(update={"id": "ssh:alias"})
    with pytest.raises(ConflictError) as blocked_alias:
        await service.create_console(**(request | {"environment": alias}))
    assert blocked_alias.value.code == "vm_console_in_use"

    await service.close(first.id)
    assert disconnected.is_file()
    third = await service.create_console(**(request | {"workspace_id": "other-workspace"}))
    assert third.id != first.id
    assert service.list("other-workspace") == [third]


async def test_console_close_unblocks_pending_paste(harness: Any) -> None:
    script = (
        "import sys, time; sys.stdin.buffer.read(1); "
        "print('serial received', flush=True); time.sleep(15)"
    )
    service = harness.service
    console = await service.create_console(
        environment=ENVIRONMENT,
        vm_id="vm-1",
        workspace_id=None,
        spec=LaunchSpec([sys.executable, "-c", script], "posix"),
    )
    paste = asyncio.create_task(service.write_user_input(console.id, "x" * (256 * 1024)))
    await harness.wait_screen(console.id, "serial received")
    assert not paste.done()
    async with asyncio.timeout(5):
        await service.close(console.id)
        await paste


async def test_approved_guest_command_returns_only_delimited_output(harness: Any) -> None:
    # Emulate a POSIX guest on a Windows host without launching QEMU or a shell.
    program = r"""
import re, sys
print("prior console history", flush=True)
line = b""
while not line.endswith(b"\r"):
    line += sys.stdin.buffer.read(1)
nonce = re.search(rb"__SDS_%s_([0-9a-f]{8})__", line).group(1).decode()
assert b"eval 'hostname'" in line
print(f"__SDS_S_{nonce}__\nguest-name\n__SDS_E_{nonce}_0__", flush=True)
sys.stdin.buffer.read()
"""
    service = harness.service
    console = await service.create_console(
        environment=ENVIRONMENT,
        vm_id="vm-1",
        workspace_id="w",
        spec=LaunchSpec([sys.executable, "-u", "-c", program], "powershell"),
    )
    await harness.wait_screen(console.id, "prior console history", timeout=5)
    version = service.console_input_version(console.id)
    result = await service.run_console_command(
        console.id, "hostname", 3, vm_id="vm-1", input_version=version
    )
    assert (result.exit_code, result.output.strip()) == (0, "guest-name")
    assert service.get(console.id).controller == "user"


async def test_guest_rejects_stale_approval_and_supports_takeover(harness: Any) -> None:
    service = harness.service
    program = (
        "import sys; sys.stdin.buffer.read(2); print('received', flush=True); "
        "sys.stdin.buffer.read(1); print('started', flush=True); sys.stdin.buffer.read()"
    )
    console = await service.create_console(
        environment=ENVIRONMENT,
        vm_id="vm-2",
        workspace_id="w",
        spec=LaunchSpec([sys.executable, "-u", "-c", program], "posix"),
    )
    version = service.console_input_version(console.id)
    await service.write_user_input(console.id, "x")
    with pytest.raises(ConflictError):
        service.console_input_version(console.id)
    await service.write_user_input(console.id, "\r")
    await harness.wait_screen(console.id, "received", timeout=5)
    with pytest.raises(ConflictError, match="승인"):
        await service.run_console_command(
            console.id, "hostname", 2, vm_id="vm-2", input_version=version
        )
    run = asyncio.create_task(
        service.run_console_command(
            console.id,
            "hostname",
            5,
            vm_id="vm-2",
            input_version=service.console_input_version(console.id),
        )
    )
    await harness.wait_screen(console.id, "started", timeout=3)
    assert service.get(console.id).controller == "agent"
    with pytest.raises(ConflictError):
        await service.write_user_input(console.id, "user input")
    await service.takeover(console.id, interrupt=True)
    result = await run
    assert result.interrupted and not result.output


async def test_guest_approval_expires_while_waiting_for_typing(
    harness: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = harness.service
    loop = asyncio.get_running_loop()
    waiting = asyncio.Event()
    user_typed = asyncio.Event()

    def typing_until(session: TerminalSession) -> float | None:
        waiting.set()
        return None if user_typed.is_set() else loop.time() + 1

    monkeypatch.setattr(TerminalSession, "_user_typing_until", typing_until)
    program = "import sys; sys.stdin.buffer.read()"
    console = await service.create_console(
        environment=ENVIRONMENT,
        vm_id="vm-1",
        workspace_id="w",
        spec=LaunchSpec([sys.executable, "-u", "-c", program], "posix"),
    )
    run = asyncio.create_task(
        service.run_console_command(
            console.id,
            "hostname",
            3,
            vm_id="vm-1",
            input_version=service.console_input_version(console.id),
        )
    )
    async with asyncio.timeout(5):
        await waiting.wait()
        user_typed.set()
        await service.write_user_input(console.id, "x")
        with pytest.raises(ConflictError) as conflict:
            await run
        assert conflict.value.code == "approval_stale"
    assert service.get(console.id).controller == "user"
