"""The privileged service is tested against private files and simulated kernel operations."""

import json
import runpy
import stat
import struct
import sys
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest

from ssd_studio.services import vm_host

ROOT = Path(__file__).parents[1]
BDF = "0000:03:00.0"
TOKEN = "a" * 64


@pytest.fixture
def broker(tmp_path, monkeypatch):
    with monkeypatch.context() as patch:
        patch.setitem(sys.modules, "fcntl", Mock(LOCK_EX=2, LOCK_NB=4))
        module = runpy.run_path(str(ROOT / "packaging/vfio/broker.py"))
    b = module["handle"].__globals__

    class SysPath(type(tmp_path)):
        # Windows reserves colons even in a private fake sysfs.
        def __truediv__(self, other):
            return super().__truediv__(other.replace(":", "_") if isinstance(other, str) else other)

        @property
        def name(self):
            name = super().name
            return name.replace("_", ":") if name.startswith("0000_") else name

    pci = SysPath(tmp_path) / "0000:00:01.0"
    pci.mkdir()
    (pci / "class").write_text("0x060400")
    p = pci / BDF
    group = p / "iommu_group"
    (group / "devices" / BDF).mkdir(parents=True)
    for name, value in {
        "class": "0x010802",
        "vendor": "0x1234",
        "device": "0xabcd",
        "reset": "",
        "reset_method": "flr",
        "driver_override": "(null)",
    }.items():
        (p / name).write_text(value)
    boot = tmp_path / "sys/kernel/random/boot_id"
    boot.parent.mkdir(parents=True)
    boot.write_text("fake")
    c = p / "nvme/nvme0"
    c.mkdir(parents=True)
    for name, value in {
        "model": "Lab",
        "serial": "TEST",
        "transport": "pcie",
        "subsysnqn": "nqn.lab",
        "cntlid": "7",
        "state": "live",
        "dev": "244:1",
    }.items():
        (c / name).write_text(value)
    for n in (1, 2):
        q = c / f"nvme0n{n}"
        (q / "holders").mkdir(parents=True)
        for name, value in {
            "nsid": str(n),
            "size": "128",
            "diskseq": str(n),
            "dev": f"259:{n}",
        }.items():
            (q / name).write_text(value)
    peer = tmp_path / "class/nvme/nvme0"
    peer.mkdir(parents=True)
    (peer / "subsysnqn").write_text("nqn.lab")
    dev = tmp_path / "vfio/7"
    dev.parent.mkdir()
    dev.touch()
    # Simulate the sysfs group symlink on Windows without needing link privileges.
    original = Path.resolve
    real_group = SysPath(tmp_path) / "7"
    group.rename(real_group)
    group.mkdir()
    monkeypatch.setattr(
        Path,
        "resolve",
        lambda self, *a, **kw: real_group if self == group else original(self, *a, **kw),
    )
    b["real_check_storage"] = b["check_storage"]
    b.update(
        PCI=pci,
        PROC=tmp_path,
        DEV=tmp_path,
        SYS=tmp_path,
        STATE=tmp_path,
        prerequisites=Mock(),
        driver=Mock(return_value="nvme"),
        check_storage=Mock(),
        os=SimpleNamespace(fsync=Mock(), getpid=lambda: 1),
        time=Mock(),
    )
    b["fcntl"].ioctl.return_value = struct.pack("II", 8, 1)
    policy = dict(
        uid=1000,
        devices=[
            dict(
                bdf=BDF,
                vendor="0x1234",
                device="0xabcd",
                model="Lab",
                serial="TEST",
                namespaces={"1": 65536, "2": 65536},
            )
        ],
    )
    return b, p, policy


def test_inventory_rechecks_every_namespace_and_pci(broker):
    b, p, policy = broker

    def scan():
        return b["inspect_device"](p, policy)

    row = scan()
    assert row["blocked_reason"] is None and len(row["namespaces"]) == 2
    (p / "nvme/nvme0/nvme0n2/diskseq").write_text("88")
    assert scan()["id"] != row["id"]
    ns = p / "nvme/nvme0/nvme0n2"
    part = ns / "nvme0n2p1"
    part.mkdir()
    for name, value in {"partition": "1", "dev": "259:8", "start": "1", "size": "100"}.items():
        (part / name).write_text(value)
    selected = scan()["id"]
    (part / "start").write_text("2")
    assert scan()["id"] != selected
    b["check_storage"].side_effect = ValueError("시스템 또는 마운트된 디스크입니다.")
    assert "시스템" in scan()["blocked_reason"]
    b["check_storage"].side_effect = PermissionError("permission denied")
    assert "permission" in scan()["blocked_reason"]
    (b["STATE"] / "7/devices/other").touch()
    assert "단독" in scan()["blocked_reason"]
    (p / "iommu_group").rmdir()
    assert "IOMMU" in scan()["blocked_reason"]
    b["driver"].return_value = "vfio-pci"
    assert "사전" in scan()["blocked_reason"]


def test_second_namespace_holder_blocks(broker):
    b, p, _ = broker
    c, paths, _ = b["namespaces"](p)
    (paths[1] / "holders/dm-0").touch()
    with pytest.raises(ValueError, match="LVM"):
        b["real_check_storage"](c, paths)


def test_restore_requires_exit_identity_release_and_retries(broker, monkeypatch):
    b, p, policy = broker
    row = b["inspect_device"](p, policy)
    record = dict(controller=row, vm_id=str(uuid4()), intents=["override", "unbind", "bind"])
    b["driver"].return_value = "vfio-pci"
    (p / "driver_override").write_text("vfio-pci")
    b["released"] = Mock(return_value=False)
    real_write = Path.write_text
    writes = []

    def kernel(path, value, *args, **kwargs):
        writes.append(path.name)
        if path.name == "unbind":
            b["driver"].return_value = ""
        elif path.name == "bind":
            b["driver"].return_value = "nvme"
        else:
            return real_write(path, value.strip() or "(null)")

    monkeypatch.setattr(Path, "write_text", kernel)
    with pytest.raises(ValueError, match="QEMU"):
        b["restore"](1, record)
    b["released"].return_value = True
    real_write(p / "device", "0xffff")
    with pytest.raises(ValueError, match="신원"):
        b["restore"](1, record)
    real_write(p / "device", row["device"])
    b["fcntl"].ioctl.side_effect = PermissionError("busy")
    with pytest.raises(PermissionError):
        b["restore"](1, record)
    assert not writes
    active = b["STATE"] / "active.json"
    assert json.loads(active.read_text())["step"] == "failed"
    b["fcntl"].ioctl.side_effect = None
    b["restore"](1, json.loads(active.read_text()))
    assert writes == ["unbind", "driver_override", "bind"] and not active.exists()


@pytest.mark.parametrize("failed", [False, True])
def test_lease_disconnect_launch_failure_and_exclusion(broker, failed):
    b, p, policy = broker
    row = b["inspect_device"](p, policy)
    req = dict(action="claim", machine_id=str(uuid4()), vm_id=str(uuid4()), id=row["id"])
    conn = Mock()
    conn.getsockopt.return_value = struct.pack("3i", 12, 1000, 1000)
    conn.makefile.return_value = nullcontext(SimpleNamespace(readline=lambda _: json.dumps(req)))
    conn.recv.return_value = b""
    b.update(
        inventory=lambda _: [row],
        socket=Mock(),
        bind=Mock(),
        restore=Mock(),
        pinned=lambda _: nullcontext(),
    )
    b["fcntl"].flock.side_effect = BlockingIOError()
    with pytest.raises(ValueError, match="다른 실행"):
        b["handle"](conn, 1, policy)
    b["fcntl"].flock.side_effect = None
    req["id"] = TOKEN
    with pytest.raises(ValueError, match="신원"):
        b["handle"](conn, 1, policy)
    req["id"] = row["id"]
    if failed:
        b["bind"].side_effect = OSError("launch")
        with pytest.raises(OSError):
            b["handle"](conn, 1, policy)
    else:
        b["handle"](conn, 1, policy)
        conn.recv.assert_called_once()
    b["restore"].assert_called_once()
    with pytest.raises(ValueError, match="복구"):
        b["handle"](conn, 1, policy)


@pytest.mark.parametrize(
    "settings",
    [{"guest": "linux"}, {"guest": vm_host.SERVER}, {"iso": "setup.iso"}, {"force_tcg": True}],
)
def test_direct_host_gate(monkeypatch, settings):
    config = dict(guest=vm_host.WIN10, iso=None, force_tcg=False, boot="disk", machine_id="vm")
    monkeypatch.setattr(vm_host, "machine", lambda _: config | settings)
    monkeypatch.setattr(
        vm_host,
        "probe",
        lambda: dict(accelerator="kvm", kvm=True, graphics=True, tcg=True),
        raising=False,
    )
    with pytest.raises(vm_host.Conflict, match="KVM"):
        vm_host.start("machine_start", dict(machine_id="vm", nvme_controller_id=TOKEN), {}, None)


def test_qmp_direct_prelaunch(monkeypatch):
    with monkeypatch.context() as patch:
        patch.setattr(sys, "platform", "linux")
        patch.setitem(sys.modules, "fcntl", Mock(LOCK_EX=2, LOCK_NB=4))
        host = runpy.run_path(str(ROOT / "src/ssd_studio/services/vm_linux.py"))
    item = dict(id=TOKEN, bdf=BDF, vendor="0x1234", device="0xabcd")
    record = dict(
        machine_id="vm", iso=None, accelerator="kvm", nvme_controller=item, nvme_controller_id=TOKEN
    )
    data = {
        "query-status": {"status": "prelaunch"},
        "query-fdsets": [
            {"fdset-id": n, "fds": [{"opaque": tag}]} for n, tag in [(1, "vm"), (5, TOKEN)]
        ],
        "qom-get": "/sys/bus/pci/devices/" + BDF,
        "query-pci": [
            {"devices": [{"qdev_id": "ssnvme", "id": {"vendor": 0x1234, "device": 0xABCD}}]}
        ],
        "query-block": [
            {
                "device": "",
                "inserted": {
                    "node-name": "ssdisk",
                    "file": "/dev/fdset/1",
                    "drv": "qcow2",
                    "ro": False,
                    "backing_file_depth": 0,
                },
            }
        ],
    }
    calls = []

    def command(stream, name, **args):
        calls.append(name)
        return data.get(name)

    host["mounted_iso"].__globals__.update(
        command=command, check_blocks=vm_host.check_blocks, PFLASH_FDSETS=vm_host.PFLASH_FDSETS
    )
    monkeypatch.setattr(vm_host, "command", command)
    monkeypatch.setattr(vm_host, "mounted_iso", host["mounted_iso"], raising=False)
    host["mounted_iso"].__globals__["verify_nvme_lease"] = Mock()
    vm_host.resume_physical(None, record)
    assert calls[-1] == "cont"
    for key, value in [("qom-get", "other"), ("query-pci", []), ("query-block", [])]:
        calls.clear()
        original = data[key]
        data[key] = value
        with pytest.raises(ValueError):
            vm_host.resume_physical(None, record)
        assert "cont" not in calls and calls[-1] == "quit"
        data[key] = original


def test_nvme_bound_and_restored_on_qemu_exit(broker, monkeypatch):
    b, p, policy = broker
    row = b["inspect_device"](p, policy)
    record = dict(controller=row, vm_id=str(uuid4()))
    b["os"] = SimpleNamespace(
        O_RDONLY=0,
        O_EXCL=2,
        O_NOFOLLOW=4,
        open=Mock(side_effect=[1, 2]),
        fsync=Mock(),
        close=Mock(),
        major=lambda _: 259,
        minor=lambda fd: fd,
        fstat=lambda fd: SimpleNamespace(st_mode=stat.S_IFBLK, st_rdev=fd),
    )
    b["fcntl"].ioctl.side_effect = [
        struct.pack("Q", 1),
        struct.pack("Q", 2),
        struct.pack("II", 8, 1),
    ]
    b["released"] = Mock(return_value=True)
    monkeypatch.setattr(Path, "is_char_device", lambda self: self.name == "7")
    real_write = Path.write_text
    steps = []

    def kernel(path, value):
        step = json.loads((b["STATE"] / "active.json").read_text())["step"]
        steps.append(step)
        if path.name == "unbind":
            b["driver"].return_value = ""
        elif path.name == "bind":
            b["driver"].return_value = path.parent.name
        else:
            return real_write(path, value.strip() or "(null)")

    monkeypatch.setattr(Path, "write_text", kernel)
    b["bind"](1, record)
    assert b["driver"](p) == "vfio-pci" and record["step"] == "leased"
    b["restore"](1, record)
    assert b["driver"](p) == "nvme" and not (b["STATE"] / "active.json").exists()
    assert steps == ["override", "unbind", "bind", "release", "clear", "reattach"]


def test_stale_vm_cannot_control_recovery():
    with pytest.raises(vm_host.Conflict, match=r"변경|바뀌"):
        vm_host.operate(
            "power", dict(vm_id="old", action="shutdown"), {Path("vm-new"): dict(vm_id="new")}, None
        )


def test_windows_bundle_does_not_shadow_adapter():
    from ssd_studio.services.vms import _windows_sources

    scope = {}
    exec(_windows_sources(), scope)
    windows = scope["WINDOWS"]
    exec(scope["COMMON"], scope)
    assert scope["WINDOWS"] == windows
    compile(windows, "vm_windows.py", "exec")


def test_shared_subsystem_requires_every_controller(broker):
    b, p, policy = broker
    row = b["inspect_device"](p, policy)
    peer = b["SYS"] / "class/nvme/nvme8"
    peer.mkdir()
    (peer / "subsysnqn").write_text("nqn.lab")
    with pytest.raises(ValueError, match="서브시스템"):
        b["check_subsystems"]([row])
    b["check_subsystems"]([row, dict(row, controller="/dev/nvme8")])


@pytest.mark.parametrize("failure", ["bind", "restore", None])
def test_multi_controller_lease_and_rollback(broker, failure):
    b, p, policy = broker
    row = b["inspect_device"](p, policy)
    peer = b["SYS"] / "class/nvme/nvme8"
    peer.mkdir()
    (peer / "subsysnqn").write_text("nqn.lab")
    rows = [
        row,
        dict(row, id=TOKEN, controller="/dev/nvme8", bdf="0000:04:00.0", group="8", cntlid=8),
    ]
    req = dict(
        action="claim", machine_id=str(uuid4()), vm_id=str(uuid4()), ids=[r["id"] for r in rows]
    )
    conn = Mock()
    conn.getsockopt.return_value = struct.pack("3i", 12, 1000, 1000)
    conn.makefile.return_value = nullcontext(SimpleNamespace(readline=lambda _: json.dumps(req)))
    conn.recv.return_value = b""
    events = []
    active = b["STATE"] / "active.json"

    def bind(lock, record):
        device = b["current_device"](record)
        device["intents"] = ["override"]
        events.append(("bind", record["index"]))
        b["journal"](lock, record, "override")
        assert len(json.loads(active.read_text())["devices"]) == 2
        if failure == "bind" and record["index"] == 1:
            raise OSError("bind")

    def restore_one(lock, record):
        events.append(("restore", record["index"]))
        if failure == "restore" and record["index"] == 1:
            raise OSError("restore")

    b.update(
        inventory=lambda _: rows,
        inspect_device=Mock(side_effect=rows),
        socket=Mock(),
        pinned=lambda _: nullcontext(),
        bind=bind,
        restore_device=restore_one,
        released=lambda _: True,
    )
    if failure:
        with pytest.raises((ValueError, OSError), match=failure):
            b["handle"](conn, 1, policy)
    else:
        b["handle"](conn, 1, policy)
    assert events == [("bind", 0), ("bind", 1), ("restore", 1), ("restore", 0)]
    if failure == "bind":
        conn.sendall.assert_not_called()
    else:
        assert json.loads(conn.sendall.call_args.args[0])["controllers"] == rows
    if failure == "restore":
        record = json.loads(active.read_text())
        assert record["step"] == "failed" and record["devices"][0]["restored"]
        failure = None
        b["restore"](1, record)
        assert events[4:] == [("restore", 1)]
    assert not active.exists()
