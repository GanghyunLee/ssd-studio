"""디스크 목록으로 보강한 같은 장치 판정과 시스템 디스크 (docs 7.3), 그 정책 반영(`decide`)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from ssd_studio.agent.command_policy import decide
from ssd_studio.models import Disk, DiskInventory, NvmeController, NvmeInfo
from ssd_studio.safety import CommandRisk, DeviceOp, Hop
from ssd_studio.safety.devices import DiskIndex, covers, system_disk
from ssd_studio.services.disks import parse_linux, parse_windows

from .test_device_covers import COVERED, NOT_COVERED

DATA = Path(__file__).parent / "data" / "disks"


def linux_index(name: str) -> DiskIndex:
    disks, stacked, warnings = parse_linux((DATA / name).read_text(encoding="utf-8"))
    inventory = DiskInventory(
        environment_id="bash", machine="local", platform="linux", disks=disks, stacked=stacked
    )
    assert warnings == []
    return DiskIndex(inventory)


# 실제 스모크에서 본 Windows 기계(디스크 1이 부팅 디스크, 디스크 3의 파티션 2가 E:)
WINDOWS = json.dumps(
    {
        "disks": [
            {
                "Number": n,
                "Model": m,
                "SerialNumber": s,
                "UniqueId": f"eui.000{n}",
                "IsBoot": n == 1,
                "IsSystem": n == 1,
            }
            for n, m, s in [
                (0, "CT250P2SSD8", "6479_A749_C000_0247."),
                (1, "Samsung SSD 990 EVO Plus 1TB", None),
                (2, "Samsung SSD 850 PRO 256GB", "S251NX0H123456"),
                (3, "Samsung SSD 870 EVO 1TB", "S6PTNM0T123456"),
            ]
        ],
        "partitions": [
            {"DiskNumber": 1, "PartitionNumber": 4, "DriveLetter": "C", "IsBoot": True},
            {"DiskNumber": 2, "PartitionNumber": 1, "DriveLetter": "D"},
            {"DiskNumber": 3, "PartitionNumber": 2, "DriveLetter": "E"},
        ],
        "warnings": [],
    }
)


def windows_index(*, gitbash: bool = False) -> DiskIndex:
    disks, _, _ = parse_windows(WINDOWS)
    inventory = DiskInventory(
        environment_id="powershell", machine="local", platform="windows", disks=disks
    )
    return DiskIndex(inventory, gitbash=gitbash)


ERROR_INDEX = DiskIndex(DiskInventory(environment_id="bash", machine="local", error="lsblk가 없다"))


# --- 목록이 없거나 오류면 문자열 규칙 그대로 ---


@pytest.mark.parametrize(("designated", "target"), COVERED)
@pytest.mark.parametrize("disks", [None, ERROR_INDEX])
def test_without_a_usable_list_strings_decide(
    designated: str, target: str, disks: DiskIndex | None
) -> None:
    assert covers(designated, target, disks, aliases=True)


@pytest.mark.parametrize(("designated", "target"), NOT_COVERED)
@pytest.mark.parametrize("disks", [None, ERROR_INDEX])
def test_without_a_usable_list_strings_refuse(
    designated: str, target: str, disks: DiskIndex | None
) -> None:
    # 형식이 이상해도 문자열이 같으면 같은 장치다(`test_device_covers`와 같다).
    assert covers(designated, target, disks, aliases=True) is (designated == target)


def test_error_list_has_no_system_disk() -> None:
    assert system_disk("/dev/sda", ERROR_INDEX) is None
    assert system_disk("/dev/sda", None) is None


# --- 별칭 대응 (aliases=True일 때만) ---

CT_BY_ID = "/dev/disk/by-id/ata-CT1000MX500SSD1_2219E5F1A2B3"


@pytest.mark.parametrize(
    ("designated", "target"),
    [
        (CT_BY_ID, "/dev/sdb"),
        (CT_BY_ID, "/dev/sdb1"),
        ("/dev/sdb", f"{CT_BY_ID}-part1"),
        (
            "/dev/disk/by-id/wwn-0x500a0751e5f1a2b3",
            "/dev/disk/by-path/pci-0000:00:17.0-ata-2-part1",
        ),
        ("/dev/disk/by-path/pci-0000:00:17.0-ata-2", "/dev/sdb1"),
    ],
)
def test_aliases_cover_the_same_device(designated: str, target: str) -> None:
    index = linux_index("linux_sata.txt")
    assert covers(designated, target, index, aliases=True)
    assert not covers(designated, target, index)  # aliases=False면 문자열 규칙만
    assert not covers(designated, target)


@pytest.mark.parametrize(
    ("designated", "target"),
    [
        (f"{CT_BY_ID}-part1", "/dev/sdb"),  # 반대 방향
        ("/dev/sdb1", CT_BY_ID),
        (CT_BY_ID, "/dev/sda"),
        (CT_BY_ID, "/dev/disk/by-id/ata-Samsung_SSD_860_EVO_500GB_S3Z1NB0K123456A"),
        ("/dev/disk/by-id/unknown", "/dev/sdb"),  # 목록에 없는 이름
        (CT_BY_ID, "/dev/disk/by-id/unknown"),
        (CT_BY_ID, "/dev/sr0"),  # 목록에서 뺀 장치
    ],
)
def test_aliases_do_not_widen_beyond_the_device(designated: str, target: str) -> None:
    assert not covers(designated, target, linux_index("linux_sata.txt"), aliases=True)


def test_stacked_devices_need_every_parent() -> None:
    lvm = linux_index("linux_lvm.txt")
    assert covers("/dev/sda", "/dev/mapper/vg0-root", lvm, aliases=True)
    assert covers("/dev/sda3", "/dev/vg0/root", lvm, aliases=True)
    assert covers("/dev/sda", "/dev/dm-1", lvm, aliases=True)
    assert not covers("/dev/sdb", "/dev/mapper/vg0-root", lvm, aliases=True)
    assert not covers("/dev/sda2", "/dev/mapper/vg0-root", lvm, aliases=True)
    assert not covers("/dev/mapper/vg0-root", "/dev/sda3", lvm, aliases=True)

    md = linux_index("linux_md_raid1.txt")
    assert not covers("/dev/sda", "/dev/md0", md, aliases=True)  # 다른 쪽 미러가 지정 밖
    assert covers(["/dev/sda", "/dev/sdb"], "/dev/md0", md, aliases=True)
    assert covers(["/dev/sda1", "/dev/sdb1"], "/dev/md/server:0", md, aliases=True)
    assert not covers(["/dev/sda1", "/dev/sdb1"], "/dev/md1", md, aliases=True)

    luks = linux_index("linux_luks_lvm.txt")
    assert covers("/dev/nvme0n1", "/dev/fedora/home", luks, aliases=True)
    assert covers("/dev/nvme0", "/dev/mapper/fedora-home", luks, aliases=True)


def test_windows_disk_and_its_drive_letter() -> None:
    index = windows_index()
    assert covers("disk:3", "E:", index, aliases=True)
    assert covers(r"\\.\PhysicalDrive3", r"\\.\E:", index, aliases=True)
    assert covers("disk:3", "disk:3:p2", index, aliases=True)
    assert covers(r"\\.\physicaldrive3", "e:", index, aliases=True)
    assert not covers("disk:3", "E:", index)
    assert not covers("E:", "disk:3", index, aliases=True)  # 반대 방향
    assert not covers("disk:2", "E:", index, aliases=True)
    assert not covers("disk:3", "F:", index, aliases=True)  # 목록에 없는 글자


def test_gitbash_names_only_with_a_gitbash_index() -> None:
    plain, gitbash = windows_index(), windows_index(gitbash=True)
    assert covers("disk:3", "/dev/sdd2", gitbash, aliases=True)
    assert covers("/dev/sdd", "E:", gitbash, aliases=True)
    assert not covers("disk:3", "/dev/sdd2", plain, aliases=True)
    assert not covers("/dev/sdd", "E:", plain, aliases=True)
    assert not covers("disk:3", "/dev/sdc1", gitbash, aliases=True)


# --- multipath 교정 (목록이 있으면 언제나) ---


def test_controller_rule_follows_sysfs_with_native_multipath() -> None:
    index = linux_index("linux_nvme_multipath.txt")
    assert index.multipath
    # 문자열 규칙은 /dev/nvme1 → /dev/nvme1n1이라 보지만, 목록에서 nvme1은 nvme0n1로 간다.
    assert covers("/dev/nvme1", "/dev/nvme1n1")
    assert not covers("/dev/nvme1", "/dev/nvme1n1", index)
    assert not covers("/dev/nvme1", "/dev/nvme1n1p2", index, aliases=True)
    assert not covers("/dev/nvme0", "/dev/nvme0n1", index)
    assert not covers("/dev/nvme1", "/dev/ng1n1", index)  # 문자 장치 번호도 믿을 수 없다
    # 별칭 대응을 쓰면 실제 경로로 포함한다.
    assert covers("/dev/nvme1", "/dev/nvme0n1", index, aliases=True)
    assert covers("/dev/nvme2", "/dev/nvme0n1p1", index, aliases=True)
    assert not covers("/dev/nvme1", "/dev/nvme0n1", index)
    # 컨트롤러 규칙이 아닌 판정은 바뀌지 않는다.
    assert covers("/dev/nvme0n1", "/dev/nvme0n1p1", index)
    assert covers("/dev/nvme1", "/dev/nvme1", index)


def test_controller_rule_kept_without_multipath() -> None:
    index = linux_index("linux_nvme_root.txt")
    assert not index.multipath
    assert covers("/dev/nvme1", "/dev/nvme1n1", index)
    assert covers("/dev/nvme1", "/dev/nvme1n1p1", index)
    assert covers("/dev/nvme1", "/dev/ng1n1", index)
    assert not covers("/dev/nvme1", "/dev/nvme0n1", index, aliases=True)
    assert covers("/dev/nvme1", "/dev/nvme1n2", index)  # 목록에 없는 네임스페이스는 문자열 규칙


# --- 시스템 디스크 ---

SDA_REASON = "/dev/sda: / ← /dev/sda2; /boot/efi ← /dev/sda1"


@pytest.mark.parametrize(
    "target",
    [
        "/dev/sda",
        "/dev/sda1",
        "/dev/disk/by-id/ata-Samsung_SSD_860_EVO_500GB_S3Z1NB0K123456A-part2",
        "/dev/disk/by-id/wwn-0x5002538e40a1b2c3",
        "/dev/sda7",  # 목록 뒤에 생긴 파티션: 문자열 규칙으로 본다
    ],
)
def test_system_disk_and_its_names(target: str) -> None:
    assert system_disk(target, linux_index("linux_sata.txt")) == SDA_REASON


@pytest.mark.parametrize("target", ["/dev/sdb", "/dev/sdb1", CT_BY_ID, "/dev/sdz", "/dev/sr0"])
def test_not_a_system_disk(target: str) -> None:
    assert system_disk(target, linux_index("linux_sata.txt")) is None


def test_system_disk_through_stacks_and_controllers() -> None:
    lvm = linux_index("linux_lvm.txt")
    for target in ("/dev/mapper/vg0-root", "/dev/vg0/swap", "/dev/dm-0", "/dev/sda3"):
        assert (reason := system_disk(target, lvm)) is not None
        assert reason.startswith("/dev/sda: / ← /dev/mapper/vg0-root ← /dev/sda3")
    assert system_disk("/dev/sdb", lvm) is None

    md = linux_index("linux_md_raid1.txt")
    assert (reason := system_disk("/dev/md0", md)) is not None and reason.startswith("/dev/sda:")
    assert system_disk("/dev/sdb2", md) is not None
    assert system_disk("/dev/sdc", md) is None

    multipath = linux_index("linux_nvme_multipath.txt")
    assert (reason := system_disk("/dev/nvme0", multipath)) is not None  # nvme1n1로 가는 컨트롤러
    assert reason.startswith("/dev/nvme1n1: / ← /dev/nvme1n1p2")
    assert system_disk("/dev/nvme1n1p2", multipath) == reason
    assert system_disk("/dev/nvme1", multipath) is None
    assert system_disk("/dev/nvme0n1", multipath) is None


def test_windows_system_disk() -> None:
    reason = r"\\.\PhysicalDrive1: 부팅 디스크(IsBoot, C:); 시스템 디스크(IsSystem)"
    plain, gitbash = windows_index(), windows_index(gitbash=True)
    for target in ("C:", "c:", r"\\.\C:", "disk:1", r"\\.\PhysicalDrive1", "disk:1:p4"):
        assert system_disk(target, plain) == reason, target
    assert system_disk("/dev/sdb4", gitbash) == reason
    assert system_disk("/dev/sdb", gitbash) == reason
    assert system_disk("/dev/sdb9", gitbash) == reason  # 목록에 없는 파티션: 문자열 규칙
    assert system_disk("/dev/sdb", plain) is None  # Git Bash가 아니면 그 이름을 모른다
    assert system_disk("E:", plain) is None
    assert system_disk("disk:3", plain) is None


def test_identity() -> None:
    sata = linux_index("linux_sata.txt")
    assert sata.identity("/dev/sdb1") == (("CT1000MX500SSD1", "2219E5F1A2B3"),)
    assert sata.identity(CT_BY_ID) == sata.identity("/dev/sdb")
    assert sata.identity("/dev/sdz") is None
    md = linux_index("linux_md_raid1.txt")
    assert md.identity("/dev/md0") == (
        ("KINGSTON SA400S37240G", "50026B7782A1B2C3"),
        ("KINGSTON SA400S37240G", "50026B7782D4E5F6"),
    )
    multipath = linux_index("linux_nvme_multipath.txt")
    assert multipath.identity("/dev/nvme2") == (("KCM6XRUL3T84", "X1A0A0B1C2D3"),)
    # 일련번호가 없으면 UniqueId로 식별한다.
    windows = windows_index()
    assert windows.identity("C:") == (("Samsung SSD 990 EVO Plus 1TB", "eui.0001"),)
    assert windows.identity("disk:3") == (("Samsung SSD 870 EVO 1TB", "S6PTNM0T123456"),)


# --- decide ---


def _risk(*targets: str, hops: tuple[Hop, ...] = ()) -> CommandRisk:
    return CommandRisk((DeviceOp("nvme format", "포맷", targets),), hops)


def test_system_disk_target_always_asks() -> None:
    sata = linux_index("linux_sata.txt")
    decision = decide(_risk("/dev/sda"), "test", ("/dev/sda",), sata)
    assert decision.force
    assert not decision.designation_used
    assert decision.covered == frozenset({"/dev/sda"})
    assert decision.system == frozenset({"/dev/sda"})
    assert decision.system_reasons == (SDA_REASON,)
    # 시스템 디스크가 아닌 지정 대상은 그대로 묻지 않는다.
    assert not decide(_risk("/dev/sdb1"), "test", ("/dev/sdb",), sata).force
    for role in ("dev", None):
        assert decide(_risk("/dev/sda1"), role, None, sata).system_reasons == (SDA_REASON,)  # type: ignore[arg-type]
    # 파괴적이 아니면 force가 없다(시스템 디스크여도).
    assert not decide(CommandRisk(), "test", ("/dev/sda",), sata).force
    # 목록이 없으면 지금처럼 문자열 규칙만 본다.
    assert not decide(_risk("/dev/sda"), "test", ("/dev/sda",)).force


def test_aliases_flag_and_hops() -> None:
    sata = linux_index("linux_sata.txt")
    risk = _risk("/dev/sdb1")
    assert decide(risk, "test", (CT_BY_ID,), sata).force
    allowed = decide(risk, "test", (CT_BY_ID,), sata, aliases=True)
    assert not allowed.force and allowed.covered == frozenset({"/dev/sdb1"})
    # hop이 있으면 안쪽 이름은 이 목록의 이름이 아닐 수 있어 별칭 대응을 쓰지 않는다.
    inner = Hop("container", "docker exec", False)
    assert decide(_risk("/dev/sdb1", hops=(inner,)), "test", (CT_BY_ID,), sata, aliases=True).force
    # 시스템 디스크 판정은 hop이 있어도 한다.
    assert decide(_risk("/dev/sda", hops=(inner,)), "test", None, sata).system_reasons


# --- 리뷰 후속: 문자 장치, 지정한 시스템 장치, multipath에서 모르는 이름, 쌓인 disk ---


def test_nvme_char_device_is_its_namespace() -> None:
    nvme = linux_index("linux_nvme_root.txt")
    reason = system_disk("/dev/nvme0n1", nvme)
    assert reason is not None
    assert system_disk("/dev/ng0n1", nvme) == reason
    assert system_disk("/dev/ng1n1", nvme) is None
    decision = decide(_risk("/dev/ng0n1"), "test", ("/dev/nvme0",), nvme)
    assert decision.force and decision.system_reasons == (reason,)


def test_char_device_with_native_multipath_checks_every_candidate() -> None:
    # 서브시스템 0의 nvme0n1(테스트 SSD)은 컨트롤러 nvme1·nvme2로, 서브시스템 1의 nvme1n1(부팅
    # 디스크)은 컨트롤러 nvme0으로 간다. ngXnY의 X는 서브시스템(머리 장치)일 수도 컨트롤러(경로별
    # 장치)일 수도 있다.
    multipath = linux_index("linux_nvme_multipath.txt")
    boot = system_disk("/dev/nvme1n1", multipath)
    assert boot is not None
    assert system_disk("/dev/ng0n1", multipath) == boot  # 컨트롤러 nvme0의 경로 → nvme1n1
    assert system_disk("/dev/ng1n1", multipath) == boot  # 서브시스템 1의 머리 장치
    assert system_disk("/dev/ng2n1", multipath) is None  # nvme2n1은 없고 nvme2는 nvme0n1로 간다
    # 컨트롤러 규칙으로는 포함하지 않는다. 문자열이 같을 때만 포함한다.
    for designated in ("/dev/nvme0", "/dev/nvme1", "/dev/nvme2", "/dev/nvme0n1", "/dev/nvme1n1"):
        for target in ("/dev/ng0n1", "/dev/ng1n1", "/dev/ng2n1"):
            assert not covers(designated, target, multipath, aliases=True), (designated, target)
    assert covers("/dev/ng2n1", "/dev/ng2n1", multipath)
    decision = decide(_risk("/dev/ng0n1"), "test", ("/dev/ng0n1",), multipath)
    assert decision.covered == frozenset({"/dev/ng0n1"})
    assert decision.force and decision.system_reasons == (boot,)


def test_char_device_is_not_mapped_by_number_with_multipath() -> None:
    # 서브시스템 0의 nvme0n1(시스템 디스크)로 컨트롤러 nvme0·nvme1이 간다(nvme1은 번호가 어긋남).
    controllers = [NvmeController(path=f"/dev/nvme{n}") for n in (0, 1)]
    disk = Disk(
        path="/dev/nvme0n1",
        nvme=NvmeInfo(controllers=controllers),
        system=True,
        system_reasons=["/ ← /dev/nvme0n1p2"],
    )
    index = DiskIndex(
        DiskInventory(environment_id="bash", machine="local", platform="linux", disks=[disk])
    )
    assert index.multipath
    assert covers("/dev/nvme0", "/dev/nvme0n1", index)  # 블록 장치는 경로로 본다
    assert not covers("/dev/nvme0", "/dev/ng0n1", index)
    assert system_disk("/dev/ng1n1", index) == "/dev/nvme0n1: / ← /dev/nvme0n1p2"  # 경로별 장치
    assert system_disk("/dev/ng0n2", index) is None


def test_designated_system_device_forces_a_prompt() -> None:
    nvme = linux_index("linux_nvme_root.txt")
    # 목록 뒤에 생긴 네임스페이스는 그 자체로는 시스템 디스크인지 모르지만, 그것을 포함하는
    # 지정 장치(컨트롤러 nvme0)가 시스템 디스크로 간다.
    assert system_disk("/dev/nvme0n2", nvme) is None
    decision = decide(_risk("/dev/nvme0n2"), "test", ("/dev/nvme0",), nvme)
    assert decision.covered == frozenset({"/dev/nvme0n2"})
    assert decision.force
    assert decision.system == frozenset({"/dev/nvme0n2"})
    assert decision.system_reasons == (system_disk("/dev/nvme0", nvme),)
    # 대상을 포함하지 않는 지정 장치는 보지 않는다.
    assert not decide(_risk("/dev/nvme1n1"), "test", ("/dev/nvme0", "/dev/nvme1"), nvme).force


def test_unlisted_controller_reaching_a_system_namespace() -> None:
    text = (DATA / "linux_nvme_root.txt").read_text(encoding="utf-8")
    disks, stacked, _ = parse_linux(text.split("@@nvme")[0] + "@@nvme\n@@end\n")
    index = DiskIndex(
        DiskInventory(environment_id="bash", machine="local", disks=disks, stacked=stacked)
    )
    assert index.key("/dev/nvme0") is None  # sysfs가 없어 컨트롤러를 모른다
    assert (reason := system_disk("/dev/nvme0", index)) is not None
    assert reason.startswith("/dev/nvme0n1: ")
    assert system_disk("/dev/nvme1", index) is None


@pytest.mark.parametrize(
    ("designated", "target"),
    [
        ("/dev/nvme5", "/dev/nvme5n1"),  # 컨트롤러도 네임스페이스도 모른다
        ("/dev/nvme1", "/dev/nvme1n7"),  # 아는 컨트롤러, 모르는 네임스페이스
        ("/dev/nvme1", "/dev/nvme1n7p1"),
        ("/dev/nvme5", "/dev/ng5n1"),
    ],
)
def test_multipath_with_unknown_names_asks(designated: str, target: str) -> None:
    multipath = linux_index("linux_nvme_multipath.txt")
    assert covers(designated, target)
    assert not covers(designated, target, multipath)
    assert not covers(designated, target, multipath, aliases=True)
    # multipath가 아니면 모르는 이름은 문자열 규칙 그대로다.
    assert covers(designated, target, linux_index("linux_nvme_root.txt"))


def test_stacked_disk_type_device_reaches_both_disks() -> None:
    bcache = linux_index("linux_bcache.txt")
    for target in ("/dev/sdb", "/dev/nvme0n1", "/dev/nvme0n1p1", "/dev/nvme0", "/dev/bcache0"):
        assert system_disk(target, bcache) is not None, target
    assert system_disk("/dev/sdc", bcache) is None
    by_uuid = "/dev/bcache/by-uuid/7d3e1a2b-4c5d-4e6f-8a9b-0c1d2e3f4a5b"
    assert bcache.key(by_uuid) == "/dev/bcache0"
    assert bcache.identity("/dev/bcache0") == (
        ("Samsung SSD 970 EVO Plus 500GB", "S4EWNX0R123456"),
        ("ST2000DM008-2FR102", "ZFL1A2B3"),
    )
    # 두 디스크를 다 지정해야 bcache0을 포함한다(별칭 대응).
    assert covers(("/dev/sdb", "/dev/nvme0n1"), "/dev/bcache0", bcache, aliases=True)
    assert not covers(("/dev/sdb",), "/dev/bcache0", bcache, aliases=True)
