"""디스크 목록 조회 스크립트와 그 출력 해석 (docs 5.4).

Linux 출력은 `tests/data/disks/`의 실제 꼴 표본(lsblk JSON, mountinfo, swaps, 링크, NVMe sysfs)이다.
"""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from ssd_studio.models import Disk
from ssd_studio.services.disks import (
    LINUX_COMMAND,
    LINUX_SCRIPT,
    WINDOWS_SCRIPT,
    DiskParseError,
    encoded_powershell,
    gitbash_letters,
    machine_of,
    parse_linux,
    parse_windows,
)
from ssd_studio.services.environments import find_git_bash

DATA = Path(__file__).parent / "data" / "disks"


def linux(name: str) -> tuple[dict[str, Disk], list[Any], list[str]]:
    disks, stacked, warnings = parse_linux((DATA / name).read_text(encoding="utf-8"))
    return {disk.path: disk for disk in disks}, stacked, warnings


# --- 스크립트 ---


def test_linux_script_only_reads() -> None:
    # `sh -c '…'`로 넘기므로 작은따옴표가 없어야 한다.
    assert "'" not in LINUX_SCRIPT
    assert f"sh -c '{LINUX_SCRIPT}'" == LINUX_COMMAND
    # 리디렉션은 /dev/null과 파일 디스크립터 사이뿐이다(파일·장치에 쓰지 않는다).
    assert ">" not in re.sub(r"\d?>(/dev/null|&\d)", "", LINUX_SCRIPT)
    for word in ("dd", "rm", "mkfs", "wipefs", "nvme", "blkdiscard", "sudo", "tee"):
        assert not re.search(rf"(^|[\s;|&]){word}\s", LINUX_SCRIPT), word


def test_windows_script_only_reads() -> None:
    cmdlets = set(re.findall(r"\b[A-Z][A-Za-z]+-[A-Z][A-Za-z]+\b", WINDOWS_SCRIPT))
    assert cmdlets == {"Get-Disk", "Get-Partition", "ForEach-Object", "ConvertTo-Json"}
    command = encoded_powershell(WINDOWS_SCRIPT)
    assert command.startswith("powershell -NoProfile -NonInteractive -EncodedCommand ")
    assert base64.b64decode(command.split()[-1]).decode("utf-16-le") == WINDOWS_SCRIPT


@pytest.mark.parametrize(
    ("environment_id", "machine"),
    [
        ("powershell", "local"),
        ("cmd", "local"),
        ("gitbash", "local"),
        ("bash", "local"),
        ("wsl:Ubuntu", "wsl:Ubuntu"),
        ("ssh:lab", "ssh:lab"),
    ],
)
def test_machine_of(environment_id: str, machine: str) -> None:
    assert machine_of(environment_id) == machine


def test_gitbash_letters() -> None:
    assert [gitbash_letters(n) for n in (0, 1, 25, 26, 27, 51, 52)] == [
        "a",
        "b",
        "z",
        "aa",
        "ab",
        "az",
        "ba",
    ]


# --- Linux ---


def test_sata_disks_partitions_and_links() -> None:
    disks, stacked, warnings = linux("linux_sata.txt")
    assert list(disks) == ["/dev/sda", "/dev/sdb"]  # rom, loop, zram은 뺀다
    assert stacked == []
    assert warnings == []
    sda, sdb = disks["/dev/sda"], disks["/dev/sdb"]
    assert sda.system
    assert sda.system_reasons == ["/ ← /dev/sda2", "/boot/efi ← /dev/sda1"]
    assert (sda.model, sda.serial, sda.bus, sda.size) == (
        "Samsung SSD 860 EVO 500GB",
        "S3Z1NB0K123456A",
        "sata",
        500107862016,
    )
    assert sda.by_id == [
        "/dev/disk/by-id/ata-Samsung_SSD_860_EVO_500GB_S3Z1NB0K123456A",
        "/dev/disk/by-id/wwn-0x5002538e40a1b2c3",
    ]
    assert sda.aliases == ["/dev/disk/by-path/pci-0000:00:17.0-ata-1"]  # /dev/block/8:0은 뺀다
    assert [p.path for p in sda.partitions] == ["/dev/sda1", "/dev/sda2"]
    assert sda.partitions[1].mountpoints == ["/"]
    assert sda.partitions[1].number == 2
    assert sda.partitions[1].fstype == "ext4"

    assert not sdb.system and sdb.system_reasons == []
    assert sdb.model == "CT1000MX500SSD1"  # 뒤 공백을 자른다
    assert sdb.wwn == "0x500a0751e5f1a2b3"
    (part,) = sdb.partitions
    assert part.mountpoints == ["/mnt/test ssd"]  # mountinfo 8진 이스케이프
    assert "/dev/disk/by-id/ata-CT1000MX500SSD1_2219E5F1A2B3-part1" in part.aliases


def test_nvme_root_uses_sysfs_controllers() -> None:
    disks, _, warnings = linux("linux_nvme_root.txt")
    assert warnings == []
    root, test = disks["/dev/nvme0n1"], disks["/dev/nvme1n1"]
    assert root.system_reasons == ["/ ← /dev/nvme0n1p2", "/boot/efi ← /dev/nvme0n1p1"]
    assert not test.system
    assert test.nvme is not None
    assert test.nvme.subsystem == "nvme-subsys1"
    assert test.nvme.subsysnqn is not None and test.nvme.subsysnqn.startswith("nqn.2018-01.com.wdc")
    (controller,) = test.nvme.controllers
    assert controller.path == "/dev/nvme1"
    assert (controller.model, controller.serial) == ("WD_BLACK SN850X 1000GB", "23104L801234")
    assert (controller.firmware, controller.transport) == ("620311WD", "pcie")
    assert "/dev/disk/by-id/nvme-eui.e8238fa6bf530001001b448b4a1b2c3d" in test.by_id


def test_nvme_multipath_controllers_follow_sysfs_not_numbers() -> None:
    disks, _, _ = linux("linux_nvme_multipath.txt")
    dual, boot = disks["/dev/nvme0n1"], disks["/dev/nvme1n1"]
    assert dual.nvme is not None and boot.nvme is not None
    # 서브시스템 0의 네임스페이스 nvme0n1은 컨트롤러 nvme1·nvme2로 간다(경로 nvme0c1n1, nvme0c2n1).
    assert [c.path for c in dual.nvme.controllers] == ["/dev/nvme1", "/dev/nvme2"]
    assert [c.path for c in boot.nvme.controllers] == ["/dev/nvme0"]
    assert boot.system_reasons == ["/ ← /dev/nvme1n1p2", "/boot/efi ← /dev/nvme1n1p1"]
    assert not dual.system
    assert dual.partitions[0].mountpoints == ["/srv/test"]


def test_lvm_root_and_swap_climb_to_the_disk() -> None:
    disks, stacked, warnings = linux("linux_lvm.txt")
    assert warnings == []
    assert disks["/dev/sda"].system_reasons == [
        "/ ← /dev/mapper/vg0-root ← /dev/sda3",
        "/boot ← /dev/sda2",
        "/boot/efi ← /dev/sda1",
        "스왑 ← /dev/mapper/vg0-swap ← /dev/sda3",
    ]
    assert not disks["/dev/sdb"].system
    root = next(s for s in stacked if s.path == "/dev/mapper/vg0-root")
    assert (root.kname_path, root.type, root.parents) == ("/dev/dm-0", "lvm", ["/dev/sda3"])
    assert root.mountpoints == ["/"]
    assert "/dev/vg0/root" in root.aliases
    assert "/dev/mapper/vg0-root" not in root.aliases  # 표시 경로는 별칭에 겹치지 않는다


def test_md_raid1_marks_both_members() -> None:
    disks, stacked, _ = linux("linux_md_raid1.txt")
    assert disks["/dev/sda"].system_reasons == [
        "/ ← /dev/md0 ← /dev/sda1",
        "스왑 ← /dev/md1 ← /dev/sda2",
    ]
    assert disks["/dev/sdb"].system_reasons == [
        "/ ← /dev/md0 ← /dev/sdb1",
        "스왑 ← /dev/md1 ← /dev/sdb2",
    ]
    assert not disks["/dev/sdc"].system
    md0 = next(s for s in stacked if s.path == "/dev/md0")
    assert md0.parents == ["/dev/sda1", "/dev/sdb1"]  # 부모 둘(트리 양쪽에 나온다)
    assert "/dev/md/server:0" in md0.aliases


def test_luks_on_lvm_on_nvme() -> None:
    disks, stacked, _ = linux("linux_luks_lvm.txt")
    (disk,) = disks.values()
    luks = "/dev/mapper/luks-0a1b2c3d-4e5f-6a7b-8c9d-0e1f2a3b4c5d"
    assert disk.system_reasons[0] == f"/ ← /dev/mapper/fedora-root ← {luks} ← /dev/nvme0n1p3"
    assert f"스왑 ← /dev/mapper/fedora-swap ← {luks} ← /dev/nvme0n1p3" in disk.system_reasons
    assert [(s.path, s.type) for s in stacked][:2] == [
        (luks, "crypt"),
        ("/dev/mapper/fedora-root", "lvm"),
    ]
    assert disk.nvme is not None and [c.path for c in disk.nvme.controllers] == ["/dev/nvme0"]


def test_old_lsblk_without_path_column() -> None:
    disks, stacked, warnings = linux("linux_old_lsblk.txt")
    assert warnings == []
    sda = disks["/dev/sda"]
    assert sda.size == 256060514304  # 값이 문자열이어도 읽는다
    assert sda.system_reasons == [
        "/ ← /dev/mapper/ubuntu--vg-root ← /dev/sda2",
        "/boot/efi ← /dev/sda1",
        "스왑 ← /dev/mapper/ubuntu--vg-swap_1 ← /dev/sda2",
    ]
    assert [s.path for s in stacked] == [
        "/dev/mapper/ubuntu--vg-root",
        "/dev/mapper/ubuntu--vg-swap_1",
    ]
    assert disks["/dev/sdb"].bus == "usb"


def test_bcache_marks_backing_and_cache_disks() -> None:
    # TYPE이 disk여도 부모가 있으면(bcache0, drbd0 등) 쌓인 장치다. 맨 위 디스크까지 올라간다.
    disks, stacked, warnings = linux("linux_bcache.txt")
    assert warnings == []  # zram 스왑은 디스크가 없어 경고하지 않는다
    assert list(disks) == ["/dev/sdb", "/dev/sdc", "/dev/nvme0n1"]
    assert disks["/dev/sdb"].system_reasons == ["/ ← /dev/bcache0"]
    assert disks["/dev/nvme0n1"].system_reasons == ["/ ← /dev/bcache0 ← /dev/nvme0n1p1"]
    assert not disks["/dev/sdc"].system
    assert [p.path for p in disks["/dev/nvme0n1"].partitions] == ["/dev/nvme0n1p1"]
    (bcache,) = stacked
    assert (bcache.path, bcache.type) == ("/dev/bcache0", "disk")
    assert (bcache.parents, bcache.mountpoints) == (["/dev/sdb", "/dev/nvme0n1p1"], ["/"])


def test_root_that_reaches_no_disk_is_a_warning() -> None:
    devices = [
        {"name": "loop0", "type": "loop", "maj:min": "7:0"},
        {"name": "zram0", "type": "disk", "maj:min": "251:0"},
        {"name": "sda", "type": "disk", "maj:min": "8:0"},
    ]
    text = "\n".join(
        [
            "@@lsblk",
            json.dumps({"blockdevices": devices}),
            "@@mountinfo",
            "28 1 7:0 / / ro,relatime shared:1 - squashfs /dev/loop0 ro",
            "@@swaps",
            "Filename\tType\tSize\tUsed\tPriority",
            "/dev/zram0 partition 8388604 0 100",
            "@@end",
        ]
    )
    disks, _, warnings = parse_linux(text)
    assert [d.path for d in disks] == ["/dev/sda"]
    assert not disks[0].system
    assert warnings == [
        "/의 장치 /dev/loop0를 디스크까지 따라가지 못해 시스템 디스크를 판별하지 못했다"
    ]


def _replace_section(text: str, name: str, body: str) -> str:
    return re.sub(rf"@@{name}\n.*?(?=\n@@)", f"@@{name}\n{body}", text, count=1, flags=re.S)


SATA = (DATA / "linux_sata.txt").read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("output", "detail"),
    [
        ("@@lsblk\n@@failed\nsh: 1: lsblk: not found\n@@mountinfo\n", "sh: 1: lsblk: not found"),
        (
            "@@lsblk\n@@failed\nlsblk: invalid option -- 'J'\nUsage: lsblk [options]\n@@end\n",
            "lsblk: invalid option -- 'J'",
        ),
        # 예전 순서(오류 출력 뒤 @@failed)도 읽는다.
        ("@@lsblk\nsh: 1: lsblk: not found\n@@failed\n@@mountinfo\n", "sh: 1: lsblk: not found"),
    ],
)
def test_missing_or_old_lsblk_is_an_error(output: str, detail: str) -> None:
    with pytest.raises(DiskParseError, match=r"util-linux 2\.27") as raised:
        parse_linux(output)
    assert str(raised.value).endswith(f": {detail}")


def _shell() -> str:
    if sys.platform != "win32":
        return shutil.which("sh") or pytest.skip("sh가 없다")
    found = find_git_bash()
    return found[0] if found else pytest.skip("Git Bash가 없다")


@pytest.mark.parametrize(
    ("fake", "result"),
    [
        # PATH 열을 모르는 옛 lsblk가 경고를 stderr에 내도 JSON에 섞지 않는다.
        (
            'case "$*" in *PATH*) echo "lsblk: unknown column: PATH" >&2; exit 1;; esac\n'
            'echo "lsblk: warning: odd" >&2\n'
            'echo \'{"blockdevices": [{"name": "sda", "type": "disk"}]}\'\n',
            ["/dev/sda"],
        ),
        # 두 번 다 실패하면 두 번째의 오류 출력이 오류 문구에 남는다.
        (
            'echo "lsblk: failed to access sysfs directory: /sys/dev/block" >&2; exit 32\n',
            "lsblk: failed to access sysfs directory: /sys/dev/block",
        ),
        (None, "lsblk: "),  # lsblk가 없다(셸의 "not found" 문구)
    ],
)
def test_lsblk_fallback_in_a_real_shell(
    tmp_path: Path, fake: str | None, result: list[str] | str
) -> None:
    shell = _shell()
    if fake is not None:
        (tmp_path / "lsblk").write_text(f"#!/bin/sh\n{fake}", encoding="utf-8", newline="\n")
        (tmp_path / "lsblk").chmod(0o755)
    # lsblk 구획만 돌린다(읽기 전용 스크립트지만 이 기계의 장치 목록은 보지 않는다).
    script = LINUX_SCRIPT.split("echo @@mountinfo")[0] + "echo @@end\n"
    env = dict(os.environ, PATH=str(tmp_path))
    run = subprocess.run(
        [shell, "-c", script], capture_output=True, text=True, env=env, timeout=60, check=False
    )
    if isinstance(result, list):
        disks, _, _ = parse_linux(run.stdout)
        assert [d.path for d in disks] == result
    else:
        with pytest.raises(DiskParseError) as raised:
            parse_linux(run.stdout)
        assert result in str(raised.value)


def test_output_without_lsblk_section_is_an_error() -> None:
    with pytest.raises(DiskParseError):
        parse_linux("bash: sh: command not found\n")


def test_unreadable_mountinfo_is_a_warning() -> None:
    disks, _, warnings = parse_linux(_replace_section(SATA, "mountinfo", "@@failed"))
    assert warnings == ["/proc/self/mountinfo를 읽지 못해 시스템 디스크 판별이 빠졌을 수 있다"]
    assert not any(disk.system for disk in disks)


def test_truncated_output_is_a_warning() -> None:
    _, _, warnings = parse_linux(SATA.split("@@nvme")[0])
    assert warnings == ["조회 출력이 끝까지 오지 않아 일부 정보가 빠졌을 수 있다"]


def test_root_on_an_unlisted_device_is_a_warning() -> None:
    zfs = "28 1 0:25 / / rw,relatime shared:1 - zfs rpool/ROOT/ubuntu rw,xattr,posixacl"
    disks, _, warnings = parse_linux(_replace_section(SATA, "mountinfo", zfs))
    assert warnings == [
        "/의 장치 rpool/ROOT/ubuntu를 목록에서 찾지 못해 시스템 디스크를 판별하지 못했다"
    ]
    assert not any(disk.system for disk in disks)


def test_btrfs_root_is_found_by_source_name() -> None:
    # btrfs는 mountinfo의 maj:min이 익명 장치(0:N)라 원본 이름으로 찾는다.
    btrfs = "28 1 0:27 /@ / rw,relatime shared:1 - btrfs /dev/sdb1 rw,ssd,subvol=/@"
    disks, _, warnings = parse_linux(_replace_section(SATA, "mountinfo", btrfs))
    assert warnings == []
    assert [d.path for d in disks if d.system] == ["/dev/sdb"]


# --- Windows ---


def _windows(disks: Any, partitions: Any = (), warnings: Any = ()) -> str:
    return json.dumps({"disks": disks, "partitions": partitions, "warnings": warnings})


DISK0 = {
    "Number": 0,
    "FriendlyName": "CT250P2SSD8",
    "Model": "CT250P2SSD8",
    "SerialNumber": "6479_A749_C000_0247.",
    "BusType": "NVMe",
    "Size": 250059350016,
    "IsBoot": False,
    "IsSystem": False,
    "UniqueId": "eui.6479A749C0000247",
}
DISK1 = {
    "Number": 1,
    "FriendlyName": "Samsung SSD 990 EVO Plus 1TB",
    "Model": "Samsung SSD 990 EVO Plus 1TB",
    "SerialNumber": None,
    "BusType": "NVMe",
    "Size": 1000204886016,
    "IsBoot": True,
    "IsSystem": True,
    "UniqueId": "eui.0025384141400001",
}


def _part(disk: int, number: int, letter: Any = "", boot: bool = False) -> dict[str, Any]:
    return {
        "DiskNumber": disk,
        "PartitionNumber": number,
        "DriveLetter": letter,
        "IsBoot": boot,
        "IsSystem": False,
        "Size": 1048576,
        "Type": "Basic",
    }


def test_windows_disks_partitions_and_boot_disk() -> None:
    parts = [_part(1, 1), _part(1, 4, "C", boot=True), _part(0, 1, "E")]
    disks, stacked, warnings = parse_windows(_windows([DISK1, DISK0], parts))
    assert (stacked, warnings) == ([], [])
    assert [d.path for d in disks] == [r"\\.\PhysicalDrive0", r"\\.\PhysicalDrive1"]
    d0, d1 = disks
    assert (d0.number, d0.model, d0.serial, d0.bus, d0.wwn) == (
        0,
        "CT250P2SSD8",
        "6479_A749_C000_0247.",
        "NVMe",
        "eui.6479A749C0000247",
    )
    assert d0.aliases == ["disk:0"]
    assert d0.gitbash_path == "/dev/sda"
    assert not d0.system
    (e,) = d0.partitions
    assert (e.path, e.drive_letter, e.aliases, e.gitbash_path) == (
        "disk:0:p1",
        "E:",
        [r"\\.\E:"],
        "/dev/sda1",
    )
    assert d1.system
    assert d1.system_reasons == ["부팅 디스크(IsBoot, C:)", "시스템 디스크(IsSystem)"]
    assert [p.path for p in d1.partitions] == ["disk:1:p1", "disk:1:p4"]
    assert d1.partitions[0].drive_letter is None


@pytest.mark.parametrize(
    "payload",
    [
        # 항목이 하나면 PowerShell이 배열 대신 객체로 직렬화할 수 있다
        {"disks": DISK0, "partitions": _part(0, 1, "E"), "warnings": None},
        # 옛 직렬화: {"value": [...], "Count": n}
        {
            "disks": {"value": [DISK0], "Count": 1},
            "partitions": {"value": [_part(0, 1, "E")], "Count": 1},
            "warnings": [],
        },
    ],
)
def test_windows_single_items_and_old_serialization(payload: dict[str, Any]) -> None:
    disks, _, warnings = parse_windows(json.dumps(payload))
    assert warnings == []
    (disk,) = disks
    assert disk.path == r"\\.\PhysicalDrive0"
    assert [p.drive_letter for p in disk.partitions] == ["E:"]


def test_windows_partition_flags_alone_identify_system_disks() -> None:
    parts = [_part(0, 1, boot=True), dict(_part(2, 1), IsSystem=True)]
    disks, _, _ = parse_windows(_windows([DISK0, dict(DISK0, Number=2)], parts))
    assert all(d.system for d in disks)
    assert [d.system_reasons for d in disks] == [
        ["부팅 디스크(IsBoot)"],
        ["시스템 디스크(IsSystem)"],
    ]


def test_windows_missing_drive_letters() -> None:
    parts = [_part(0, 1, None), _part(0, 2, "\u0000"), _part(0, 3, " ")]
    (disk,), _, _ = parse_windows(_windows([DISK0], parts))
    assert [p.drive_letter for p in disk.partitions] == [None, None, None]
    assert all(p.aliases == [] for p in disk.partitions)


def test_windows_partition_failure_is_a_warning() -> None:
    text = _windows([DISK0], [], ["Access to a CIM resource was not available to the client."])
    (disk,), _, warnings = parse_windows(text)
    assert disk.partitions == []
    assert warnings == [
        "Get-Partition이 실패해 파티션·드라이브 문자 없이 디스크만 보인다: "
        "Access to a CIM resource was not available to the client."
    ]


def test_windows_escaped_text_and_fallbacks() -> None:
    # 스크립트는 ASCII 밖 글자를 \uXXXX로 내보낸다. 모델이 비면 FriendlyName을 쓴다.
    raw = dict(DISK0, Model="", FriendlyName="삼성 SSD", Number=27, Size="1024", IsBoot="True")
    text = _windows([raw]).replace("삼성", "\\uc0bc\\uc131")
    assert text.isascii()
    (disk,), _, _ = parse_windows("\ufeff" + text + "\r\n")
    assert disk.model == "삼성 SSD"
    assert disk.size == 1024
    assert disk.gitbash_path == "/dev/sdab"
    assert disk.system_reasons == ["부팅 디스크(IsBoot)"]


@pytest.mark.parametrize(
    "before",
    [
        "",
        "\ufeff",
        "Loading personal and system profiles took 812ms.\r\n",
        # 표지 앞의 JSON 꼴 출력은 무시한다(마지막 표지 뒤만 읽는다).
        '{"disks": [], "partitions": [], "warnings": []}\n@@json\nWARNING: x\n',
        "\ufeffprofile\n",
    ],
)
def test_windows_output_after_the_json_marker(before: str) -> None:
    assert "\n'@@json'\n" in WINDOWS_SCRIPT
    (disk,), _, _ = parse_windows(f"{before}@@json\r\n{_windows([DISK0])}\r\n")
    assert disk.path == r"\\.\PhysicalDrive0"


@pytest.mark.parametrize("text", ["", "not json", "[]", '{"disks": ', "Get-Disk : Access denied"])
def test_windows_unparsable_output_is_an_error(text: str) -> None:
    with pytest.raises(DiskParseError):
        parse_windows(text)
