"""A real password transport, with simulated disk and VM commands."""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import Mock

import asyncssh
import pytest

from ssd_studio.agent.scope import WorkspaceScope
from ssd_studio.agent.terminal_input import TerminalInputs
from ssd_studio.agent.tools import NoInput, TerminalListTool, TerminalOpenInput, TerminalOpenTool
from ssd_studio.errors import ConflictError
from ssd_studio.services import create_services
from ssd_studio.services.disks import LINUX_COMMAND
from ssd_studio.services.environments import SshHostSpec

PASSWORD = "private test input"


class Server(asyncssh.SSHServer):
    def password_auth_supported(self) -> bool:
        return True

    def validate_password(self, username: str, password: str) -> bool:
        return username == "tester" and password == PASSWORD


@pytest.mark.parametrize("failure", [None, "changed_key", "wrong_password"])
async def test_agent_shared_ssh(tmp_path, failure: str | None, monkeypatch) -> None:
    connections = set()
    fail_vm = False
    shell_input = asyncio.Queue[bytes]()

    async def serve(process: asyncssh.SSHServerProcess[Any]) -> None:
        connections.add(process.get_extra_info("connection"))
        if not process.command:
            process.stdout.write(b"prompt> ")
            shell_input.put_nowait(await process.stdin.readexactly(4))
            await process.stdin.read()
        elif process.command == LINUX_COMMAND:
            process.stdout.write(b'@@lsblk\n{"blockdevices":[]}\n@@end\n')
        elif process.command == "stream":
            process.stdout.write(await process.stdin.readexactly(4))
        elif fail_vm:
            process.exit(127)
            return
        else:
            assert process.command.startswith("exec python3 -I")
            process.stdout.write(
                b'{"state":"stopped","vm_id":null,"image":null,"images":[],'
                b'"qemu":true,"accelerator":null,"message":"OK"}'
            )
        process.exit(0)

    key = asyncssh.generate_private_key("ssh-ed25519")
    async with (
        asyncssh.listen(
            "127.0.0.1",
            0,
            server_factory=Server,
            server_host_keys=[key],
            process_factory=serve,
            encoding=None,
        ) as server,
        asyncio.timeout(20),
    ):
        port = server.get_port()
        trusted = asyncssh.generate_private_key("ssh-ed25519") if failure == "changed_key" else key
        (tmp_path / "known_hosts").write_bytes(
            f"[127.0.0.1]:{port} ".encode() + trusted.export_public_key()
        )
        services = create_services(tmp_path / "data")
        envs = services.environments
        monkeypatch.setattr(envs, "_ssh_config", tmp_path / "config")
        spec = SshHostSpec(
            name="test", user="tester", host="127.0.0.1", port=port, shared_login=True
        )
        host = envs.create_ssh_host(spec)
        target = f"ssh:{host.id}"
        scope = WorkspaceScope(services, "project", "workspace", str(tmp_path), TerminalInputs())
        terminals = services.terminals
        try:
            assert (await services.disks.inventory(target)).error
            assert "공유 로그인" in (await services.vms.status(target)).message
            events = services.events.subscribe()
            opening = asyncio.create_task(
                TerminalOpenTool(scope).run(TerminalOpenInput(environment_id=target), Mock())
            )
            while not terminals.list():
                await anext(events)
            tid = terminals.list()[0].id
            if failure == "changed_key":
                assert "failed" in await opening
                while terminals.get(tid).status == "running":
                    await anext(events)
                assert "호스트 키" in terminals.read_output(tid)
                assert "비밀번호" not in terminals.read_output(tid)
                assert not connections
                return
            while "비밀번호" not in terminals.read_output(tid):
                assert not opening.done(), terminals.read_output(tid)
                await terminals.wait_for_output(tid, 1)
            assert "pending" in await TerminalListTool(scope).run(NoInput(), Mock())
            with pytest.raises(ConflictError, match="로그인 중"):
                await terminals.send_agent_input(tid, "agent input\r")
            if failure == "wrong_password":
                await terminals.write_user_input(tid, "invalid password\r")
                assert "failed" in await opening
                assert "invalid password" not in terminals.read_output(tid)
                assert not connections
                return
            await terminals.write_user_input(tid, PASSWORD + "\r")
            assert "authenticated" in await opening
            assert terminals.get(tid).controller == "none"
            assert "authenticated" in await TerminalListTool(scope).run(NoInput(), Mock())
            await terminals.send_agent_input(tid, "pwd\r")
            assert await shell_input.get() == b"pwd\r"
            assert (await services.disks.inventory(target)).error is None
            status = await services.vms.status(target)
            assert status.state == "stopped", status.message
            fail_vm = True
            assert "Python" in (await services.vms.status(target)).message
            summary = await TerminalListTool(scope).run(NoInput(), Mock())
            assert (
                "disk inventory: succeeded" in summary
                and "VM status check: failed (vm_helper)" in summary
            )
            assert PASSWORD not in terminals.read_output(tid)
            assert PASSWORD not in summary
            async with services.exec.open_pipe(envs.shared_launch(target, "stream")) as pipe:
                await pipe.write(b"\x00\xffAB")
                assert await pipe.read() == b"\x00\xffAB"
            assert len(connections) == 1
            await terminals.close(tid)
            assert "공유 로그인" in (await services.vms.status(target)).message
            assert (await services.disks.inventory(target, refresh=True)).error
            second = await terminals.create(target)
            while "비밀번호" not in terminals.read_output(second.id):
                await terminals.wait_for_output(second.id, 1)
            await terminals.write_user_input(second.id, PASSWORD + "\r")
            assert "authenticated" in await terminals.wait_for_ssh_login(second.id)
            assert (await services.disks.inventory(target)).error is None
            assert len(connections) == 2
            envs.update_ssh_host(host.id, spec.model_copy(update={"user": "other"}))
            assert "공유 로그인" in (await services.vms.status(target)).message
            assert services.vms.last_check(target) == "failed (ssh_login_required)"
        finally:
            await services.aclose()
