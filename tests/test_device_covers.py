"""같은 장치 판정 `covers(designated, target)` (docs 7). 문자열만 본다."""

from __future__ import annotations

import pytest

from ssd_studio.safety.devices import covers

# (지정, 대상): 포함한다.
COVERED = [
    # 문자열이 같으면 같은 장치
    ("/dev/sdb", "/dev/sdb"),
    ("/dev/nvme1n1", "/dev/nvme1n1"),
    ("/dev/nvme1", "/dev/nvme1"),
    ("/dev/sg2", "/dev/sg2"),
    ("/dev/md0", "/dev/md0"),
    ("/dev/mapper/vg-lv", "/dev/mapper/vg-lv"),
    ("/dev/disk/by-id/nvme-Samsung_SSD_990_S7", "/dev/disk/by-id/nvme-Samsung_SSD_990_S7"),
    (r"\\.\E:", r"\\.\E:"),
    (r"\\.\HarddiskVolume3", r"\\.\HarddiskVolume3"),
    # Windows 꼴은 대소문자를 가리지 않는다
    (r"\\.\PhysicalDrive2", r"\\.\PhysicalDrive2"),
    (r"\\.\physicaldrive2", r"\\.\PhysicalDrive2"),
    (r"\\.\PHYSICALDRIVE2", r"\\.\PhysicalDrive2"),
    ("disk:2", "disk:2"),
    ("DISK:2", "disk:2"),
    ("Disk:2", "disk:2"),
    ("E:", "E:"),
    ("e:", "E:"),
    ("E:", "e:"),
    ("volume:3", "volume:3"),
    ("Volume:3", "volume:3"),
    # PhysicalDriveN과 disk:N은 같은 장치
    (r"\\.\PhysicalDrive2", "disk:2"),
    ("disk:2", r"\\.\PhysicalDrive2"),
    ("disk:2", r"\\.\physicaldrive2"),
    (r"\\?\PhysicalDrive2", "disk:2"),
    ("//./PhysicalDrive2", "disk:2"),
    ("disk:02", "disk:2"),
    ("disk:10", r"\\.\PhysicalDrive10"),
    # 디스크는 그 파티션을 포함한다
    ("/dev/sdb", "/dev/sdb1"),
    ("/dev/sdb", "/dev/sdb15"),
    ("/dev/sdab", "/dev/sdab3"),
    ("/dev/vda", "/dev/vda2"),
    ("/dev/xvdf", "/dev/xvdf1"),
    ("/dev/hdc", "/dev/hdc4"),
    ("/dev/mmcblk0", "/dev/mmcblk0p1"),
    # 네임스페이스는 그 파티션을 포함한다
    ("/dev/nvme1n1", "/dev/nvme1n1p2"),
    ("/dev/nvme1n1", "/dev/nvme1n1p10"),
    ("/dev/nvme10n2", "/dev/nvme10n2p1"),
    # 컨트롤러는 네임스페이스, 그 파티션, 문자 장치를 포함한다
    ("/dev/nvme1", "/dev/nvme1n1"),
    ("/dev/nvme1", "/dev/nvme1n2"),
    ("/dev/nvme1", "/dev/nvme1n1p3"),
    ("/dev/nvme1", "/dev/ng1n1"),
    ("/dev/nvme1", "/dev/ng1n12"),
    ("/dev/nvme0", "/dev/nvme0n1"),
    ("/dev/nvme12", "/dev/nvme12n1p1"),
]

# (지정, 대상): 포함하지 않는다.
NOT_COVERED = [
    # 반대 방향
    ("/dev/sdb1", "/dev/sdb"),
    ("/dev/nvme1n1p2", "/dev/nvme1n1"),
    ("/dev/nvme1n1", "/dev/nvme1"),
    ("/dev/ng1n1", "/dev/nvme1"),
    ("/dev/ng1n1", "/dev/nvme1n1"),
    ("/dev/mmcblk0p1", "/dev/mmcblk0"),
    # 네임스페이스는 문자 장치·다른 네임스페이스를 포함하지 않는다(계약 범위 밖)
    ("/dev/nvme1n1", "/dev/ng1n1"),
    ("/dev/nvme1n1", "/dev/nvme1n2"),
    ("/dev/nvme1n1", "/dev/nvme1n1p"),
    # 번호·글자가 이어지는 다른 장치
    ("/dev/sdb", "/dev/sdba"),
    ("/dev/sdb", "/dev/sdba1"),
    ("/dev/sdb", "/dev/sdc1"),
    ("/dev/sd", "/dev/sdb"),
    ("/dev/nvme1", "/dev/nvme10"),
    ("/dev/nvme1", "/dev/nvme10n1"),
    ("/dev/nvme1", "/dev/nvme11n1p1"),
    ("/dev/nvme1", "/dev/ng10n1"),
    ("/dev/nvme1", "/dev/nvme2n1"),
    ("/dev/nvme1n1", "/dev/nvme1n11p1"),
    ("/dev/nvme1n1", "/dev/nvme11n1p1"),
    ("/dev/mmcblk0", "/dev/mmcblk01"),
    ("/dev/mmcblk0", "/dev/mmcblk10p1"),
    # sg는 그 자신만
    ("/dev/sg2", "/dev/sg21"),
    ("/dev/sg2", "/dev/sg2p1"),
    ("/dev/sg2", "/dev/sdc"),
    # by-id, mapper, md는 문자열이 같을 때만
    ("/dev/disk/by-id/nvme-Samsung_SSD_990_S7", "/dev/nvme1n1"),
    ("/dev/disk/by-id/nvme-Samsung_SSD_990_S7", "/dev/disk/by-id/nvme-Samsung_SSD_990_S7-part1"),
    ("/dev/nvme1n1", "/dev/disk/by-id/nvme-Samsung_SSD_990_S7"),
    ("/dev/mapper/vg-lv", "/dev/dm-0"),
    ("/dev/md0", "/dev/md0p1"),
    ("/dev/md0", "/dev/md127"),
    ("/dev/md1", "/dev/md10"),
    # 경로 꼴이 다르면 같은 장치로 보지 않는다(정규화하지 않는다)
    ("/dev/sdb", "/dev//sdb1"),
    ("/dev/sdb", "/dev/./sdb1"),
    ("/dev/sdb", "/dev/SDB1"),
    ("/dev/sdb", "/dev/sdb1 "),
    ("/dev/sdb", "sdb1"),
    # Windows: 번호·종류가 다르면 다른 장치
    ("disk:2", "disk:20"),
    ("disk:2", "disk:3"),
    ("disk:2", r"\\.\PhysicalDrive20"),
    (r"\\.\PhysicalDrive1", "disk:10"),
    ("disk:2", "volume:2"),
    ("volume:2", "disk:2"),
    ("E:", "F:"),
    ("E:", r"\\.\E:"),
    (r"\\.\E:", "E:"),
    ("E:", "volume:5"),
    ("E:", "disk:5"),
    ("disk:2", "E:"),
    # 디스크는 그 위의 볼륨 문자를 알지 못한다(디스크 목록이 없다)
    (r"\\.\PhysicalDrive2", "E:"),
    # Windows와 posix는 섞이지 않는다
    ("disk:1", "/dev/sdb"),
    ("/dev/sdb", "disk:1"),
    ("E:", "/dev/sde"),
    # 형식이 이상한 값
    ("disk:", "disk:"),
    ("disk:x", "disk:X"),
    ("volume:", "volume:"),
    ("E", "E:"),
    ("EE:", "ee:"),
]


@pytest.mark.parametrize(("designated", "target"), COVERED)
def test_covers(designated: str, target: str) -> None:
    assert covers(designated, target)
    assert covers([designated], target)
    assert covers(("/dev/unrelated", designated), target)


@pytest.mark.parametrize(("designated", "target"), NOT_COVERED)
def test_does_not_cover(designated: str, target: str) -> None:
    if designated == target:
        # 형식이 이상해도 문자열이 같으면 같은 장치다.
        assert covers(designated, target)
        return
    assert not covers(designated, target)
    assert not covers([designated], target)


def test_unknown_forms_match_only_identical_strings() -> None:
    assert covers("disk:", "disk:")
    assert not covers("disk:", "DISK:")
    assert covers(
        "/dev/disk/by-path/pci-0000:01:00.0-nvme-1", "/dev/disk/by-path/pci-0000:01:00.0-nvme-1"
    )


def test_empty_values_cover_nothing() -> None:
    assert not covers("", "")
    assert not covers("", "/dev/sdb")
    assert not covers("/dev/sdb", "")
    assert not covers([], "/dev/sdb")
    assert not covers((), "")


def test_any_designated_device_may_cover() -> None:
    designated = ["/dev/nvme1n1", "disk:3", "/dev/sdc"]
    assert covers(designated, "/dev/nvme1n1p1")
    assert covers(designated, r"\\.\PhysicalDrive3")
    assert covers(designated, "/dev/sdc2")
    assert not covers(designated, "/dev/nvme1")
    assert not covers(designated, "/dev/sdb")
    # 문자열 하나는 장치 하나다(글자마다 나누지 않는다).
    assert not covers("/dev/sdb", "/")
    assert not covers("/dev/sdb", "b")


def test_never_raises_on_odd_input() -> None:
    for value in ["\x00", "\\", "//", "/dev/", "disk:99999999999999999999", "/dev/nvme", "::"]:
        covers(value, value)
        covers(value, "/dev/sdb")
        covers("/dev/sdb", value)
    assert covers("disk:99999999999999999999", r"\\.\PhysicalDrive99999999999999999999")
