"""같은 장치 판정 (docs 7). 테스트 SSD 지정이 분류기가 낸 대상을 포함하는지 본다.

순수 함수다. 장치 목록을 조회하지 않고 문자열만 본다. 그래서 이름이 다른 같은 장치(by-id 링크와
실제 노드, 파티션 번호가 바뀐 경우 등)는 알아보지 못하고 "포함하지 않음"(묻는 쪽)으로 떨어진다.

- 문자열이 같으면 같은 장치다. Windows 꼴(`\\\\.\\PhysicalDriveN`, `disk:N`, `E:`, `volume:N`)은
  대소문자를 가리지 않고, `\\\\.\\PhysicalDriveN`과 `disk:N`은 같은 장치다.
- 지정한 장치의 하위 장치도 포함한다.
  - 디스크 `/dev/sdb`(sd·hd·vd·xvd)는 그 파티션 `/dev/sdb1`을, `/dev/mmcblk0`은 `/dev/mmcblk0p1`을.
  - 네임스페이스 `/dev/nvme1n1`은 그 파티션 `/dev/nvme1n1p2`를.
  - 컨트롤러 `/dev/nvme1`은 `/dev/nvme1n*`, 그 파티션, 문자 장치 `/dev/ng1n*`를.
  - `/dev/sgN`은 그 자신만.
- 반대 방향은 포함하지 않는다(파티션이나 네임스페이스만 지정했으면 디스크·컨트롤러 작업은 묻는다).
- by-id, mapper, md 같은 그 밖의 경로는 문자열이 같을 때만 같은 장치다.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

_PHYSICAL_DRIVE = re.compile(r"[\\/]{2}[.?][\\/]physicaldrive0*(\d+)", re.IGNORECASE)
_DISK_NUMBER = re.compile(r"disk:0*(\d+)", re.IGNORECASE)
_VOLUME_NUMBER = re.compile(r"volume:0*(\d+)", re.IGNORECASE)
_DRIVE_LETTER = re.compile(r"[A-Za-z]:")

# 디스크와 그 파티션(이름 뒤에 숫자). `/dev/sdb`와 `/dev/sdba`는 다른 디스크다.
_LETTER_DISK = re.compile(r"/dev/((?:sd|hd|vd|xvd)[a-z]+)")
_LETTER_PART = re.compile(r"/dev/((?:sd|hd|vd|xvd)[a-z]+)\d+")
_MMC_DISK = re.compile(r"/dev/(mmcblk\d+)")
_MMC_PART = re.compile(r"/dev/(mmcblk\d+)p\d+")
_NVME_CTRL = re.compile(r"/dev/nvme(\d+)")
_NVME_NS = re.compile(r"/dev/(nvme\d+n\d+)")
_NVME_NS_PART = re.compile(r"/dev/(nvme\d+n\d+)p\d+")
# 컨트롤러 아래의 네임스페이스·파티션·문자 장치. 캡처는 컨트롤러 번호다.
_NVME_UNDER_CTRL = re.compile(r"/dev/(?:nvme(\d+)n\d+(?:p\d+)?|ng(\d+)n\d+)")


def _windows_key(device: str) -> str | None:
    """Windows 꼴이면 비교용 키(같은 장치는 같은 키), 아니면 None."""
    if match := _PHYSICAL_DRIVE.fullmatch(device):
        return f"disk:{int(match.group(1))}"
    if match := _DISK_NUMBER.fullmatch(device):
        return f"disk:{int(match.group(1))}"
    if match := _VOLUME_NUMBER.fullmatch(device):
        return f"volume:{int(match.group(1))}"
    if _DRIVE_LETTER.fullmatch(device):
        return device.upper()
    return None


def _covers_one(designated: str, target: str) -> bool:
    if not designated or not target:
        return False
    if designated == target:
        return True
    designated_key = _windows_key(designated)
    if designated_key is not None:
        return designated_key == _windows_key(target)
    if match := _LETTER_DISK.fullmatch(designated):
        part = _LETTER_PART.fullmatch(target)
        return part is not None and part.group(1) == match.group(1)
    if match := _MMC_DISK.fullmatch(designated):
        part = _MMC_PART.fullmatch(target)
        return part is not None and part.group(1) == match.group(1)
    if match := _NVME_NS.fullmatch(designated):
        part = _NVME_NS_PART.fullmatch(target)
        return part is not None and part.group(1) == match.group(1)
    if match := _NVME_CTRL.fullmatch(designated):
        under = _NVME_UNDER_CTRL.fullmatch(target)
        if under is None:
            return False
        controller = under.group(1) if under.group(1) is not None else under.group(2)
        return controller == match.group(1)
    return False


def covers(designated: str | Iterable[str], target: str) -> bool:
    """`designated`(지정한 장치 하나 또는 여럿) 중 하나가 `target`과 같거나 그 상위 장치인가.

    값을 정규화하지 않은 리터럴로 받는다(분류기의 `DeviceOp.targets`와 사용자가 입력한 값). 모르는
    꼴은 문자열이 같을 때만 참이다. 예외를 던지지 않는다.
    """
    if isinstance(designated, str):
        return _covers_one(designated, target)
    return any(_covers_one(device, target) for device in designated)
