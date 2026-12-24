"""A real password transport, with simulated disk and VM commands."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import re
import shlex
import subprocess
from typing import Any
from unittest.mock import Mock

import asyncssh
import httpx
import pytest
from pydantic import SecretStr

from ssd_studio.agent.scope import WorkspaceScope
from ssd_studio.agent.terminal_input import TerminalInputs
from ssd_studio.agent.tools import NoInput, TerminalListTool, TerminalOpenInput, TerminalOpenTool
from ssd_studio.api.auth import StudioAuth
from ssd_studio.app import create_app
from ssd_studio.errors import ConflictError, UnavailableError
from ssd_studio.services import create_services
from ssd_studio.services import environments as environments_module
from ssd_studio.services.credentials import WindowsCredentials
from ssd_studio.services.disks import LINUX_COMMAND
from ssd_studio.services.environments import SshHostSpec
from ssd_studio.services.vms import _helper

PASSWORD = "private test input"


class Server(asyncssh.SSHServer):
    def password_auth_supported(self) -> bool:
        return True

    def validate_password(self, username: str, password: str) -> bool:
        return username == "tester" and password == PASSWORD


def test_automatic_mode_preserves_openssh_proxy_settings(tmp_path, monkeypatch) -> None:
    key = asyncssh.generate_private_key("ssh-ed25519")
    (tmp_path / "known_hosts").write_bytes(b"127.0.0.1 " + key.export_public_key())
    settings = b"hostname 127.0.0.1\nuser tester\nport 22\n"

    def effective_config(argv, **options):
        output = settings if "-F" in argv else settings + b"proxyjump gateway\n"
        return subprocess.CompletedProcess(argv, 0, output, b"")

    monkeypatch.setattr(environments_module, "run_quiet", effective_config)
    host = environments_module.SshHost(id="stored", name="stored", host="127.0.0.1")
    assert environments_module._automatic_ssh_target("ssh", host, tmp_path / "config") is None


@pytest.mark.parametrize(
    ("saved_host", "shared", "keyboard_interactive"),
    [("127.0.0.1", False, False), ("rig-alias", False, False), ("rig-alias", True, True)],
)
async def test_user_opens_saved_host_and_queries_disks_with_one_login(
    tmp_path, monkeypatch, saved_host, shared, keyboard_interactive
) -> None:
    stored_passwords: dict[str, SecretStr] = {}
    monkeypatch.setattr(WindowsCredentials, "available", property(lambda self: True))
    monkeypatch.setattr(WindowsCredentials, "read", lambda self, key: stored_passwords.get(key))
    monkeypatch.setattr(
        WindowsCredentials, "save", lambda self, key, value: stored_passwords.update({key: value})
    )
    monkeypatch.setattr(
        WindowsCredentials, "delete", lambda self, key: stored_passwords.pop(key, None)
    )
    connections = set()
    authentications = []
    vm_actions = []
    payload = bytes(range(256)) * 2048

    class PasswordServer(Server):
        def password_auth_supported(self) -> bool:
            return not keyboard_interactive

        def kbdint_auth_supported(self) -> bool:
            return keyboard_interactive

        def get_kbdint_challenge(self, username, lang, submethods):
            return "", "", "", [("Password: ", False)]

        def validate_kbdint_response(self, username, responses):
            return len(responses) == 1 and self.validate_password(username, responses[0])

        def validate_password(self, username: str, password: str) -> bool:
            authentications.append(username)
            return super().validate_password(username, password)

    async def serve(process: asyncssh.SSHServerProcess[Any]) -> None:
        connections.add(process.get_extra_info("connection"))
        if process.command is None:
            process.stdout.write(b"prompt> ")
            await process.stdin.read()
        elif process.command == LINUX_COMMAND:
            process.stdout.write(b'@@lsblk\n{"blockdevices":[]}\n@@end\n')
        elif process.command == "sha256sum":
            assert process.get_terminal_type() is None
            data = await process.stdin.read()
            process.stdout.write(hashlib.sha256(data).hexdigest().encode())
        elif process.command == "mkdir /protected/test":
            process.stderr.write(b"mkdir: Permission denied\n")
            process.exit(1)
            return
        elif process.command.startswith("exec python3 -I"):
            assert await process.stdin.read() == _helper()
            request = shlex.split(process.command)[-1]
            vm_actions.append(json.loads(base64.b64decode(request))[0])
            if vm_actions[-1] == "nvme_controllers":
                process.stdout.write(b'{"controllers":[]}')
                process.exit(0)
                return
            process.stdout.write(
                b'{"state":"stopped","vm_id":null,"image":null,"images":[],'
                b'"qemu":true,"accelerator":null,"message":"OK"}'
            )
        else:
            pytest.fail("unexpected SSH channel")
        process.exit(0)

    key = asyncssh.generate_private_key("ssh-ed25519")
    async with (
        asyncssh.listen(
            "127.0.0.1",
            0,
            server_factory=PasswordServer,
            process_factory=serve,
            server_host_keys=[key],
            encoding=None,
        ) as server,
        asyncio.timeout(25),
    ):
        port = server.get_port()
        (tmp_path / "known_hosts").write_bytes(
            f"[127.0.0.1]:{port} ".encode() + key.export_public_key()
        )

        def effective_config(argv, **options):
            assert argv[1] == "-G"
            effective_host = saved_host if "-F" in argv else "127.0.0.1"
            config = f"hostname {effective_host}\nuser tester\nport {port}\n".encode()
            return subprocess.CompletedProcess(argv, 0, config, b"")

        services = create_services(tmp_path / "data")
        envs = services.environments
        envs.detect()
        if envs._local().ssh is None:
            await services.aclose()
            pytest.skip("OpenSSH client unavailable")
        monkeypatch.setattr(envs, "_ssh_config", tmp_path / "config")
        monkeypatch.setattr(environments_module, "run_quiet", effective_config)
        saved_user = "tester" if shared else None
        host = envs.create_ssh_host(
            SshHostSpec(
                name="stored", host=saved_host, port=port, user=saved_user, shared_login=shared
            )
        )
        target = f"ssh:{host.id}"
        auth = StudioAuth(port=8765)
        app = create_app(services, auth=auth, frontend_dist=None)
        base = "http://127.0.0.1:8765"
        try:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url=base, headers={"Origin": base}
            ) as client:
                assert (await client.get(auth.bootstrap_path)).status_code == 303
                response = await client.post(
                    "/api/studio/terminals", json={"environment_id": target}
                )
                terminal = response.raise_for_status().json()
                assert terminal["environment"]["shared_login"]
                assert terminal["disk_allowlist_enabled"] is False
                assert terminal["require_disk_inventory"] is False
                tid = terminal["id"]
                while "비밀번호" not in services.terminals.read_output(tid):
                    await services.terminals.wait_for_output(tid, 1)
                destination = f"tester@127.0.0.1:{port}"
                assert f"{destination} 비밀번호:" in services.terminals.read_output(tid)
                listed = (await client.get("/api/studio/terminals")).raise_for_status().json()
                current = next(item for item in listed if item["id"] == tid)
                assert current["environment"]["detail"] == destination
                route = f"/api/studio/environments/{target}/disks"
                pending = (await client.get(route)).raise_for_status().json()
                assert "SSH 터미널에서 로그인" in pending["error"]
                vm_route = "/api/studio/vms/status"
                vm_params = {"environment_id": target}
                vm_pending = (
                    (await client.get(vm_route, params=vm_params)).raise_for_status().json()
                )
                assert vm_pending["error_code"] == "ssh_login_required"
                with pytest.raises(UnavailableError) as pending_exec:
                    await services.exec.run(target, "sha256sum")
                assert pending_exec.value.code == "ssh_login_required"
                attempts = 5 if saved_host == "rig-alias" else 1
                assert current["ssh_password_attempt"] == 1 and current["ssh_password_can_save"]
                for attempt in range(1, attempts):
                    services.terminals.submit_ssh_password(
                        tid, attempt, "wrong entry", remember=True
                    )
                    while services.terminals.get(tid).ssh_password_attempt != attempt + 1:
                        assert services.terminals.get(tid).status == "running"
                        await services.terminals.wait_for_output(tid, 1)
                    with pytest.raises(ConflictError):
                        services.terminals.submit_ssh_password(tid, attempt, "stale entry")
                assert not stored_passwords
                services.terminals.submit_ssh_password(tid, attempts, PASSWORD, remember=True)
                assert "authenticated" in await services.terminals.wait_for_ssh_login(tid)
                assert services.terminals.get(tid).ssh_password_attempt is None
                with pytest.raises(ConflictError):
                    services.terminals.submit_ssh_password(tid, attempts, "late entry")
                assert "wrong entry" not in services.terminals.read_output(tid)
                assert not services.terminals.agent_state(tid).disk_allowlist_enabled
                while "prompt>" not in services.terminals.read_output(tid):
                    await services.terminals.wait_for_output(tid, 1)
                assert f"{destination}에 연결했습니다." in services.terminals.read_output(tid)
                assert (await client.get(route)).raise_for_status().json()["error"] is None
                assert (
                    await client.get(route, params={"refresh": True})
                ).raise_for_status().json()["error"] is None
                vm_status = (await client.get(vm_route, params=vm_params)).raise_for_status().json()
                assert vm_status["state"] == "stopped" and vm_status["error_code"] is None
                targets = (await client.get("/api/studio/vms/targets")).raise_for_status().json()
                vm_target = next(item for item in targets if item["id"] == target)
                created = await client.post(
                    "/api/studio/vms/machines/create",
                    json={
                        **vm_params,
                        "target_version": vm_target["target_version"],
                        "name": "fixture",
                        "iso": "guest.iso",
                        "boot": "iso",
                        "memory_mb": 1024,
                        "cpus": 2,
                        "disk_gb": 20,
                    },
                )
                assert created.raise_for_status().json()["state"] == "stopped"
                controllers = await client.get(
                    "/api/studio/vms/nvme-controllers",
                    params={**vm_params, "target_version": vm_target["target_version"]},
                )
                assert controllers.raise_for_status().json() == {"controllers": []}
                assert vm_actions == ["status", "create", "nvme_controllers"]
                (tmp_path / "source.bin").write_bytes(payload)
                result = await services.exec.run(
                    target, "sha256sum", stdin_file=(str(tmp_path), "source.bin")
                )
                assert (
                    result.exit_code == 0 and result.stdout == hashlib.sha256(payload).hexdigest()
                )
                denied = await services.exec.run(target, "mkdir /protected/test")
                assert denied.exit_code == 1 and denied.stderr == "mkdir: Permission denied\n"
                original = envs.ssh_shared_launch(target, LINUX_COMMAND)
                assert original is not None
                envs.update_ssh_host(
                    host.id,
                    SshHostSpec(
                        name="renamed",
                        host=saved_host,
                        port=port,
                        user=saved_user,
                        shared_login=shared,
                    ),
                )
                environment, reopened = await envs.user_terminal_launch(target, None)
                assert environment.label == "renamed"
                assert reopened.shared_ssh is original.shared_ssh
                assert len(connections) == 1 and authentications == ["tester"] * attempts
                assert len(stored_passwords) == 1
                assert PASSWORD not in services.terminals.read_output(tid)
                hosts = "/api/studio/ssh-hosts"
                host_list = (await client.get(hosts)).raise_for_status()
                assert host_list.json()[0]["password_saved"]
                assert PASSWORD not in host_list.text

                reopened = (
                    (await client.post("/api/studio/terminals", json={"environment_id": target}))
                    .raise_for_status()
                    .json()["id"]
                )
                assert "authenticated" in await services.terminals.wait_for_ssh_login(reopened)
                assert "비밀번호:" not in services.terminals.read_output(reopened)
                assert authentications == ["tester"] * (attempts + 1)

                agent_terminal = await services.terminals.create(target, user_launch=True)
                while services.terminals.get(agent_terminal.id).ssh_password_attempt is None:
                    await services.terminals.wait_for_output(agent_terminal.id, 1)
                assert not services.terminals.get(agent_terminal.id).ssh_password_can_save
                await services.terminals.close(agent_terminal.id)

                credential_key, secret = next(iter(stored_passwords.items()))
                stored_passwords[credential_key] = SecretStr(
                    secret.get_secret_value().replace(PASSWORD, "expired password")
                )
                expired = (
                    (await client.post("/api/studio/terminals", json={"environment_id": target}))
                    .raise_for_status()
                    .json()["id"]
                )
                while services.terminals.get(expired).ssh_password_attempt != 2:
                    await services.terminals.wait_for_output(expired, 1)
                services.terminals.submit_ssh_password(expired, 2, PASSWORD, remember=True)
                assert "authenticated" in await services.terminals.wait_for_ssh_login(expired)
                assert stored_passwords[credential_key] == secret

                assert (await client.delete(f"{hosts}/{host.id}/credential")).status_code == 204
                assert not stored_passwords
        finally:
            await services.aclose()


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
            assert await process.stdin.read() == _helper()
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
            assert (await services.vms.status(target)).error_code == "ssh_login_required"
            events = services.events.subscribe()
            opening = asyncio.create_task(
                TerminalOpenTool(scope).run(
                    TerminalOpenInput(environment_id=target), Mock(run_client_context={})
                )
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
            assert "pending" in await TerminalListTool(scope).run(
                NoInput(), Mock(run_client_context={})
            )
            with pytest.raises(ConflictError, match="로그인 중"):
                await terminals.send_agent_input(tid, "agent input\r")
            if failure == "wrong_password":
                for attempt in range(1, 6):
                    while terminals.get(tid).ssh_password_attempt != attempt:
                        assert not opening.done()
                        await terminals.wait_for_output(tid, 1)
                    await terminals.write_user_input(tid, "invalid password\r")
                assert "failed" in await opening
                assert "5회" in (terminals.get(tid).ssh_start_error or "")
                assert "invalid password" not in terminals.read_output(tid)
                assert not connections
                return
            await terminals.write_user_input(tid, PASSWORD + "\r")
            assert "authenticated" in await opening
            assert not terminals.get(tid).disk_allowlist_enabled
            assert not terminals.agent_state(tid).require_disk_inventory
            assert terminals.get(tid).controller == "none"
            assert "authenticated" in await TerminalListTool(scope).run(
                NoInput(), Mock(run_client_context={})
            )
            await terminals.send_agent_input(tid, "pwd\r")
            assert await shell_input.get() == b"pwd\r"
            assert (await services.disks.inventory(target)).error is None
            status = await services.vms.status(target)
            assert status.state == "stopped", status.message
            fail_vm = True
            assert "Python" in (await services.vms.status(target)).message
            summary = await TerminalListTool(scope).run(NoInput(), Mock(run_client_context={}))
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
            assert (await services.vms.status(target)).error_code == "ssh_login_required"
            assert (await services.disks.inventory(target, refresh=True)).error
            second = await terminals.create(target)
            while "비밀번호" not in terminals.read_output(second.id):
                await terminals.wait_for_output(second.id, 1)
            await terminals.write_user_input(second.id, PASSWORD + "\r")
            assert "authenticated" in await terminals.wait_for_ssh_login(second.id)
            assert (await services.disks.inventory(target)).error is None
            assert len(connections) == 2
            envs.update_ssh_host(host.id, spec.model_copy(update={"user": "other"}))
            assert (await services.vms.status(target)).error_code == "ssh_login_required"
            assert services.vms.last_check(target) == "failed (ssh_login_required)"
        finally:
            await services.aclose()


async def test_ssh_sudo_handoff_keeps_same_command(tmp_path, monkeypatch) -> None:
    """Local SSH transport, simulated sudo and apt. Never spawn a remote shell."""
    received = asyncio.Queue[bytes]()

    async def serve(process: asyncssh.SSHServerProcess[Any]) -> None:
        process.stdout.write(b"$ ")
        script = await process.stdin.readuntil(b"\r")
        received.put_nowait(script)
        match = re.search(rb"__SDS_%s_([0-9a-f]{8})__", script)
        assert match
        nonce = match[1]
        process.stdout.write(b"\r\n__SDS_S_" + nonce + b"__\r\n[sudo] pass")
        await process.stdout.drain()
        process.stdout.write(b"word for tester: ")
        received.put_nowait(await process.stdin.readuntil(b"\r"))
        process.stdout.write(b"\r\ninstalled\r\n__SDS_E_" + nonce + b"_0__\r\n$ ")
        await process.stdin.read()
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
            line_editor=False,
        ) as server,
        asyncio.timeout(20),
    ):
        port = server.get_port()
        (tmp_path / "known_hosts").write_bytes(
            f"[127.0.0.1]:{port} ".encode() + key.export_public_key()
        )
        services = create_services(tmp_path / "data")
        try:
            envs = services.environments
            monkeypatch.setattr(envs, "_ssh_config", tmp_path / "config")
            host = envs.create_ssh_host(
                SshHostSpec(
                    name="test", user="tester", host="127.0.0.1", port=port, shared_login=True
                )
            )
            terminals = services.terminals
            tid = (await terminals.create(f"ssh:{host.id}")).id
            while "비밀번호" not in terminals.read_output(tid):
                await terminals.wait_for_output(tid, 1)
            await terminals.write_user_input(tid, PASSWORD + "\r")
            assert "authenticated" in await terminals.wait_for_ssh_login(tid)
            result = await asyncio.wait_for(
                terminals.run_command(tid, "sudo apt install -y fio", timeout=600), 3
            )
            assert result.needs_user_input and not result.timed_out
            assert b"sudo apt install -y fio" in await received.get()
            assert terminals.get(tid).controller == "user" and terminals.get(tid).sudo_prompt
            with pytest.raises(ConflictError, match="sudo"):
                await terminals.send_agent_input(tid, "agent input\r")
            await terminals.write_user_input(tid, "test-only\r")
            assert await received.get() == b"test-only\r"
            while "installed" not in terminals.read_output(tid):
                await terminals.wait_for_output(tid, 1)
            command = terminals.get(tid).shell_command
            assert command and command.status == "completed" and command.exit_code == 0
            assert "test-only" not in terminals.read_output(tid)
        finally:
            await services.aclose()
