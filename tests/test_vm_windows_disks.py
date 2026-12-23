from __future__ import annotations

import io
import json
import runpy
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Requires Windows adapter")


class Conflict(Exception):
    pass


@pytest.fixture
def adapter():
    source = Path(__file__).parents[1] / "src/ssd_studio/services/vm_windows.py"
    module = runpy.run_path(str(source), init_globals={"Conflict": Conflict})
    return module["physical_disks"].__globals__


def _disk(number, **changes):
    row = {
        "Number": number,
        "Path": f"interface-{number}",
        "UniqueId": f"identifier-{number}",
        "Size": 1024,
        "Bus": "NVMe",
        "Sector": 512,
        "Boot": False,
        "System": False,
        "FirmwareBoot": False,
        "Clustered": False,
        "Offline": True,
        "ReadOnly": False,
        "FriendlyName": "Example SSD",
        "Serial": " test-serial ",
    }
    return row | changes


def _simulate_query(monkeypatch, rows):
    completed = subprocess.CompletedProcess([], 0, stdout=json.dumps(rows).encode())
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: completed)


def test_reports_candidate_and_blocks_system_online_and_uncertain_disks(adapter, monkeypatch):
    _simulate_query(
        monkeypatch,
        [
            _disk(0, System=True),
            _disk(1, Boot=True),
            _disk(2, FirmwareBoot=True),
            _disk(3, Offline=False),
            _disk(4, System=None),
            _disk(5, Sector=4096),
            _disk(6, Bus="File Backed Virtual"),
            _disk(7, ReadOnly=True),
            _disk(8, Clustered=True),
            _disk(9, UniqueId=""),
            _disk(10, Size=None),
            _disk(11, Path="duplicate"),
            _disk(12, Path="duplicate"),
            _disk(13),
        ],
    )
    disks = adapter["physical_disks"]()

    assert all(disk["blocked_reason"] for disk in disks[:-1])
    assert disks[10]["size"] == 0
    assert len({disk["id"] for disk in disks}) == 14
    assert all(len(disk["id"]) == 64 for disk in disks)
    assert disks[-1] == {
        "id": disks[-1]["id"],
        "path": r"\\.\PhysicalDrive13",
        "model": "Example SSD",
        "serial": "test-serial",
        "size": 1024,
        "blocked_reason": None,
    }


def test_number_reuse_changes_identity_and_duplicate_numbers_are_blocked(adapter, monkeypatch):
    _simulate_query(monkeypatch, [_disk(5)])
    (original,) = adapter["physical_disks"]()
    _simulate_query(monkeypatch, [_disk(5, UniqueId="replacement")])
    (replacement,) = adapter["physical_disks"]()
    assert original["path"] == replacement["path"]
    assert original["id"] != replacement["id"]
    _simulate_query(monkeypatch, [_disk(5), _disk(5, UniqueId="duplicate")])
    (duplicate,) = adapter["physical_disks"]()
    assert duplicate["blocked_reason"]


def test_invalid_inventory_aborts_instead_of_selecting_partial_data(adapter, monkeypatch):
    _simulate_query(monkeypatch, [_disk(5), None])
    with pytest.raises(ValueError, match="올바른 디스크 목록"):
        adapter["physical_disks"]()


def test_missing_system_disk_or_duplicate_unique_id_fails_closed(adapter, monkeypatch):
    _simulate_query(monkeypatch, [_disk(0, Boot=True), _disk(1)])
    assert adapter["physical_disks"]()[1]["blocked_reason"]
    _simulate_query(
        monkeypatch, [_disk(0, Boot=True, System=True), _disk(1, UniqueId="identifier-0")]
    )
    assert adapter["physical_disks"]()[1]["blocked_reason"]


@pytest.mark.parametrize("fake_output", ["", "[pscustomobject]@{Number=5; Size=1024}"])
def test_powershell_inventory_handles_empty_or_single_disk(adapter, monkeypatch, fake_output):
    query = adapter["_DISK_QUERY"]
    assert "Get-Disk |" in query
    mock_script = f"function Get-SsdStudioTestDisk {{ {fake_output} }}\n"
    mock_script += query.replace("Get-Disk |", "Get-SsdStudioTestDisk |")
    monkeypatch.setitem(adapter, "_DISK_QUERY", mock_script)
    disks = adapter["physical_disks"]()

    if fake_output:
        (disk,) = disks
        assert disk["path"] == r"\\.\PhysicalDrive5"
        assert disk["size"] == 1024
        assert disk["blocked_reason"]
    else:
        assert disks == []


def test_guardian_resumes_physical_guest_before_publishing_record(adapter, monkeypatch, tmp_path):
    instance = tmp_path / "instance.json"
    disk = {"id": "f" * 64, "path": r"\\.\PhysicalDrive6"}
    config = {"inode": [1, 2], "iso": None, "memory_mb": 2048, "cpus": 2}
    calls = []

    class FakeQemu:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def wait(self):
            return 0

    def start_qemu(args, **kwargs):
        assert args[-2:] == ["-S", disk["path"]]
        calls.append("start")
        return FakeQemu()

    def resume(proc, record, log, folder):
        assert not instance.exists()
        assert record["physical_disk"] == disk
        assert record["physical_filename"] == disk["path"]
        calls.append("resume")

    def publish(path, record):
        path.write_text(json.dumps(record), encoding="utf-8")
        calls.append("publish")

    mocks = {
        "_attach_job": lambda: None,
        "_disk_path": lambda _: tmp_path / "disk.qcow2",
        "_resume_guarded": resume,
        "_channels": lambda _: [],
        "BASE": [],
        "QEMU": "qemu.exe",
        "RECORD": instance,
        "check_qcow": lambda *args: None,
        "checked_file": lambda *args, **kwargs: io.BytesIO(),
        "disk_options": lambda *args: [],
        "guest_options": lambda *args: [],
        "machine": lambda _: config,
        "physical_options": lambda config, path, i: ["-S", path],
        "resolve_physical_disks": lambda _: [disk],
        "runtime_file": lambda _: io.BytesIO(),
        "write_json": publish,
    }
    for name, fake in mocks.items():
        monkeypatch.setitem(adapter, name, fake)
    monkeypatch.setattr(subprocess, "Popen", start_qemu)

    adapter["_run_guarded"](
        {
            "machine_id": "test-machine",
            "vm_id": "test-instance",
            "accelerator": "tcg",
            "disk_id": config["inode"],
            "iso": None,
            "physical_disk_id": disk["id"],
        },
        tmp_path,
    )

    assert calls == ["start", "resume", "publish"]
    assert "physical_disk_id" not in json.loads(instance.read_text(encoding="utf-8"))
