"""Opt-in native QEMU lifecycle test."""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

import pytest

from ssd_studio.errors import ConflictError
from ssd_studio.services import create_services
from ssd_studio.services.vm_models import VmPayload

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


async def test_two_guardians(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    qemu = Path(os.environ["LOCALAPPDATA"]) / "ssd-studio" / "qemu"
    monkeypatch.setenv("PATH", str(qemu) + os.pathsep + os.environ["PATH"])
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    services = create_services(tmp_path / "client")
    vms = services.vms

    async def chunks():
        yield bytes(2048)

    async def force(vm_id):
        return await vms.power(HOST, {"action": "force", "vm_id": vm_id, "confirmed": True})

    try:
        name = (await vms.upload_iso(HOST, "multi.iso", 2048, chunks())).name
        status = await vms.status(HOST)
        for label in ("A", "B"):
            status = await vms.create_machine(
                HOST,
                {
                    "name": label,
                    "memory_mb": 256,
                    "disk_gb": 1,
                    "cpus": 1,
                    "iso": name,
                    "boot": "iso",
                    "force_tcg": True,
                },
            )
        a: VmPayload = {"machine_id": status.machines[0].machine_id}
        b: VmPayload = {"machine_id": status.machines[1].machine_id}
        old = (await vms.start_machine(HOST, a)).started_vm_id
        both = await vms.start_machine(HOST, b)
        other = both.started_vm_id
        assert old and other and other != old and both.vm_id is None, both
        assert {r.vm_id for r in both.instances} == {old, other}
        with pytest.raises(ConflictError):
            await vms.start_machine(HOST, a)
        with pytest.raises(ConflictError):
            await vms.delete_iso(HOST, {"name": name, "confirmed": True})
        with pytest.raises(ConflictError):
            await vms.delete_machine(HOST, {**a, "confirmed": True})
        async with vms.open_graphics(HOST, other) as pipe:
            assert await asyncio.wait_for(pipe.stdout.readexactly(4), 8) == b"RFB "
            await vms.power(HOST, {"action": "reset", "vm_id": old, "confirmed": True})
            assert (await force(old)).vm_id == other
            restarted = (await vms.start_machine(HOST, a)).started_vm_id
            assert restarted and restarted != old
            with pytest.raises(ConflictError):
                await force(old)
            await force(restarted)
            status = await vms.delete_machine(HOST, {**a, "confirmed": True})
            assert status.vm_id == other and status.iso == name and len(status.machines) == 1
            assert await pipe.stdout.readexactly(8) == b"003.008\n"
            await pipe.write(b"RFB 003.008\n")
            assert await asyncio.wait_for(pipe.stdout.readexactly(2), 5) == b"\x01\x01"
    finally:
        try:
            for run in (await vms.status(HOST)).instances:
                if run.vm_id:
                    await force(run.vm_id)
        finally:
            await services.aclose()
