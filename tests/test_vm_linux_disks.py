"""Linux VM disk checks against mocked device nodes and kernel metadata."""

from __future__ import annotations

import errno
import json
import os
import runpy
import stat
import subprocess
import sys
from contextlib import ExitStack, nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, call

import pytest

from ssd_studio.services.vm_host import PFLASH_FDSETS


class Conflict(Exception):
    pass


@pytest.fixture
def host(tmp_path, monkeypatch):
    source = Path(__file__).parents[1] / "src/ssd_studio/services/vm_linux.py"
    fcntl = SimpleNamespace(ioctl=Mock(return_value=(2).to_bytes(8, sys.byteorder)))
    with monkeypatch.context() as patch:
        patch.setattr(sys, "platform", "linux")
        patch.setitem(sys.modules, "fcntl", fcntl)
        adapter = runpy.run_path(
            str(source), init_globals={"Conflict": Conflict, "PFLASH_FDSETS": PFLASH_FDSETS}
        )
    vm = adapter["physical_disks"].__globals__
    devices = tmp_path / "dev"
    sys_devices = tmp_path / "sys" / "devices"
    sys_devices.mkdir(parents=True)
    proc = tmp_path / "proc"
    proc.mkdir()
    partition_rows = {}

    class BlockNumbers:
        def __truediv__(self, number):
            return SimpleNamespace(exists=lambda: number in nodes_by_number)

    os_mock = SimpleNamespace(
        major=lambda number: number >> 8,
        minor=lambda number: number & 255,
        access=lambda *_: True,
        getpid=lambda: 100,
        O_PATH=0x200000,
        O_NOFOLLOW=0x20000,
        O_RDWR=os.O_RDWR,
        O_EXCL=os.O_EXCL,
        R_OK=os.R_OK,
        W_OK=os.W_OK,
        open=Mock(side_effect=[10, 11]),
        fstat=Mock(),
        close=Mock(),
    )
    vm.update(
        _BOOT_ID=tmp_path / "boot-id",
        _MOUNTS=tmp_path / "mountinfo",
        _SWAPS=tmp_path / "swaps",
        _FSTAB=tmp_path / "fstab",
        _PROC=proc,
        _BLOCK_CLASS=sys_devices,
        _NVME_CLASS=tmp_path / "sys/class/nvme",
        _BLOCK_NUMBERS=BlockNumbers(),
        _SYS_DEVICES=sys_devices,
        _UDEV=tmp_path / "missing-udev",
        _DEVICES=devices,
        os=os_mock,
        subprocess=SimpleNamespace(
            SubprocessError=subprocess.SubprocessError,
            check_output=Mock(
                side_effect=lambda *_, **__: json.dumps(
                    {"blockdevices": list(partition_rows.values())}
                ).encode()
            ),
        ),
    )
    vm["_BOOT_ID"].write_text("16a3ead2-4053-4eb8-95c4-576b8afc0200\n")
    vm["_MOUNTS"].write_text("6 1 8:1 / / rw - ext4 none rw\n")
    vm["_SWAPS"].write_text("Filename\tType\tSize\tUsed\tPriority\n")
    nodes = {}
    nodes_by_number = set()
    original_stat = Path.stat

    def device_stat(path, *, follow_symlinks=True):
        if path in nodes:
            return nodes[path]
        if path.parent == devices:
            raise FileNotFoundError(path)
        return original_stat(path, follow_symlinks=follow_symlinks)

    monkeypatch.setattr(Path, "stat", device_stat)

    def add_disk(name, minor, *, partition=False, sector=512):
        location = sys_devices / name
        (location / "holders").mkdir(parents=True)
        (location / "queue").mkdir()
        kind = "partition" if partition else "disk"
        (location / "uevent").write_text(f"DEVTYPE={kind}\nDEVNAME={location.name}\n")
        number = f"8:{minor}"
        nodes_by_number.add(number)
        partition_rows[number] = {
            "maj:min": number,
            "type": "part" if partition else "disk",
            "parttype": "0x83" if partition else None,
            "partflags": None,
        }
        (location / "dev").write_text(number)
        (location / "size").write_text("100")
        (location / "diskseq").write_text("2")
        (location / "queue" / "logical_block_size").write_text(str(sector))
        (location / "ro").write_text("0")
        if partition:
            (location / "partition").write_text("1")
        node = SimpleNamespace(
            st_mode=stat.S_IFBLK, st_rdev=8 * 256 + minor, st_dev=1, st_ino=minor
        )
        nodes[devices / location.name] = node
        return location, node

    def mock_open_device(pid, node):
        folder = proc / str(pid) / "fd"
        folder.mkdir(parents=True)
        descriptor = folder / "3"
        descriptor.touch()
        nodes[descriptor] = node

    vm["mock_open_device"] = mock_open_device
    vm["partition_rows"] = partition_rows
    add_disk("sda", 0)
    add_disk("sda/sda1", 1, partition=True)
    return vm, add_disk


def test_freeze_dry_requires_extended_qemu_before_launch(host, monkeypatch):
    vm, _ = host
    monkeypatch.setitem(vm, "_profile_qemu", lambda: "qemu-test")
    result = SimpleNamespace(returncode=0, stdout=b"ssd-profile=<str>")
    monkeypatch.setitem(vm, "subprocess", SimpleNamespace(run=Mock(return_value=result)))
    assert not vm["_supports_profiles"]()
    result.stdout += b"\nssd-profile-v2-1m=<bool>"
    assert not vm["_supports_profiles"]()
    result.stdout += b"\nssd-profile-v3=<bool>"
    assert vm["_supports_profiles"]()
    result.returncode = 1
    assert not vm["_supports_profiles"]()


def test_inventory_blocks_system_mounts_swaps_holders_and_bad_geometry(host):
    vm, add = host
    add("sdb", 16)
    add("sdc", 32)
    active, _ = add("sdd", 48)
    add("sde", 64, sector=4096)
    add("sdf", 80)
    add("sdf/sdf1", 81, partition=True)
    (active / "holders" / "dm-0").touch()
    vm["_MOUNTS"].write_text("6 1 8:1 / / rw - ext4 none rw\n7 1 8:16 / /data rw - ext4 none rw\n")
    vm["_SWAPS"].write_text(
        f"Filename Type Size Used Priority\n{vm['_DEVICES'] / 'sdc'} partition 1 0 -2\n"
    )
    vm["_UDEV"] = MagicMock()
    vm["_UDEV"].__truediv__.return_value.read_text.return_value = "E:ID_SERIAL_SHORT=SERIAL-TEST\n"

    found = {Path(disk["path"]).name: disk for disk in vm["physical_disks"]()}
    assert "시스템" in found["sda"]["blocked_reason"]
    assert "마운트" in found["sdb"]["blocked_reason"]
    assert "스왑" in found["sdc"]["blocked_reason"]
    assert "하위" in found["sdd"]["blocked_reason"]
    assert "512" in found["sde"]["blocked_reason"]
    assert "blocked_reason" not in found["sdf"]
    assert found["sdf"]["serial"] == "SERIAL-TEST"
    assert found["sdf"]["size"] == 51_200
    assert len(found["sdf"]["id"]) == 64


def test_inventory_uses_block_source_for_btrfs_and_rejects_unknown_boot_disk(host):
    vm, add = host
    add("sdb", 16)
    vm["_UDEV"] = vm["_BOOT_ID"].parent / "missing-udev"
    root = vm["_DEVICES"] / "sda1"
    vm["_MOUNTS"].write_text(f"6 1 0:99 / / rw - btrfs {root} rw\n")
    listed = vm["physical_disks"]()
    assert "시스템" in listed[0]["blocked_reason"]
    assert "blocked_reason" not in listed[1]

    with vm["_MOUNTS"].open("a") as mounts:
        mounts.write("7 1 0:7 / /boot/efi rw - overlay none rw\n")
    assert all("확인" in disk["blocked_reason"] for disk in vm["physical_disks"]())


def test_controller_without_namespaces_is_display_only(host, monkeypatch):
    from ssd_studio.services import vm_host

    vm, _ = host
    controller = vm["_NVME_CLASS"] / "nvme4"
    controller.mkdir(parents=True)
    (controller / "model").write_text("Lab SSD\n")
    (controller / "serial").write_text("SN4\n")
    (controller.parent / "nvme4n1").mkdir()
    vm["_BLOCK_CLASS"] = controller.parent.parent / "block"
    vm["_BLOCK_CLASS"].mkdir()
    monkeypatch.setattr(vm_host, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(
        vm_host, "os", SimpleNamespace(uname=lambda: SimpleNamespace(release="6.8"))
    )
    for name in ("physical_disks", "unmapped_controllers"):
        monkeypatch.setattr(vm_host, name, vm[name], raising=False)
    inventory = vm_host.control("physical_disks", "")
    assert inventory is not None
    assert inventory["disks"] == []
    (item,) = inventory["unmapped_controllers"]
    assert item["path"] == str(vm["_DEVICES"] / "nvme4")
    assert item["model"] == "Lab SSD" and item["serial"] == "SN4"
    assert "네임스페이스가 없어" in item["blocked_reason"]
    assert "id" not in item

    (controller / "nvme0c4n1").mkdir()
    (unresolved,) = vm["unmapped_controllers"]([])
    assert "확인할 수 없" in unresolved["blocked_reason"]
    assert vm["unmapped_controllers"]([{"controllers": [{"path": item["path"]}]}]) == []


def test_only_multipath_whole_nvme_qualifies_under_virtual_sysfs(host):
    vm, add = host
    namespace, _ = add("virtual/nvme-subsystem/nvme-subsys0/nvme0n1", 16)
    (namespace.parent / "nvme7/nvme0c7n1").mkdir(parents=True)
    (namespace.parent / "subsysnqn").write_text("nqn.lab")
    (namespace / "nsid").write_text("1")
    loop, _ = add("virtual/block/loop0", 32)
    assert vm["_disk_snapshot"](loop, {}, {}, "boot-id", None) is None
    disk, _ = vm["_disk_snapshot"](namespace, {}, {}, "boot-id", None)
    assert Path(disk["path"]).name == "nvme0n1"
    assert "blocked_reason" not in disk
    assert [Path(p).name for p in disk["owners"]] == ["nvme7"]
    (namespace.parent / "nvme9/nvme0c9n1").mkdir(parents=True)
    shared, _ = vm["_disk_snapshot"](namespace, {}, {}, "boot-id", None)
    assert [Path(p).name for p in shared["owners"]] == ["nvme7", "nvme9"]
    vm["_BLOCK_CLASS"] = namespace.parent
    (disk,) = vm["physical_disks"]()
    assert "blocked_reason" not in disk
    assert [Path(c["path"]).name for c in disk["controllers"]] == ["nvme7", "nvme9"]


@pytest.mark.parametrize(
    ("partition_type", "flags", "blocked"),
    [
        ("C12A7328-F81F-11D2-BA4B-00A0C93EC93B", None, True),
        ("21686148-6449-6e6f-744e-656564454649", None, True),
        ("bc13c2ff-59e6-4262-a352-b275fd6f7172", None, True),
        ("0xea", None, True),
        ("0xef", None, True),
        ("0x83", "0x80", True),
        ("0x83", None, False),
        (None, None, True),
    ],
)
def test_unmounted_boot_partitions_block_whole_disk(host, partition_type, flags, blocked):
    vm, add = host
    add("sdb", 16)
    add("sdb/sdb1", 17, partition=True)
    vm["partition_rows"]["8:17"].update(parttype=partition_type, partflags=flags)
    disk = vm["physical_disks"]()[1]
    assert ("blocked_reason" in disk) is blocked
    if blocked:
        assert "부팅 파티션" in disk["blocked_reason"]


def test_unmounted_fstab_boot_entry_blocks_its_disk_and_fails_closed_if_unresolved(host):
    vm, add = host
    add("sdb", 16)
    add("sdb/sdb1", 17, partition=True)
    add("sdc", 32)
    vm["partition_rows"]["8:17"]["partlabel"] = "Test boot"
    vm["_FSTAB"].write_text(r'PARTLABEL="Test\040boot" /boot/ ext4 noauto 0 2' + "\n")
    _, boot, data = vm["physical_disks"]()
    assert "fstab" in boot["blocked_reason"]
    assert "blocked_reason" not in data

    vm["partition_rows"]["8:17"]["partlabel"] = "Different"
    assert all("확인" in disk["blocked_reason"] for disk in vm["physical_disks"]())


def test_hardware_auxiliary_disks_cannot_be_selected(host):
    vm, add = host
    add("mmcblk0boot0", 16)
    add("nvme0c1n1", 32)
    hidden, _ = add("sdb", 48)
    (hidden / "hidden").write_text("1")
    found = {Path(disk["path"]).name: disk for disk in vm["physical_disks"]()}
    assert all(
        "보조" in found[name]["blocked_reason"] for name in ("mmcblk0boot0", "nvme0c1n1", "sdb")
    )


def test_other_process_block_device_fds_are_excluded(host):
    vm, add = host
    add("sdb", 16)
    _, busy_partition = add("sdb/sdb1", 17, partition=True)
    _, own_disk = add("sdc", 32)
    vm["mock_open_device"](200, busy_partition)
    vm["mock_open_device"](100, own_disk)
    _, busy, available = vm["physical_disks"]()
    assert "프로세스" in busy["blocked_reason"]
    assert "blocked_reason" not in available


@pytest.mark.parametrize("failure", [None, "busy", "changed_diskseq"])
def test_claim_pins_only_exclusive_matching_kernel_disk(host, failure):
    vm, add = host
    vm["_UDEV"] = vm["_BOOT_ID"].parent / "missing-udev"
    _, node = add("sdb", 16)
    disk = vm["physical_disks"]()[1]
    system_calls = vm["os"]
    system_calls.fstat.return_value = node
    if failure == "busy":
        system_calls.open.side_effect = [10, OSError(errno.EBUSY, "busy")]
    if failure == "changed_diskseq":
        vm["fcntl"].ioctl.return_value = (3).to_bytes(8, sys.byteorder)

    if failure:
        with pytest.raises(Conflict, match="배타적으로"), vm["_claim_physical"](disk):
            pytest.fail("unverified disk was passed to QEMU")
    else:
        with vm["_claim_physical"](disk) as fd:
            assert fd == 11
            system_calls.close.assert_not_called()
    assert system_calls.open.call_args_list == [
        call(Path(disk["path"]), system_calls.O_PATH | system_calls.O_NOFOLLOW),
        call("/proc/self/fd/10", system_calls.O_RDWR | system_calls.O_EXCL),
    ]
    assert system_calls.close.call_args_list == (
        [call(10)] if failure == "busy" else [call(11), call(10)]
    )


def test_running_disk_requires_matching_fdset_and_record(host):
    vm, _ = host
    disk_id = "a" * 64
    vm["command"] = Mock(
        return_value=[
            {"fdset-id": 1, "fds": [{"opaque": "system-vm"}]},
            {"fdset-id": 4, "fds": [{"opaque": disk_id}]},
        ]
    )
    vm["check_blocks"] = Mock(return_value=None)
    record = {
        "machine_id": "system-vm",
        "physical_disk": {"id": disk_id},
        "physical_filename": "/dev/fdset/4",
    }
    assert vm["mounted_iso"](None, record) is None
    with pytest.raises(ValueError, match="실제 디스크"):
        vm["mounted_iso"](None, {**record, "physical_disk": {"id": "b" * 64}})
    with pytest.raises(ValueError, match="실제 디스크"):
        vm["mounted_iso"](None, {"machine_id": "system-vm"})
    record["physical_disk"]["alternate_paths"] = [{"id": "b" * 64, "path": "/dev/nvme7n1"}]
    with pytest.raises(ValueError, match="실제 디스크"):
        vm["mounted_iso"](None, record)
    vm["command"].return_value.append({"fdset-id": 9, "fds": [{"opaque": "b" * 64}]})
    assert vm["mounted_iso"](None, record) is None


@pytest.mark.parametrize("verified", [True, False])
@pytest.mark.parametrize("shared", [True, False])
def test_launch_passes_claimed_fd_and_releases_disk_after_failed_verification(
    host, verified, shared
):
    vm, _ = host
    disk_id = "a" * 64
    selected: dict = {"id": disk_id, "path": "/dev/sdb"}
    alternate = {"id": "b" * 64, "path": "/dev/nvme7n1"}
    if shared:
        selected.update(path="/dev/nvme3n1", alternate_paths=[alternate], controllers=[{}])
    guard = Mock(fileno=lambda: 51)
    proc = Mock(poll=lambda: None)
    popen = Mock(return_value=proc)
    resume = Mock(side_effect=None if verified else Conflict("QMP mismatch"))
    vm["fcntl"].flock = Mock()
    vm["fcntl"].LOCK_EX = 2
    vm["fcntl"].LOCK_NB = 4
    vm.update(
        BASE=[],
        RECORD=Path("instance.json"),
        runtime_file=lambda _: nullcontext(guard),
        write_json=Mock(),
        guest_options=Mock(return_value=[]),
        drives=Mock(return_value=([50], [])),
        _raw_guard=Mock(),
        _scan_physical_use=Mock(return_value=({}, {}, "boot-id", None)),
        resolve_physical_disks=Mock(return_value=[selected]),
        _claim_physical=Mock(side_effect=[nullcontext(52), nullcontext(53)]),
        physical_options=Mock(return_value=["-S"]),
        monitor=Mock(return_value=nullcontext("qmp")),
        command=Mock(),
        resume_physical=resume,
        subprocess=SimpleNamespace(Popen=popen, DEVNULL=-3),
    )

    args = (None, {"memory_mb": 1024, "cpus": 1}, {"accelerator": "tcg", "graphics": False})
    if verified:
        assert (
            vm["launch"](*args, disk_id, Path("vm-test"), {"vm_id": "vm"})["physical_disk"]
            == selected
        )
        proc.kill.assert_not_called()
    else:
        with pytest.raises(Conflict, match="QMP mismatch"):
            vm["launch"](*args, disk_id, Path("vm-test"), {"vm_id": "vm"})
        proc.kill.assert_called_once()
        proc.wait.assert_called_once_with(timeout=2)

    assert f"fd=52,set=4,opaque={disk_id}" in popen.call_args.args[0]
    assert "-S" in popen.call_args.args[0]
    vm["physical_options"].assert_called_once_with(args[1], "/dev/fdset/4", 0)
    if shared:
        assert vm["resolve_physical_disks"].call_count == 2
        assert vm["_claim_physical"].call_args.args[0] == alternate
        assert f"fd=53,set=9,opaque={alternate['id']}" in popen.call_args.args[0]
        assert popen.call_args.kwargs["pass_fds"] == (50, 52, 53, 51)
    else:
        assert popen.call_args.kwargs["pass_fds"] == (50, 52, 51)
    resume.assert_called_once_with(
        "qmp",
        {
            "vm_id": "vm",
            "physical_disk": selected,
            "physical_filename": "/dev/fdset/4",
            "physical_disks": [selected],
            "physical_filenames": ["/dev/fdset/4"],
        },
    )


def test_raw_guard_uses_shared_host_lock_and_blocks_pending_recovery(host):
    vm, _ = host
    vm["os"].O_DIRECTORY = 1
    vm["os"].open = Mock(return_value=7)
    vm["os"].stat = Mock(side_effect=FileNotFoundError())
    vm["fcntl"].flock = Mock()
    vm["fcntl"].LOCK_SH = 1
    vm["fcntl"].LOCK_NB = 4
    args = []
    fds = []
    with ExitStack() as stack:
        vm["_raw_guard"](stack, fds, args)
        assert fds == [7] and "fd=7,set=6" in args
        vm["fcntl"].flock.assert_called_once_with(7, 5)
    vm["os"].stat.side_effect = None
    with pytest.raises(Conflict), ExitStack() as stack:
        vm["_raw_guard"](stack, [], [])
    vm["fcntl"].flock.side_effect = BlockingIOError()
    with pytest.raises(Conflict), ExitStack() as stack:
        vm["_raw_guard"](stack, [], [])


def test_vfio_start_holds_lease_until_qemu_inherits_fd(host):
    vm, _ = host
    token = "a" * 64
    row = dict(
        id=token,
        group="9",
        bdf="0000:03:00.0",
        driver="nvme",
        namespaces=[dict(name="nvme0n1", nsid=1, size=4096)],
    )
    lease = Mock(fileno=lambda: 51)
    broker = Mock(return_value=nullcontext((lease, {"controller": row})))
    vm.update(RECORD="instance.json", write_json=Mock(), _broker=broker)
    record: dict = dict(nvme_controller_id=token, vm_id="run", machine_id="vm")
    args = []
    fds = []
    with ExitStack() as stack:
        vm["_attach_nvme"](stack, record, Path("test"), fds, args)
        assert fds == [51] and args.count("-S") == 1
        assert "vfio-pci,id=ssnvme,host=0000:03:00.0,rombar=0" in args
        assert record["nvme_controller"]["driver"] == "vfio-pci"
        broker.assert_called_once_with("claim", id=token, vm_id="run", machine_id="vm")
    row["bdf"] = "bad,romfile=external"
    with pytest.raises(Conflict), ExitStack() as stack:
        vm["_attach_nvme"](stack, record, Path("test"), [], [])


def test_multi_vfio_full_controllers_one_lease_and_qmp(host):
    vm, _ = host
    items: list[dict] = [
        dict(
            id=token * 64,
            group=str(i + 7),
            bdf=f"0000:0{i + 3}:00.0",
            driver="nvme",
            vendor="0x1234",
            device="0x5678",
            blocked_reason=None,
            controller=f"/dev/nvme{i}",
            subsysnqn="nqn.lab",
            cntlid=i,
            namespaces=[dict(name=f"nvme{i}n{n}", nsid=n, size=4096) for n in range(1, 65)],
        )
        for i, token in enumerate("ab")
    ]
    selection = [i["id"] for i in items]
    record: dict = dict(
        nvme_controller_id=selection, vm_id="run", machine_id="vm", accelerator="kvm"
    )
    lease = Mock(fileno=lambda: 51)
    broker = Mock(
        side_effect=lambda action, **kwargs: nullcontext(
            (lease, dict(controllers=items, multi=True, partitions_checked=True, verified=True))
        )
    )
    vm.update(RECORD="instance.json", write_json=Mock(), _broker=broker)
    args = []
    fds = []
    with ExitStack() as stack:
        vm["_attach_nvme"](stack, record, Path("test"), fds, args)
        assert fds == [51] and args.count("-S") == 1
        assert [arg for arg in args if arg.startswith("vfio-pci")] == [
            "vfio-pci,id=ssnvme,host=0000:03:00.0,rombar=0",
            "vfio-pci,id=ssnvme-2,host=0000:04:00.0,rombar=0",
        ]
        assert [len(c["namespaces"]) for c in record["nvme_controllers"]] == [64, 64]
        assert broker.call_args == call("claim", ids=selection, vm_id="run", machine_id="vm")
        tags = [{"fdset-id": 5, "fds": [dict(opaque=vm["_lease_tag"](selection))]}]
        devices = [
            dict(qdev_id=name, id=dict(vendor=0x1234, device=0x5678))
            for name in ["ssnvme", "ssnvme-2"]
        ]

        def command(stream, name, **kw):
            if name == "query-pci":
                return [dict(devices=devices)]
            return "/sys/bus/pci/devices/" + items[int(kw["path"].endswith("-2"))]["bdf"]

        vm["command"] = command
        vm["_verify_nvme"](None, record, tags)
        vm["verify_nvme_lease"](record)
        devices.pop()
        with pytest.raises(ValueError):
            vm["_verify_nvme"](None, record, tags)
        items[1]["namespaces"].pop()
        with pytest.raises(Conflict):
            vm["verify_nvme_lease"](record)


def test_namespace_group_tokens_cover_all_members_and_invalidate_on_change(host, monkeypatch):
    from ssd_studio.services import vm_host

    vm, add = host
    subsystem = "virtual/nvme-subsystem/nvme-subsys0"
    location, _ = add("nvme7/nvme7n1", 16)
    second_path, _ = add("nvme7/nvme7n2", 32)
    link = vm["_SYS_DEVICES"] / subsystem / "nvme7"
    link.mkdir(parents=True)
    (link.parent / "subsysnqn").write_text("nqn.lab")
    resolve = Path.resolve
    monkeypatch.setattr(
        Path,
        "resolve",
        lambda p, strict=False: location.parent if p == link else resolve(p, strict=strict),
    )
    (location.parent / "subsysnqn").write_text("nqn.lab")
    (location / "nsid").write_text("1")
    (second_path / "nsid").write_text("2")

    class BlockClass:
        def iterdir(self):
            return [location, second_path]

        def __truediv__(self, name):
            return location.parent / name

    vm["_BLOCK_CLASS"] = BlockClass()
    monkeypatch.setattr(vm_host, "physical_disks", vm["physical_disks"], raising=False)
    first, second = vm["physical_disks"]()
    token = first["controllers"][0]["id"]
    assert vm_host.resolve_physical_disks(token) == [first, second]
    with pytest.raises(vm_host.Conflict):
        vm_host.resolve_physical_disks(first["id"])
    vm["_MOUNTS"].write_text("6 1 8:1 / / rw - ext4 none rw\n7 1 8:32 / /data rw - ext4 none rw\n")
    with pytest.raises(vm_host.Conflict):
        vm_host.resolve_physical_disks(token)
    vm["_MOUNTS"].write_text("6 1 8:1 / / rw - ext4 none rw\n")
    (second_path / "nsid").write_text("3")
    with pytest.raises(vm_host.Conflict):
        vm_host.resolve_physical_disks(token)
    (second_path / "nsid").write_text("1")
    assert all("여러 블록" in d["blocked_reason"] for d in vm["physical_disks"]())
    (second_path / "nsid").write_text("2")
    add("nvme7/nvme7n3", 48)
    with pytest.raises(vm_host.Conflict):
        vm_host.resolve_physical_disks(token)


@pytest.fixture
def multi_controller(host, monkeypatch):
    from ssd_studio.services import vm_host

    vm, add = host
    root = vm["_SYS_DEVICES"]
    subsystem = root / "virtual/nvme-subsystem/nvme-subsys0"
    subsystem.mkdir(parents=True)
    (subsystem / "subsysnqn").write_text("nqn.lab")
    entries = {}
    links = {}
    for index, (ctrl, nsid) in enumerate([(3, 1), (3, 2), (7, 1), (7, 2), (7, 3)]):
        name = f"nvme{ctrl}n{nsid}"
        path, _ = add(f"nvme{ctrl}/{name}", 16 + index)
        entries[name] = path
        (path.parent / "subsysnqn").write_text("nqn.lab")
        (path / "nsid").write_text(str(nsid))
        (path / "wwid").write_text(f"eui.{nsid:016x}")
        (path / "device").mkdir()
        (path / "device/serial").write_text("SHARED")
        link = subsystem / path.parent.name
        link.mkdir(exist_ok=True)
        links[link] = path.parent

    class BlockClass:
        def iterdir(self):
            return entries.values()

        def __truediv__(self, name):
            return entries[name]

    # Model sysfs links even on Windows hosts without symlink privileges.
    resolve = Path.resolve
    monkeypatch.setattr(
        Path, "resolve", lambda p, strict=False: links.get(p) or resolve(p, strict=strict)
    )
    vm["_BLOCK_CLASS"] = BlockClass()
    monkeypatch.setattr(vm_host, "physical_disks", vm["physical_disks"], raising=False)
    return vm, entries, links


def test_shared_paths_are_bound_to_both_selections_and_attached_once(multi_controller):
    from ssd_studio.services import vm_host
    from ssd_studio.services.vm_models import VmPhysicalDisks

    vm, entries, _ = multi_controller
    disks = vm["physical_disks"]()
    first, second, private = disks
    assert VmPhysicalDisks(disks=disks).disks[0].alternate_paths[0].path.endswith("nvme7n1")
    assert [Path(d["path"]).name for d in disks] == ["nvme3n1", "nvme3n2", "nvme7n3"]
    assert [Path(d["path"]).name for d in vm["_physical_paths"](disks)] == [
        "nvme3n1",
        "nvme3n2",
        "nvme7n3",
        "nvme7n1",
        "nvme7n2",
    ]
    a, b = [c["id"] for c in first["controllers"]]
    assert vm_host.resolve_physical_disks(a) == [first, second]
    assert vm_host.resolve_physical_disks(b) == [first, second, private]
    assert vm_host.resolve_physical_disks([a, b]) == disks
    (entries["nvme7n2"] / "diskseq").write_text("42")
    for token in (a, b):
        with pytest.raises(vm_host.Conflict):
            vm_host.resolve_physical_disks(token)


def test_missing_peer_with_unreadable_nsid_blocks_single_visible_path(multi_controller):
    from ssd_studio.services import vm_host

    vm, entries, _ = multi_controller
    (entries.pop("nvme7n1") / "nsid").unlink()
    del entries["nvme7n2"]
    disk = vm["physical_disks"]()[0]
    with pytest.raises(vm_host.Conflict):
        vm_host.resolve_physical_disks(disk["controllers"][0]["id"])


@pytest.mark.parametrize(
    "failure", ["mounted", "wwid", "missing_wwid", "size", "subsystem", "missing_path"]
)
def test_unsafe_or_ambiguous_paths_block_both_controllers(multi_controller, failure):
    from ssd_studio.services import vm_host

    vm, entries, links = multi_controller
    alternate = entries["nvme7n1"]
    if failure == "mounted":
        vm["_MOUNTS"].write_text("6 1 8:18 / / rw - ext4 none rw\n")
    elif failure == "subsystem":
        links.clear()
    elif failure == "missing_path":
        del entries["nvme7n1"]
        del entries["nvme7n2"]
    elif failure == "missing_wwid":
        (alternate / "wwid").unlink()
    else:
        (alternate / failure).write_text("999")
    disks = vm["physical_disks"]()
    assert ("시스템" if failure == "mounted" else "여러 블록") in disks[0]["blocked_reason"]
    tokens = {c["id"] for disk in disks for c in disk["controllers"]}
    assert len(tokens) == 2
    for token in tokens:
        with pytest.raises(vm_host.Conflict):
            vm_host.resolve_physical_disks(token)
