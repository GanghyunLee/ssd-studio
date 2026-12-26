"""같은 장치 판정 (docs 7). 허용 디스크 지정이 분류기가 낸 대상을 포함하는지 본다.

순수 함수다. 목록이 없으면(`disks=None`) 문자열만 본다. 그래서 이름이 다른 같은 장치(by-id
링크와 실제 노드 등)는 알아보지 못하고 "포함하지 않음"(묻는 쪽)으로 떨어진다.

- 문자열이 같으면 같은 장치다. Windows 꼴(`\\\\.\\PhysicalDriveN`, `disk:N`, `E:`, `volume:N`)은
  대소문자를 가리지 않고, `\\\\.\\PhysicalDriveN`과 `disk:N`은 같은 장치다.
- 지정한 장치의 하위 장치도 포함한다.
  - 디스크 `/dev/sdb`(sd·hd·vd·xvd)는 그 파티션 `/dev/sdb1`을, `/dev/mmcblk0`은 `/dev/mmcblk0p1`을.
  - 네임스페이스 `/dev/nvme1n1`은 그 파티션 `/dev/nvme1n1p2`를.
  - 컨트롤러 `/dev/nvme1`은 `/dev/nvme1n*`, 그 파티션, 문자 장치 `/dev/ng1n*`를.
  - `/dev/sgN`은 그 자신만.
- 반대 방향은 포함하지 않는다(파티션이나 네임스페이스만 지정했으면 디스크·컨트롤러 작업은 묻는다).
- by-id, mapper, md 같은 그 밖의 경로는 문자열이 같을 때만 같은 장치다.

캐시된 디스크 목록(`DiskIndex`)이 있으면 보강한다(docs 7.3): multipath 교정(언제나), 별칭 대응
(`aliases=True`일 때만), 시스템 디스크(`system_disk`).
"""

from __future__ import annotations

import re
from collections.abc import Iterable

from ssd_studio.models import Disk, DiskInventory, NvmeController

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


def covers(
    designated: str | Iterable[str],
    target: str,
    disks: DiskIndex | None = None,
    *,
    aliases: bool = False,
) -> bool:
    """`designated`(지정한 장치 하나 또는 여럿) 중 하나가 `target`과 같거나 그 상위 장치인가.

    값을 정규화하지 않은 리터럴로 받는다(분류기의 `DeviceOp.targets`와 사용자가 입력한 값). 모르는
    꼴은 문자열이 같을 때만 참이다. 예외를 던지지 않는다.
    """
    names = (designated,) if isinstance(designated, str) else tuple(designated)
    for name in names:
        if _covers_one(name, target) and (disks is None or not disks.controller_miss(name, target)):
            return True
    return disks is not None and aliases and disks.alias_covers(names, target)


def system_disk(target: str, disks: DiskIndex | None) -> str | None:
    """`target`이 시스템 디스크나 그 하위 장치·컨트롤러면 근거 한 줄(docs 7.3). 목록 없으면 None."""
    return None if disks is None else disks.system_reason(target)


_RAW_LETTER = re.compile(r"[\\/]{2}[.?][\\/]([A-Za-z]:)")
_PARTITION_KEY = re.compile(r"disk:0*(\d+):p0*(\d+)", re.IGNORECASE)
_NVME_NS_OF = re.compile(r"/dev/(nvme(\d+)n\d+)(?:p\d+)?")
_NVME_CHAR = re.compile(r"/dev/ng(\d+)n(\d+)")
_MAX_DEPTH = 16  # 장치 트리 깊이 한도(순환 방지)


Identity = tuple[tuple[str, str], ...]
"""장치 식별값: 그 이름 아래 디스크(또는 컨트롤러)마다 (모델, 일련번호·WWN)."""
PhysicalId = tuple[str, ...]


def _identifier(value: str | None) -> str:
    value = (value or "").strip().casefold()
    if re.fullmatch(r"unknown|none|null|n/a|default string|(?:0x)?0+|[-_. ]+", value):
        return ""
    return value


class DiskIndex:
    """디스크 목록의 색인(docs 7.3). 장치 키는 Linux "/dev/<kname>"·"/dev/nvmeK", Windows "disk:N"·
    "disk:N:pM"이다. `gitbash`면 Git Bash 이름도 쓴다. error가 있는 목록은 빈 색인이다."""

    def __init__(self, inventory: DiskInventory, *, gitbash: bool = False) -> None:
        self.windows = inventory.platform == "windows"
        self._names: dict[str, str] = {}
        self._parents: dict[str, tuple[str, ...]] = {}
        self._disks: dict[str, Disk] = {}
        self._controllers: dict[str, NvmeController] = {}
        self._paths: dict[str, set[str]] = {}  # 컨트롤러 키 → 경로가 있는 네임스페이스 키
        self._system: dict[str, str] = {}  # 시스템 디스크 키 → 근거
        self._fallback: list[tuple[str, str]] = []  # 문자열 규칙으로 볼 (시스템 디스크 이름, 근거)
        self.multipath = False  # 컨트롤러 번호와 다른 네임스페이스로 가는 경로가 있다
        if inventory.error is not None:
            return
        for disk in inventory.disks:
            self._add_disk(disk, gitbash)
        for device in inventory.stacked:
            self._add(device.kname_path, device.path, *device.aliases)
            self._parents[device.kname_path] = tuple(device.parents)

    def _norm(self, name: str) -> str:
        if not self.windows:
            return name
        if (key := _windows_key(name)) is not None:
            return key
        if match := _RAW_LETTER.fullmatch(name):
            return match.group(1).upper()
        if match := _PARTITION_KEY.fullmatch(name):
            return f"disk:{int(match.group(1))}:p{int(match.group(2))}"
        return name

    def _add(self, key: str, *names: str) -> None:
        for name in (key, *names):
            self._names.setdefault(self._norm(name), key)

    def _add_disk(self, disk: Disk, gitbash: bool) -> None:
        key = self._norm(disk.path)
        self._disks[key] = disk
        extra = [disk.gitbash_path] if gitbash and disk.gitbash_path else []
        self._add(key, disk.path, *disk.by_id, *disk.aliases, *extra)
        if disk.system:
            reason = f"{disk.path}: {'; '.join(disk.system_reasons) or '시스템 디스크'}"
            self._system[key] = reason
            self._fallback += [(name, reason) for name in (disk.path, *extra)]
        for part in disk.partitions:
            part_key = self._norm(part.path)
            names = [part.drive_letter, part.gitbash_path if gitbash else None]
            self._add(part_key, part.path, *part.aliases, *[n for n in names if n])
            self._parents[part_key] = (key,)
        namespace = _NVME_NS_OF.fullmatch(key)
        for controller in disk.nvme.controllers if disk.nvme else ():
            self._controllers.setdefault(controller.path, controller)
            self._paths.setdefault(controller.path, set()).add(key)
            self._add(controller.path)
            number = _NVME_CTRL.fullmatch(controller.path)
            if namespace and number and number.group(1) != namespace.group(2):
                self.multipath = True

    def _block_names(self, name: str) -> list[str]:
        """NVMe 문자 장치 `/dev/ngXnY`의 블록 장치 후보(그 밖의 이름은 그대로).

        번호가 맞으면(multipath 아님) `/dev/nvmeXnY`다. multipath면 X가 서브시스템(머리 장치
        `ng<서브시스템>n<Y>`)인지 컨트롤러(경로별 장치 `ng<컨트롤러>n<Y>`)인지 모르므로, 컨트롤러
        `/dev/nvmeX`가 가는 번호 Y의 네임스페이스도 후보다."""
        match = _NVME_CHAR.fullmatch(name)
        if match is None:
            return [name]
        ctrl, ns = match.groups()
        paths = self._paths.get(f"/dev/nvme{ctrl}", set()) if self.multipath else set()
        return [f"/dev/nvme{ctrl}n{ns}", *sorted(k for k in paths if k.rsplit("n", 1)[1] == ns)]

    def key(self, name: str) -> str | None:
        """이름(경로, 링크, Windows 꼴)의 장치 키. 목록에 없으면 None."""
        return self._names.get(self._norm(name))

    def _bases(self, key: str, depth: int = 0) -> set[str]:
        """그 장치 아래의 디스크 키 전부(파티션·LVM·md를 따라 내려간다)."""
        if key in self._disks:
            return {key}
        if key in self._paths:
            return set(self._paths[key])
        found: set[str] = set()
        if depth < _MAX_DEPTH:
            for parent in self._parents.get(key, ()):
                found |= self._bases(parent, depth + 1)
        return found

    def _within(self, keys: set[str], key: str, depth: int = 0) -> bool:
        """`key`가 `keys`에 있거나, 부모가 있고 그 부모가 모두 포함되는가."""
        if key in keys:
            return True
        parents = self._parents.get(key, ())
        if not parents or depth >= _MAX_DEPTH:
            return False
        return all(self._within(keys, parent, depth + 1) for parent in parents)

    def controller_miss(self, designated: str, target: str) -> bool:
        """문자열 규칙의 컨트롤러 규칙(`/dev/nvmeK` → 아래 장치)을 목록으로 교정한다. 둘 다 목록에
        있으면 경로로 보고, 하나라도 모르면 multipath일 때 어긋난 것으로 본다(묻는다)."""
        if designated == target or not _NVME_CTRL.fullmatch(designated):
            return False
        if self.multipath and _NVME_CHAR.fullmatch(target):
            return True  # 문자 장치 번호가 서브시스템인지 컨트롤러인지 모른다
        namespace = _NVME_NS_OF.fullmatch(self._block_names(target)[0])
        key = f"/dev/{namespace.group(1)}" if namespace else None
        paths = self._paths.get(designated)
        if paths is None or key not in self._disks:
            return self.multipath
        return key not in paths

    def alias_covers(self, designated: tuple[str, ...], target: str) -> bool:
        """별칭 대응: 지정과 대상을 장치 키로 바꿔 포함을 본다. 이름을 찾지 못하면 거짓이다."""
        target_key = self.key(target)
        if target_key is None:
            return False
        keys: set[str] = set()
        for name in designated:
            key = self.key(name)
            if key is not None:
                keys |= {key, *self._paths.get(key, ())}
        return bool(keys) and self._within(keys, target_key)

    def system_reason(self, target: str) -> str | None:
        """그 이름(문자 장치면 후보 중 하나라도)이 시스템 디스크로 가면 근거."""
        found = (self._system_reason(name) for name in self._block_names(target))
        return next(filter(None, found), None)

    def _system_reason(self, target: str) -> str | None:
        key = self.key(target)
        if key is None:
            # 목록 뒤에 생긴 이름(`/dev/sda5` 등)과 목록에 없는 컨트롤러는 문자열 규칙으로 본다.
            ctrl = _NVME_CTRL.fullmatch(target) is not None
            found = (
                r
                for n, r in self._fallback
                if _covers_one(n, target) or (ctrl and _covers_one(target, n))
            )
            return next(found, None)
        return next((self._system[d] for d in sorted(self._bases(key)) if d in self._system), None)

    def physical_bases(self, name: str) -> set[str]:
        """중복 거부용 상위 장치. 조회 후 추가된 파티션도 기존 디스크와 대조한다."""
        bases: set[str] = set()
        for candidate in self._block_names(name):
            if key := self.key(candidate):
                bases.update(self._bases(key))
                continue
            if match := _PARTITION_KEY.fullmatch(self._norm(candidate)):
                if parent := self.key(f"disk:{match.group(1)}"):
                    bases.update(self._bases(parent))
                continue
            for alias, base in self._names.items():
                if base not in self._disks:
                    continue
                if _covers_one(alias, candidate) or (
                    _NVME_CTRL.fullmatch(candidate) and covers(candidate, alias, self)
                ):
                    bases.add(base)
        return bases

    def physical_ids(self, name: str) -> frozenset[PhysicalId]:
        """PC 간 중복 지정 거부에만 쓴다. 경로·번호는 PC마다 다를 수 있다."""
        ids: set[PhysicalId] = set()
        for base in self.physical_bases(name):
            disk = self._disks[base]
            if wwn := _identifier(disk.wwn):
                ids.add(("wwn", wwn.removeprefix("0x")))
            devices: list[Disk | NvmeController] = [disk]
            if disk.nvme:
                devices.extend(disk.nvme.controllers)
            for device in devices:
                model, serial = _identifier(device.model), _identifier(device.serial)
                if model and serial and not serial.startswith("ssd-studio-data"):
                    ids.add(("serial", model, serial))
        return frozenset(ids)

    def identity(self, name: str) -> Identity | None:
        """그 이름의 식별값(docs 7.4). 찾지 못했거나 식별값이 없는 디스크가 있으면 None."""
        key = self.key(name)
        if key in self._controllers:
            controller = self._controllers[key]
            return ((controller.model or "", controller.serial),) if controller.serial else None
        disks = [self._disks[d] for d in sorted(self._bases(key))] if key else []
        if not disks or not all(d.serial or d.wwn for d in disks):
            return None
        return tuple((d.model or "", d.serial or d.wwn or "") for d in disks)
