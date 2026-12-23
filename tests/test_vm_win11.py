"""Synthetic host and QMP replies only. No QEMU, disks, TPM, or network."""

import hashlib
import io
import json
import os
import sys
import uuid
import zlib
from contextlib import ExitStack, contextmanager, nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from ssd_studio.services.vms import _helper

VM = dict(
    name="Mock",
    guest="windows-11",
    cpus=2,
    memory_mb=4096,
    disk_gb=64,
    boot="iso",
    iso="mock.iso",
    machine_id=str(uuid.uuid4()),
    force_tcg=False,
)
CAPS = dict(kvm=True, graphics=True, accelerator="kvm")
CODE = b"C" * 4096
VARS = b"V" * 8192
ISO = b"i" * 512


def digest(b):
    return hashlib.sha256(b).hexdigest()


POLICY = dict(
    code=digest(CODE),
    vars=digest(VARS),
    iso=digest(ISO),
    release="Test Edition",
    cpu="Fake",
    offline=True,
    microsoft_secure_boot=True,
)


@pytest.fixture
def host(monkeypatch, tmp_path):
    scope = {}
    with monkeypatch.context() as patch:
        patch.setattr(sys, "platform", "linux")
        patch.setitem(sys.modules, "fcntl", Mock())
        exec(zlib.decompress(_helper()).removesuffix(b"main()\n"), scope)
    scope.update(
        sys=SimpleNamespace(platform="linux", version_info=(3, 12)),
        os=Mock(
            wraps=os,
            memfd_create=Mock(),
            uname=lambda: SimpleNamespace(machine="x86_64", release="Test"),
            geteuid=lambda: 1000,
        ),
        MACHINES=tmp_path,
        probe=lambda: CAPS,
    )
    return scope


@pytest.mark.parametrize(
    "changes", [dict(memory_mb=4095), dict(cpus=1), dict(disk_gb=63), dict(force_tcg=True)]
)
def test_resources_and_pinned_update(host, changes):
    with pytest.raises(host["Conflict"]):
        host["settings"]({**VM, **changes})
    host["machine"] = lambda _: VM
    if "disk_gb" not in changes:
        with pytest.raises(host["Conflict"]):
            host["save_machine"](dict(VM, **changes, guest="linux"))


def test_machine_boundaries(host):
    host["machine"] = lambda _: VM
    for value, disk, runs in [
        (VM, "raw", {}),
        (dict(VM, nvme_controller_id="device"), None, {}),
        (VM, None, {Path("new"): VM}),
    ]:
        with pytest.raises(host["Conflict"]):
            host["start"]("machine_start", value, runs, disk)
    args = host["guest_options"](VM, "kvm")
    assert "-S" in args and "host" in args and "smm=on" in args[1]
    assert "bootindex=1" in host["cd_options"](VM, "cd")[-1]
    assert "bootindex=2" in host["disk_options"](VM, "disk")[-1]
    assert "bootindex=1" in host["disk_options"](dict(VM, boot="disk"), "disk")[-1]
    assert host["_smbios"](VM["machine_id"])[8:24] == uuid.UUID(str(VM["machine_id"])).bytes_le
    with pytest.raises(host["Conflict"]):
        host["guest_options"](VM, "tcg")


@pytest.mark.parametrize(
    "fault",
    [
        "ok",
        "root",
        "WSL",
        "graphics",
        "kvm",
        "cpu",
        "keys",
        "descriptor",
        "template",
        "swtpm",
        "tis",
        "permissions",
    ],
)
def test_readonly_detection(host, tmp_path, monkeypatch, fault):
    desc = tmp_path / "firmware.json"
    desc.touch()
    data = {
        desc: json.dumps(
            {
                "interface-types": ["uefi"],
                "mapping": {
                    "device": "flash",
                    "executable": {"filename": "code", "format": "raw"},
                    "nvram-template": {"filename": "vars", "format": "raw"},
                },
                "targets": [{"architecture": "x86_64", "machines": ["pc-q35-*"]}],
                "features": []
                if fault == "descriptor"
                else ["secure-boot", "enrolled-keys", "requires-smm"],
            }
        ).encode(),
        Path("code"): CODE,
        Path("vars"): b"x" * 4096 if fault == "template" else VARS,
        host["_APPROVAL"]: json.dumps(dict(POLICY, microsoft_secure_boot=fault != "keys")).encode(),
    }

    def system_file(path, limit):
        if fault == "permissions":
            raise PermissionError
        return data[path]

    host.update(
        _DESCRIPTOR_DIRS=[tmp_path],
        _system_file=system_file,
        _capabilities=Mock(
            side_effect=[
                json.dumps(
                    dict(features=[] if fault == "swtpm" else ["tpm-2.0", "nvram-backend-file"])
                ),
                b"\n".join(
                    json.dumps({"return": r}).encode()
                    for r in ({}, [] if fault == "tis" else ["tpm-tis"], ["emulator"], {})
                ),
            ]
        ),
    )
    if fault == "root":
        host["os"].geteuid = lambda: 0
    if fault == "WSL":
        host["os"].uname = lambda: SimpleNamespace(machine="x86_64", release="microsoft")
    monkeypatch.setattr(
        Path, "read_text", lambda self: "model name : " + ("other" if fault == "cpu" else "Fake")
    )
    support = host["win11_support"]({**CAPS, fault: False})
    assert (support["blocked_reason"] is None) == (fault == "ok")
    if fault == "ok":
        assert support["release"] == POLICY["release"]


def test_iso_hash(host, tmp_path):
    with (tmp_path / "mock.iso").open("w+b") as file:
        file.write(ISO)
        file.seek(0)
        host["verify_win11_iso"](file, POLICY["iso"])
        assert file.tell() == 0
        with pytest.raises(host["Conflict"]):
            host["verify_win11_iso"](file, POLICY["code"])


def private_files(host):
    # Model mode 0600 even on the Windows test runner.
    def fstat(fd):
        info = os.fstat(fd)
        return SimpleNamespace(
            st_mode=0o600,
            st_dev=info.st_dev,
            st_ino=info.st_ino,
            st_size=info.st_size,
            st_ctime_ns=info.st_ctime_ns,
        )

    host["os"].fstat = fstat
    host["checked_file"] = lambda p, writable=False: p.open("r+b" if writable else "rb")


def test_private_state_and_deletion(host, tmp_path):
    private_files(host)
    configs = {}
    for mid in [VM["machine_id"], str(uuid.uuid4())]:
        folder = tmp_path / mid
        folder.mkdir()
        for name in ("machine.json", "disk.qcow2"):
            (folder / name).touch()
        fw = host["create_win11"](folder, (POLICY, CODE, VARS), {})
        configs[mid] = dict(VM, machine_id=mid, firmware=fw)
        assert host["win11_files"](configs[mid]) == ["vars.fd", "tpm.bin", "state.json"]
    host["machine"] = configs.__getitem__
    (folder / "tpm.bin").write_bytes(b"unexpected")
    with pytest.raises(host["Conflict"]):
        host["delete_machine"](dict(machine_id=mid, confirmed=True))
    (folder / "vars.fd").unlink()
    with pytest.raises(host["Conflict"]):
        host["win11_files"](configs[mid])
    host["delete_machine"](dict(machine_id=VM["machine_id"], confirmed=True))
    assert (folder / "tpm.bin").read_bytes() == b"unexpected"
    assert not (tmp_path / VM["machine_id"]).exists()


def test_raw_disk_guard_is_not_pflash(host):
    record = dict(
        machine_id="vm",
        iso=None,
        physical_disk=dict(id="mock", size=512),
        physical_filename="/dev/fdset/4",
    )
    fdsets = [
        {"fdset-id": n, "fds": [{"opaque": tag}]}
        for n, tag in [(1, "vm"), (2, None), (4, "mock"), (6, None)]
    ]
    blocks = [
        {
            "device": "",
            "inserted": {
                "node-name": name,
                "file": f"/dev/fdset/{n}",
                "drv": driver,
                "ro": False,
                "backing_file_depth": 0,
                "image": {"virtual-size": 512},
            },
        }
        for n, name, driver in [(1, "ssdisk", "qcow2"), (4, "ssphysical", "raw")]
    ]
    replies = {"query-fdsets": fdsets, "query-block": blocks}
    host["command"] = lambda stream, name: replies[name]
    assert host["mounted_iso"](None, record) is None
    fdsets.append({"fdset-id": 7, "fds": [{"opaque": "code"}]})
    with pytest.raises(ValueError, match="pflash"):
        host["mounted_iso"](None, record)


def test_qmp_prelaunch(host):
    vm_id = str(uuid.uuid4())
    record = dict(
        VM,
        **CAPS,
        vm_id=vm_id,
        iso=None,
        win11=dict(
            socket=[1, 2],
            sscode=dict(tag="code", size=len(CODE)),
            ssvars=dict(tag=VM["machine_id"], size=len(VARS)),
        ),
    )
    blocks = []
    for n, name, size in [(1, "ssdisk", 0), (7, "sscode", len(CODE)), (8, "ssvars", len(VARS))]:
        blocks.append(
            {
                "device": "",
                "inserted": {
                    "node-name": name,
                    "ro": n == 7,
                    "file": f"/dev/fdset/{n}",
                    "backing_file_depth": 0,
                    "drv": "raw" if n != 1 else "qcow2",
                    "image": {"virtual-size": size},
                },
            }
        )
    replies = {
        "query-block": blocks,
        "query-status": {"status": "prelaunch"},
        "query-kvm": {"enabled": True},
        "query-chardev": [{"label": "ssctrl", "frontend-open": False}],
        "query-tpm": [
            dict(
                id="sstpm",
                model="tpm-tis",
                options=dict(type="emulator", data=dict(chardev="ssctrl")),
            )
        ],
        "query-fdsets": [
            {"fdset-id": i, "fds": [{"opaque": tag}]}
            for i, tag in [(1, VM["machine_id"]), (2, None), (7, "code"), (8, VM["machine_id"])]
        ],
    }
    calls = []

    def command(stream, name, **args):
        calls.append(name)
        if name == "qom-get":
            return "on" if args["property"] == "smm" else True
        return replies.get(name)

    host.update(
        _check_active=Mock(),
        command=command,
        _socket_identity=lambda p: [1, 2],
        _connected_tpm=lambda p: True,
    )
    host["resume_physical"](None, record)
    assert calls[-1] == "cont"
    for obj, key, bad in [
        (blocks[1]["inserted"], "ro", False),
        (blocks[2]["inserted"], "file", "other"),
        (replies, "query-block", [*blocks, blocks[0]]),
        (replies, "query-tpm", []),
        (replies, "query-fdsets", replies["query-fdsets"][:-1]),
        (record["win11"], "socket", [2, 2]),
    ]:
        calls.clear()
        previous = obj[key]
        obj[key] = bad
        with pytest.raises(ValueError):
            host["resume_physical"](None, record)
        assert "cont" not in calls and calls[-1] == "quit"
        obj[key] = previous


def test_supervisor_stops_only_own_child(host):
    qemu, tpm = Mock(), Mock()
    qemu.poll.return_value = None
    tpm.poll.return_value = 1
    host["_supervise"](qemu, tpm)
    qemu.terminate.assert_called_once()
    tpm.terminate.assert_not_called()


@pytest.mark.parametrize("failure", ["socket", "qmp", "disconnect", None])
def test_manager_cleanup_and_cold_restart(host, tmp_path, failure):
    private_files(host)
    home = tmp_path / str(VM["machine_id"])
    home.mkdir()
    fw = host["create_win11"](home, (POLICY, CODE, VARS), {})
    config = dict(VM, firmware=fw, iso=None, boot="disk")
    fake_os = host["os"]
    fake_os.O_DIRECTORY = 1
    fake_os.O_NOFOLLOW = 2
    fake_os.open = Mock(return_value=55)
    fake_os.close = Mock()
    fake_os.write = Mock(side_effect=BrokenPipeError if failure == "disconnect" else None)
    fake_os.fsync = Mock()
    host["fcntl"].LOCK_EX = 1
    host["fcntl"].LOCK_NB = 2
    host["runtime_file"] = lambda p: p.open("w+b")
    host["write_json"] = lambda p, d: p.write_text(json.dumps(d))
    host["_memory_file"] = lambda stack, name, data: Mock(fileno=lambda: 5)
    tpm = Mock()
    tpm.poll.return_value = None
    host["subprocess"] = Mock(Popen=Mock(return_value=tpm), DEVNULL=-3)
    host["_ready"] = Mock(
        side_effect=host["Conflict"]("socket") if failure == "socket" else None, return_value=[1, 2]
    )
    qemu = Mock()
    qemu.poll.return_value = 0

    def launch(image, machine, caps, disk, folder, record, secure):
        assert disk is None and "-tpmdev" in secure["args"]
        assert record["win11"]["socket"] == [1, 2]
        host["_check_active"](record)
        # Windows denies replacing an open file. Simulate a swapped Linux path.
        original = host["checked_file"]
        host["checked_file"] = lambda p: original(home / "vars.fd" if p.name == "tpm.bin" else p)
        with pytest.raises(host["Conflict"]):
            host["_check_active"](record)
        host["checked_file"] = original
        if failure == "qmp":
            raise host["Conflict"]("qmp")
        with (home / "tpm.bin").open("ab") as file:
            file.write(b"mock")
        return qemu

    host["machine"] = lambda _: config
    host["launch"] = launch

    def run():
        mid = str(uuid.uuid4())
        folder = tmp_path / ("vm-" + mid)
        folder.mkdir()
        control = Mock()
        host["_manage_win11"](
            config,
            CAPS,
            folder,
            dict(vm_id=mid, machine_id=VM["machine_id"]),
            (POLICY, CODE, VARS),
            control,
            88,
        )
        control.close.assert_called_once()

    if failure in ("socket", "qmp"):
        with pytest.raises(host["Conflict"], match=failure):
            run()
        assert (home / "tpm.bin").read_bytes() == b""
    else:
        run()
        run()
        assert (home / "tpm.bin").read_bytes() == b"mockmock"
        assert (home / "vars.fd").read_bytes() == VARS
    assert tpm.terminate.call_count == host["subprocess"].Popen.call_count
    assert "vars.fd" in host["win11_files"](config)


@pytest.fixture
def installed(host, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    private_files(host)
    home = tmp_path / str(VM["machine_id"])
    home.mkdir()
    fw = host["create_win11"](home, (POLICY, CODE, VARS), {})
    disk = home / "disk.qcow2"
    header = bytearray(104)
    header[:8] = b"QFI\xfb\0\0\0\3"
    header[24:32] = (64 << 30).to_bytes(8, "big")
    disk.write_bytes(header)
    config = dict(VM, firmware=fw, iso=None, boot="disk", inode=disk.stat().st_ino)
    (home / "machine.json").write_text(json.dumps(config))
    (home / "tpm.bin").write_bytes(b"mock")
    with ExitStack() as stack:
        files = {n: stack.enter_context((home / n).open("rb")) for n in ("vars.fd", "tpm.bin")}
        (home / "state.json").write_text(json.dumps(host["_snapshot"](files)))
    approval = tmp_path / "approval"
    grant = dict(
        code=POLICY["code"], boot_policy="sata0-windows-only-v1", machines=[VM["machine_id"]]
    )
    approval.write_text(json.dumps(dict(POLICY, vfio=grant)))
    boot = tmp_path / "boot"
    boot.write_text(str(uuid.uuid4()))
    host.update(
        _APPROVAL=approval,
        _system_file=lambda p, _: p.read_bytes(),
        Path=lambda p: boot if str(p) == "/proc/sys/kernel/random/boot_id" else Path(p),
        check_directory=Mock(),
        check_win11=lambda *a, **kw: (POLICY, CODE, VARS),
        write_json=lambda p, d: p.write_text(json.dumps(d)),
        runtime_file=lambda p: p.open("w+b"),
    )
    return config, home


def test_evidence_invalidated(host, installed, tmp_path):
    config, home = installed
    seal = home / "state.json"
    assert "nvme_evidence" not in host["win11_assignment"](config)
    saved = json.loads(seal.read_text())
    run = str(uuid.uuid4())
    token = host["_binding"](config, saved, run)
    saved["evidence"] = dict(run=run, digest=token)
    seal.write_text(json.dumps(saved))
    host["require_win11_assignment"](config, token)
    seal.write_text(json.dumps(dict(saved, evidence={"run": 1})))
    assert "nvme_evidence" not in host["win11_assignment"](config)
    assert host["win11_files"](config)
    seal.write_text(json.dumps(saved))
    for f in ("vars.fd", "tpm.bin", "disk.qcow2"):
        path = home / f
        path.write_bytes(path.read_bytes() + b"x")
        with pytest.raises(host["Conflict"]):
            host["require_win11_assignment"](config, token)
        path.write_bytes(path.read_bytes()[:-1])
    for changes in ({"iso": "again.iso"}, {"machine_id": str(uuid.uuid4())}, {"cpus": 4}):
        with pytest.raises(host["Conflict"]):
            host["require_win11_assignment"](config | changes, token)
    (tmp_path / "boot").write_text(str(uuid.uuid4()))
    assert "nvme_evidence" not in host["win11_assignment"](config)
    host["_APPROVAL"].write_text(json.dumps(POLICY))
    assert host["win11_assignment"](config)["nvme_blocked_reason"] == host["_NEED_APPROVAL"]
    assert host["win11_files"](config)


@pytest.mark.parametrize(
    "fault",
    [
        None,
        "multi",
        "approval",
        "stale",
        "tpm",
        "inventory",
        "tpm_lost",
        "changed_policy",
        "claim",
        "qemu",
        "uuid",
        "prelaunch",
        "fdset",
        "iso",
        "pci",
        "smm",
        "lease",
        "metadata",
        "crash",
        "force",
        "tpm_exit",
    ],
)
def test_combined_lifecycle(host, installed, fault):
    config, home = installed
    mid = config["machine_id"]
    events = []
    multi = fault == "multi"
    if multi:
        fault = None
    selection = "d" * 64
    item: dict = dict(
        id=selection, driver="nvme", group="7", bdf="0000:03:00.0", vendor="0x1234", device="0xabcd"
    )
    item.update(blocked_reason=None, namespaces=[dict(name="nvme1n1", nsid=1, size=4096)])
    items = [item]
    if multi:
        items.append(
            dict(
                item,
                id="c" * 64,
                group="9",
                bdf="0000:04:00.0",
                namespaces=[dict(name=f"nvme2n{n}", nsid=n, size=4096) for n in range(1, 65)],
            )
        )
    ids = [i["id"] for i in items]
    fake = host["os"]
    fake.R_OK, fake.W_OK = 4, 2
    fake.O_DIRECTORY = 1
    fake.O_NOFOLLOW = 2
    fake.open = Mock(return_value=55)
    fake.close = Mock()
    fake.write = Mock(side_effect=BrokenPipeError)
    fake.fsync = Mock()
    fake.access = Mock(return_value=True)
    host["fcntl"].LOCK_EX = 1
    host["fcntl"].LOCK_NB = 2
    host["time"] = Mock()
    host["_socket_identity"] = lambda p: [1, 2]
    host["_connected_tpm"] = lambda p: True

    def memory_file(stack, name, data):
        if name == "type1":
            assert data[8:24] == uuid.UUID(str(mid)).bytes_le
        else:
            assert data == CODE
        path = home.parent / name
        path.write_bytes(data)
        return stack.enter_context(path.open("rb"))

    host["_memory_file"] = memory_file
    host["connect"] = lambda p: nullcontext(
        SimpleNamespace(makefile=lambda mode: io.BytesIO(b'{"QMP":{}}\n'))
    )
    direct = False
    record = {}
    qemu = Mock()
    tpm = Mock()

    def ready(path, proc):
        events.append("ready")
        if direct and fault == "tpm":
            raise host["Conflict"]("swtpm")
        return [1, 2]

    host["_ready"] = ready

    @contextmanager
    def broker(action, **request):
        events.append(action)
        if action == "list":
            if fault == "tpm_lost":
                tpm.poll.return_value = 1
            if fault == "changed_policy":
                host["_APPROVAL"].write_text(json.dumps(POLICY))
            yield (
                None,
                dict(
                    partitions_checked=True,
                    multi=True,
                    controllers=[] if fault == "inventory" else items,
                ),
            )
            return
        assert request["vm_id"] == record["vm_id"]
        if action == "claim":
            assert events.index("ready") < events.index("claim")
            assert Path("vm-" + record["vm_id"], "instance.json").exists()
            if fault == "claim":
                raise host["Conflict"]("busy")
            yield (
                Mock(fileno=lambda: 51),
                dict(controllers=items) if multi else dict(controller=item),
            )
            events.append("close_parent")
        elif action == "verify":
            actual = dict(item, group="8") if fault == "metadata" else item
            yield None, dict(verified=fault != "lease", controller=actual, controllers=items)
        else:
            assert action == "status" and qemu.poll() is not None
            yield None, dict(state="released")

    host["_broker"] = broker

    def popen(args, **opts):
        if args[0] == "swtpm":
            events.append("swtpm")
            assert 51 not in opts["pass_fds"]
            tpm.poll.return_value = None
            return tpm
        events.append("qemu")
        assert args.count("-S") == 1 and args[args.index("-uuid") + 1] == record["vm_id"]
        assert (51 in opts["pass_fds"]) == direct
        assert sum("vfio-pci" in str(arg) for arg in args) == (len(items) if direct else 0)
        if direct and fault == "qemu":
            raise OSError("launch")
        qemu.poll.return_value = None
        qemu.stdin = io.BytesIO()
        reason = "host-qmp-quit" if direct and fault == "force" else "guest-shutdown"
        msg = dict(event="SHUTDOWN", data=dict(guest=reason == "guest-shutdown", reason=reason))
        qemu.stdout = io.BytesIO(b'{"QMP":{}}\n{"return":{}}\n' + json.dumps(msg).encode())
        return qemu

    host["subprocess"] = Mock(Popen=popen, PIPE=-1, DEVNULL=-3, TimeoutExpired=TimeoutError)

    def killed():
        events.append("kill")
        qemu.poll.return_value = -9

    qemu.kill.side_effect = killed

    def command(stream, name, **kwargs):
        events.append(name)
        bad = fault if direct else ""
        if name == "query-uuid":
            return {"UUID": "old" if bad == "uuid" else record["vm_id"]}
        if name == "query-status":
            return {"status": "running" if bad == "prelaunch" else "prelaunch"}
        if name == "query-fdsets":
            tags = {1: mid, 2: None, 7: POLICY["code"], 8: mid}
            if direct:
                tags[5] = host["_lease_tag"](ids) if multi else selection
            if bad == "fdset":
                tags[6] = None
            return [{"fdset-id": k, "fds": [{"opaque": v}]} for k, v in tags.items()]
        if name == "query-pci":
            devices: list[dict] = [
                dict(id=dict(vendor=v, device=d))
                for v, d in [
                    (0x8086, 0x29C0),
                    (0x8086, 0x2918),
                    (0x8086, 0x2922),
                    (0x8086, 0x2930),
                    (0x1234, 0x1111),
                ]
            ]
            devices.append(dict(qdev_id="ssnvme", id=dict(vendor=0x1234, device=0xABCD)))
            if multi:
                devices.append(dict(qdev_id="ssnvme-2", id=dict(vendor=0x1234, device=0xABCD)))
            if bad == "pci":
                devices.append(devices[-1])
            return [dict(devices=devices)]
        if name == "qom-get":
            if kwargs["property"] == "sysfsdev":
                return "/sys/bus/pci/devices/" + items[int(kwargs["path"].endswith("-2"))]["bdf"]
            if kwargs["property"] == "smm":
                return "off" if bad == "smm" else "on"
            return True
        if name == "query-kvm":
            return dict(enabled=True)
        if name == "query-tpm":
            return [
                dict(
                    model="tpm-tis",
                    id="sstpm",
                    options=dict(type="emulator", data=dict(chardev="ssctrl")),
                )
            ]
        if name == "query-chardev":
            return [dict(label="ssctrl")]
        if name == "query-block":
            blocks = [
                dict(
                    device="",
                    inserted={
                        "node-name": node,
                        "file": f"/dev/fdset/{n}",
                        "drv": "qcow2" if n == 1 else "raw",
                        "ro": n == 7,
                        "backing_file_depth": 0,
                        "image": {"virtual-size": size},
                    },
                )
                for n, node, size in [
                    (1, "ssdisk", 64 << 30),
                    (7, "sscode", len(CODE)),
                    (8, "ssvars", len(VARS)),
                ]
            ]
            if bad == "iso":
                blocks.append(dict(device="ssiso"))
            return blocks
        if name == "cont":
            assert events.count("cont") == 1
            if direct:
                assert events.index("close_parent") < events.index("verify") < events.index("cont")

    host["command"] = command

    def manage(config, caps, folder, current, firmware, control):
        nonlocal record
        record = current
        host["_manage_win11"](config, caps, folder, current, firmware, control, 88)

    def supervise(child, backend):
        if direct:
            # A fresh SSH session loads the persisted record and repeats verification.
            data = host["read_json"](Path("vm-" + record["vm_id"]) / "instance.json")
            with host["monitor"](record["vm_id"], Path("vm-" + record["vm_id"])) as stream:
                assert host["mounted_iso"](stream, data) is None
            assert events.count("verify") == 2 and events.count("cont") == 1
            if multi:
                data["nvme_controllers"][1]["namespaces"].pop()
            else:
                data["nvme_controller"]["group"] = "9"
            with pytest.raises(host["Conflict"]):
                host["mounted_iso"](None, data)
            del data["nvme_controller_id"]
            with pytest.raises(ValueError):
                host["mounted_iso"](None, data)
        qemu.poll.return_value = 1 if direct and fault == "crash" else 0
        tpm.poll.return_value = 1 if direct and fault == "tpm_exit" else 0
        events.append("exit")
        supervise_children(child, backend)

    supervise_children = host["_supervise"]
    host["_supervise"] = supervise
    host["launch_win11"] = manage
    host["inspect_runs"] = lambda: {Path("vm-" + record["vm_id"]): record}
    host["status"] = lambda *args: None

    def start(**kwargs):
        host["start"]("machine_start", dict(machine_id=mid, **kwargs), {}, None, Mock())

    start()
    token = host["win11_assignment"](config)["nvme_evidence"]
    events.clear()
    direct = True
    if fault == "approval":
        host["_APPROVAL"].write_text(json.dumps(POLICY))
    if fault == "stale":
        token = "f" * 64
    request: dict = dict(nvme_controller_id=selection, confirmed=True, win11_acceptance=token)
    if multi:
        request.pop("nvme_controller_id")
        request["nvme_controller_ids"] = ids
    if fault not in (None, "force", "crash", "tpm_exit"):
        with pytest.raises((host["Conflict"], OSError, ValueError)):
            start(**request)
        assert "cont" not in events
        if fault in ("stale", "approval", "tpm", "inventory", "changed_policy", "tpm_lost"):
            assert "claim" not in events
        elif fault not in ("claim", "qemu"):
            assert "kill" in events
        assert host["win11_files"](config)
        return
    start(**request)
    folder = Path("vm-" + record["vm_id"])
    assert host["nvme_recovery"](folder) is None
    assert events.index("exit") < events.index("status")
    assert "win11_acceptance" not in host["read_json"](folder / "instance.json")
    fresh = host["win11_assignment"](config).get("nvme_evidence")
    assert fresh != token and bool(fresh) == (fault is None)
    events.clear()
    direct = False
    start()
    assert "claim" not in events


def test_recovery_reports_both_failures(host, installed, tmp_path):
    config, home = installed
    vm_id = str(uuid.uuid4())
    folder = tmp_path / ("vm-" + vm_id)
    folder.mkdir()
    record = dict(
        vm_id=vm_id,
        machine_id=config["machine_id"],
        win11=dict(direct=True),
        nvme_controller_id="d" * 64,
    )
    host["write_json"](folder / "instance.json", record)
    saved = (home / "state.json").read_bytes()
    host["write_json"](home / "state.json", dict(active=vm_id))
    reply = dict(state="restoring", message="VFIO busy")
    host["_broker"] = lambda action, **kw: nullcontext((None, reply))
    for step in ["restoring", "failed", "released"]:
        reply["state"] = step
        status = host["nvme_recovery"](folder)
        assert status["state"] == "unknown"
        assert "UEFI·TPM" in status["message"]
        if step != "released":
            assert status["nvme_recovery"] == step and "VFIO busy" in status["message"]
        else:
            assert status["nvme_recovery"] is None and "회수 완료" in status["message"]
    (home / "state.json").write_bytes(saved)
    assert host["nvme_recovery"](folder) is None
