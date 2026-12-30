"""Opt-in Windows QEMU with a loopback SSH transport and temporary VM storage."""

from __future__ import annotations

import asyncio
import os
import sys
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from ssd_studio.errors import ConflictError
from ssd_studio.services import vms as vm_module

if TYPE_CHECKING:
    from asyncssh import SSHServerProcess
    from conftest import RemoteSession, SshStudio

    from ssd_studio.services.vm_models import VmPayload

pytestmark = pytest.mark.skipif(
    sys.platform != "win32" or os.environ.get("SSD_STUDIO_VM_WINDOWS_LIVE") != "1",
    reason="SSD_STUDIO_VM_WINDOWS_LIVE=1 requires native Windows QEMU, NTFS and WMI",
)


@pytest.mark.parametrize("remote_family", ["cmd", "powershell"], indirect=True)
async def test_windows_vm_recovers_after_loopback_ssh_restart(
    studio: SshStudio, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    python = Path(sys.executable).parent
    qemu = Path(os.environ["LOCALAPPDATA"]) / "ssd-studio" / "qemu"
    monkeypatch.setenv("PATH", os.pathsep.join((str(python), str(qemu), os.environ["PATH"])))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    root = tmp_path / "ssd-studio" / "vm"
    assert not root.exists()

    services = studio.services
    server = studio.server
    vms = services.vms
    local = "powershell"
    environment_id = studio.environment_id
    config = studio.client_dir / "ssh_config"
    original_launch = services.environments.windows_vm_launch

    def isolate_launch(environment_id: str, bootstrap: str, prefix: bytes):
        env, spec = original_launch(environment_id, bootstrap, prefix)
        if environment_id.startswith("ssh:"):
            spec = replace(spec, argv=[spec.argv[0], "-F", str(config), *spec.argv[1:]])
        return env, spec

    monkeypatch.setattr(services.environments, "windows_vm_launch", isolate_launch)

    # Compare the entire prefix as it contains the helper source and request.
    allowed: dict[bytes, str] = {}
    original_run = server._run

    async def restricted_run(process: SSHServerProcess[bytes], session: RemoteSession) -> None:
        if session.term_type or session.username != studio.host.user or not allowed:
            process.exit(1)
            return
        limit = len(next(iter(allowed)))
        try:
            frame = await asyncio.wait_for(process.stdin.readexactly(limit), 8)
        except (TimeoutError, asyncio.IncompleteReadError):
            process.exit(1)
            return
        if frame not in allowed or allowed[frame] != session.command:
            process.exit(1)
            return
        process.data_received(frame, None)
        await original_run(process, session)

    monkeypatch.setattr(server, "_run", restricted_run)

    def version_for(target: str) -> str | None:
        return next(item.target_version for item in vms.targets() if item.id == target)

    def allow(action: str, value: str | VmPayload) -> None:
        _, spec = vms._launch(environment_id, action, value, version_for(environment_id))
        allowed[spec.stdin_prefix] = spec.argv[-1]

    async def iso_bytes():
        yield bytes(2048)

    machine_id = None
    name = None
    try:
        status = await vms.status(local)
        assert status.state == "stopped" and not status.machines, status.message
        assert status.graphics and status.qemu_img and status.tcg, status.message
        name = (await vms.upload_iso(local, "test.iso", 2048, iso_bytes())).name
        status = await vms.create_machine(
            local,
            {"name": "test", "iso": name, "boot": "iso", "memory_mb": 512, "cpus": 1, "disk_gb": 1},
        )
        machine_id = status.machines[0].machine_id
        version = version_for(environment_id)
        # Only the test's new file can be opened. Windows host_device accepts a file
        # as a backing store, exercising the same QEMU, guardian and SSH control path.
        data = root / "run" / "test-data.raw"
        data.write_bytes(bytes(2**20))
        disk = {
            "path": data.name,
            "id": "a" * 64,
            "size": data.stat().st_size,
            "model": "Temporary test data",
            "serial": "test",
        }
        mock_inventory = f"\ndef physical_disks(): return [{disk!r}]\n".encode()
        source = vm_module._windows_sources() + f"WINDOWS += {mock_inventory!r}; "
        monkeypatch.setattr(vm_module, "_windows_sources", lambda: source)
        allow("physical_disks", "")
        selection = (await vms.physical_disks(environment_id, version)).disks[0]
        assert selection.path == data.name
        allow("status", "")
        request: VmPayload = {
            "machine_id": machine_id,
            "physical_disk_id": selection.id,
            "confirmed": True,
        }
        allow("machine_start", request)
        status = await vms.start_machine(environment_id, request, version)
        assert status.state == "running" and status.vm_id, status.message
        assert status.physical_disk == selection
        vm_id = status.vm_id
        # The same account is accessible via both SSH and the local launcher.
        with pytest.raises(ConflictError, match="실행 중"):
            await vms.start_machine(local, {"machine_id": machine_id})
        saved = await vms.create_machine(
            local,
            {
                "name": "other",
                "iso": name,
                "boot": "iso",
                "memory_mb": 256,
                "cpus": 1,
                "disk_gb": 1,
            },
        )
        other = next(m.machine_id for m in saved.machines if m.machine_id != machine_id)
        with pytest.raises(ConflictError, match="실제 디스크"):
            await vms.start_machine(local, {**request, "machine_id": other})
        await vms.delete_machine(local, {"machine_id": other, "confirmed": True})
        allow("graphics", vm_id)

        async with vms.open_graphics(environment_id, vm_id, version) as pipe:
            assert await asyncio.wait_for(pipe.stdout.readexactly(12), 8) == b"RFB 003.008\n"
            await server.aclose()
            assert await asyncio.wait_for(pipe.stdout.read(1), 8) == b""
        assert (await vms.status(environment_id)).state == "unknown"

        await server.start()
        (studio.client_dir / "known_hosts").write_text(server.known_hosts_line, encoding="utf-8")
        environment_id = studio.add_host(port=server.port, name="restarted")
        version = version_for(environment_id)
        recovered = await vms.status(environment_id)
        assert recovered.state == "running" and recovered.vm_id == vm_id, recovered.message
        assert recovered.machine_id == machine_id and recovered.iso == name
        assert recovered.physical_disk == selection
        assert recovered.accelerator == status.accelerator
        async with vms.open_graphics(environment_id, vm_id, version) as pipe:
            assert await asyncio.wait_for(pipe.stdout.readexactly(12), 8) == b"RFB 003.008\n"
    finally:
        if machine_id:
            status = await vms.status(local)
            if status.machine_id == machine_id and status.vm_id:
                status = await vms.power(
                    local, {"vm_id": status.vm_id, "action": "force", "confirmed": True}
                )
            assert status.state == "stopped", status.message
            assert status.physical_disk is None
            status = await vms.delete_machine(local, {"machine_id": machine_id, "confirmed": True})
            assert all(machine.machine_id != machine_id for machine in status.machines)
        if name:
            status = await vms.delete_iso(local, {"name": name, "confirmed": True})
            assert name not in status.isos
