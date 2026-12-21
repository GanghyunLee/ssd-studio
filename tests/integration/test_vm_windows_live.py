"""Opt-in native QEMU lifecycle test. Stop other VMs on this Windows account first."""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

import pytest

from ssd_studio.errors import ConflictError
from ssd_studio.services import create_services
from ssd_studio.services.vms import VmPayload

pytestmark = pytest.mark.skipif(
    sys.platform != "win32" or os.environ.get("SSD_STUDIO_VM_WINDOWS_LIVE") != "1",
    reason="SSD_STUDIO_VM_WINDOWS_LIVE=1 requires native Windows QEMU, NTFS and WMI",
)
HOST = "powershell"


@pytest.mark.parametrize("tcg", [False, True], ids=["automatic", "tcg"])
async def test_windows_guardian(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tcg: bool):
    # The WMI process must use the very same root and QEMU as the probing client,
    # even though its own persistent environment contains neither override.
    qemu = Path(os.environ["LOCALAPPDATA"]) / "ssd-studio" / "qemu"
    monkeypatch.setenv("PATH", str(qemu) + os.pathsep + os.environ["PATH"])
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    root = tmp_path / "ssd-studio" / "vm"
    assert not root.exists()

    services = create_services(tmp_path / "client")
    machine_id = None
    try:
        vms = services.vms
        status = await vms.status(HOST)
        assert status.state == "stopped" and status.machines == [], status.message
        assert status.graphics and status.qemu_img and status.tcg, status.message
        # No guest OS needed. Exercise both device profiles and the real QMP paths.
        original = "설치, media.iso" if tcg else "boot, media.iso"

        async def chunks():
            yield bytes(2048)

        name = (await vms.upload_iso(HOST, original, 2048, chunks())).name
        assert name.isascii() and (name == original) == original.isascii()
        with pytest.raises(ConflictError):
            await vms.upload_iso(HOST, original, 2048, chunks())
        status = await vms.create_machine(
            HOST,
            {
                "name": "test",
                "guest": "windows-server-2025" if tcg else "linux",
                "memory_mb": 4096 if tcg else 512,
                "cpus": 1,
                "disk_gb": 32 if tcg else 1,
                "boot": "iso",
                "iso": name,
                "force_tcg": tcg,
            },
        )
        machine_id = status.machines[0].machine_id
        target: VmPayload = {"machine_id": machine_id}
        status = await vms.start_machine(HOST, target)
        assert status.state == "running" and status.iso == name, status.message
        assert status.accelerator == ("tcg" if tcg or not status.whpx else "whpx")
        vm_id = status.vm_id
        assert vm_id
        await services.aclose()
        services = create_services(tmp_path / "reconnected")
        vms = services.vms
        assert (await vms.status(HOST)).vm_id == vm_id
        with pytest.raises(ConflictError):
            await vms.start_machine(HOST, target)
        with pytest.raises(ConflictError):
            await vms.delete_machine(HOST, {**target, "confirmed": True})
        with pytest.raises(PermissionError):
            (root / "machines" / machine_id / "disk.qcow2").rename(root / "changed")
        async with vms.open_graphics(HOST, vm_id) as pipe:
            assert await asyncio.wait_for(pipe.stdout.readexactly(4), 8) == b"RFB "
        terminal = await vms.console(HOST, vm_id)
        assert terminal.vm_id == vm_id
        await services.terminals.close(terminal.id)
        status = await vms.power(HOST, {"action": "eject", "vm_id": vm_id})
        assert status.iso is None and status.machines[0].boot == "disk"
        assert status.machines[0].force_tcg is tcg
        await asyncio.sleep(1)
        status = await vms.delete_iso(HOST, {"name": name, "confirmed": True})
        assert not status.isos and status.state == "running"
        status = await vms.power(HOST, {"vm_id": vm_id, "action": "force", "confirmed": True})
        assert status.state == "stopped", status.message
        status = await vms.start_machine(HOST, target)
        assert status.vm_id and status.vm_id != vm_id and status.iso is None
        assert status.machine_id == machine_id
    finally:
        try:
            status = await services.vms.status(HOST)
            if machine_id and status.machine_id == machine_id and status.vm_id:
                await services.vms.power(
                    HOST, {"vm_id": status.vm_id, "action": "force", "confirmed": True}
                )
        finally:
            await services.aclose()
