from __future__ import annotations

import os
import runpy
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Requires Windows NTFS")


class Conflict(Exception):
    pass


@pytest.fixture
def storage(tmp_path, monkeypatch):
    source = Path(__file__).parents[1] / "src/ssd_studio/services/vm_win_storage.py"
    vm = runpy.run_path(str(source), init_globals={"Conflict": Conflict})
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    (tmp_path / "ssd-studio").mkdir()
    vm["enter_run_dir"]()
    try:
        yield vm
    finally:
        os.chdir(tmp_path)
        vm["_WIN_ROOT_PINS"].close()


def test_disk_and_directory_cannot_be_renamed_while_pinned(storage):
    folder = Path("../machines/guest")
    folder.mkdir()
    disk = folder / "disk.qcow2"
    disk.write_bytes(b"disk")
    with storage["checked_file"](disk, writable=True, minimum=4) as handle:
        before = storage["file_id"](handle)
        with disk.open("rb") as reopened:
            assert reopened.read() == b"disk"
            assert storage["file_id"](reopened) == before
        with pytest.raises(PermissionError):
            disk.rename(disk.with_suffix(".tmp"))
        with pytest.raises(PermissionError):
            folder.rename(folder.with_name("replaced"))
    disk.rename(disk.with_suffix(".tmp"))


def test_disk_rejects_hardlinks_and_unsafe_path_forms(storage):
    disk = Path("../machines/disk.qcow2")
    disk.write_bytes(b"disk")
    linked = disk.with_suffix(".linked")
    os.link(disk, linked)
    with pytest.raises(Conflict, match="링크"), storage["checked_file"](disk):
        pytest.fail("hard link accepted")
    for name in ("CON.txt", "NUL ", "disk.iso:secret", "trailing.iso.", "COM¹.iso"):
        assert not storage["valid_filename"](name)
    for unsafe in (r"\\localhost\C$\disk.iso", r"\\.\PhysicalDrive0", "disk.iso:stream"):
        with pytest.raises(Conflict), storage["checked_file"](Path(unsafe)):
            pytest.fail("unsafe path accepted")


def test_directory_rejects_junction(storage, tmp_path):
    target = tmp_path / "outside"
    target.mkdir()
    junction = Path("../machines/junction").absolute()
    result = subprocess.run(
        ["cmd.exe", "/d", "/c", "mklink", "/J", str(junction), str(target)],
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    try:
        with pytest.raises(Conflict, match="링크"):
            storage["check_directory"](junction)
    finally:
        junction.rmdir()


def test_private_acl_is_checked_on_directory_and_file(storage):
    folder = Path("../machines/guest")
    folder.mkdir()
    disk = folder / "disk.qcow2"
    disk.write_bytes(b"disk")
    for target in (disk, folder):
        subprocess.run(
            ["icacls.exe", str(target), "/grant", "*S-1-1-0:(R)"],
            capture_output=True,
            check=True,
        )
        with pytest.raises(Conflict, match="ACL"), storage["checked_file"](disk):
            pytest.fail("public ACL accepted")
        if target == disk:
            subprocess.run(
                ["icacls.exe", str(target), "/remove:g", "*S-1-1-0"],
                capture_output=True,
                check=True,
            )


def test_staged_publish_failure_and_atomic_json(storage):
    destination = Path("../iso/install.iso")
    with storage["staging_file"]() as tmp:
        tmp.write(b"iso")
        tmp.flush()
        os.fsync(tmp.fileno())
        tmp.close()
        os.rename(tmp.name, destination)
    with storage["checked_file"](destination) as disk:
        assert disk.read() == b"iso"
    with pytest.raises(RuntimeError, match="aborted"), storage["staging_file"]() as tmp:
        tmp.write(b"partial")
        raise RuntimeError("aborted")
    assert not Path(tmp.name).exists()
    path = Path("instance.json")
    storage["write_json"](path, {"running": False})
    storage["write_json"](path, {"running": True})
    with storage["checked_file"](path) as record:
        assert record.read() == b'{"running": true}'


def test_upload_reclaims_orphan_without_removing_active_publish(storage):
    orphan = Path("../iso") / f"{'a' * 32}.part"
    orphan.write_bytes(b"aborted")
    with storage["staging_file"]() as first:
        assert not orphan.exists()
        first.close()

        def upload():
            with storage["staging_file"]() as second:
                second.write(b"other")

        with ThreadPoolExecutor() as pool:
            pool.submit(upload).result()
        assert Path(first.name).exists()
