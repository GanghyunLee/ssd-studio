"""디스크 조회 출력 해석 (docs 5.4)."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

from ssd_studio.models import Disk, DiskPartition, NvmeController, NvmeInfo, StackedDevice


class DiskParseError(Exception):
    """조회 출력을 해석하지 못했다. 메시지는 사용자에게 보일 한 줄이다."""


Parsed = tuple[list[Disk], list[StackedDevice], list[str]]


def _text(value: object) -> str | None:
    if value is None or isinstance(value, (dict, list)):
        return None
    text = str(value).strip()
    return text or None


def _int(value: object) -> int | None:
    text = _text(value)
    return int(text) if text and text.lstrip("-").isdigit() else None


def _unescape(text: str) -> str:
    """mountinfo·swaps의 8진 이스케이프(`\\040` 등)를 푼다."""
    return re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), text)


# --- Linux ---

_SECTIONS = ("lsblk", "mountinfo", "swaps", "links", "nvme", "end")
_DROPPED_TYPES = frozenset({"loop", "rom", "ram"})
_SYSTEM_MOUNTS = ("/", "/boot", "/boot/efi", "/efi")


@dataclass
class _Node:
    kname: str
    shown: str  # 표시 경로: lsblk PATH, 없으면 dm은 /dev/mapper/<NAME>, 그 밖은 /dev/<KNAME>
    type: str
    item: dict[str, Any]
    parents: list[str]
    dropped: bool  # loop·rom·ram·zram: 목록에 넣지 않는다


def _sections(text: str) -> dict[str, list[str]]:
    sections: dict[str, list[str]] = {}
    current: list[str] | None = None
    for line in text.splitlines():
        if line.startswith("@@") and line[2:] in _SECTIONS:
            current = sections.setdefault(line[2:], [])
        elif current is not None:
            current.append(line)
    return sections


def _lsblk_nodes(lines: list[str]) -> dict[str, _Node]:
    try:
        devices = json.loads("\n".join(lines).replace("@@failed", ""))["blockdevices"]
        if not isinstance(devices, list):
            raise TypeError
    except (ValueError, KeyError, TypeError):
        detail = next((s for line in lines if (s := line.strip()) and s != "@@failed"), "")
        message = "lsblk가 없거나 JSON 출력을 지원하지 않는다(util-linux 2.27 이상 필요)"
        raise DiskParseError(f"{message}: {detail[:200]}" if detail else message) from None
    nodes: dict[str, _Node] = {}

    def walk(items: list[Any], parent: str | None, depth: int) -> None:
        for item in items:
            if not isinstance(item, dict) or depth > 32:
                continue
            kname = _text(item.get("kname")) or _text(item.get("name"))
            if kname is None:
                continue
            kind, name = (_text(item.get("type")) or "").lower(), _text(item.get("name")) or kname
            shown = _text(item.get("path")) or (
                f"/dev/mapper/{name}" if kname.startswith("dm-") else f"/dev/{kname}"
            )
            dropped = kind in _DROPPED_TYPES or kname.startswith(("zram", "ram", "loop"))
            node = nodes.setdefault(kname, _Node(kname, shown, kind, item, [], dropped))
            if parent is not None and parent not in node.parents:
                node.parents.append(parent)
            if isinstance(children := item.get("children"), list):
                walk(children, kname, depth + 1)

    walk(devices, None, 0)
    return nodes


def _nvme_info(lines: list[str]) -> dict[str, NvmeInfo]:
    """sysfs 구획 → 네임스페이스 kname별 NvmeInfo(그리로 가는 경로가 있는 컨트롤러)."""
    attrs: dict[str, dict[str, str]] = {}
    paths: dict[str, list[str]] = {}
    nqns: dict[str, str] = {}
    members: dict[str, list[str]] = {}
    for line in lines:
        parts = line.split("\t")
        if parts[0] == "ctrl" and len(parts) >= 4:
            attrs.setdefault(parts[1], {})[parts[2]] = parts[3].strip()
        elif parts[0] == "path" and len(parts) >= 3:
            paths.setdefault(parts[1], []).append(parts[2].strip())
        elif parts[0] == "subsys" and len(parts) >= 3:
            nqns[parts[1]] = parts[2].strip()
        elif parts[0] == "member" and len(parts) >= 3:
            members.setdefault(parts[1], []).append(parts[2].strip())

    controllers: dict[str, NvmeController] = {}
    for name in sorted({*attrs, *paths}, key=lambda n: int(n[4:]) if n[4:].isdigit() else 0):
        values = attrs.get(name, {})
        controllers[name] = NvmeController(
            path=f"/dev/{name}",
            model=values.get("model") or None,
            serial=values.get("serial") or None,
            firmware=values.get("firmware_rev") or None,
            transport=values.get("transport") or None,
        )
    reached: dict[str, list[str]] = {}
    for controller, entries in paths.items():
        for entry in entries:
            # nvmeKnY(비 multipath) 또는 nvmeScKnY(서브시스템 S의 nvmeSnY로 가는 경로)
            if match := re.fullmatch(r"nvme(\d+)(?:c\d+)?n(\d+)", entry):
                found = reached.setdefault(f"nvme{match.group(1)}n{match.group(2)}", [])
                if controller not in found:
                    found.append(controller)
    infos: dict[str, NvmeInfo] = {}
    for namespace, names in reached.items():
        subsys = next((s for s, found in members.items() if names[0] in found), None)
        infos[namespace] = NvmeInfo(
            subsystem=subsys,
            subsysnqn=nqns.get(subsys or "") or attrs.get(names[0], {}).get("subsysnqn") or None,
            controllers=[controllers[n] for n in controllers if n in names],
        )
    return infos


def _linux_mounts(
    sections: dict[str, list[str]],
    nodes: dict[str, _Node],
    links: dict[str, list[str]],
    warnings: list[str],
) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    names: dict[str, str] = {}  # 경로·링크 → kname
    for node in nodes.values():
        for name in (f"/dev/{node.kname}", node.shown, *links.get(node.kname, ())):
            names.setdefault(name, node.kname)
    by_number = {
        number: node.kname
        for node in nodes.values()
        if (number := _text(node.item.get("maj:min"))) is not None
    }

    mounts: dict[str, list[str]] = {}
    roots: list[tuple[str, str | None, str]] = []  # (기준 이름, kname, 원본)
    for line in sections.get("mountinfo", []):
        fields = line.split()
        separator = fields.index("-", 6) if "-" in fields[6:] else len(fields)
        if len(fields) < separator + 3:
            continue
        point, source = _unescape(fields[4]), _unescape(fields[separator + 2])
        kname = by_number.get(fields[2]) or names.get(source)
        if kname is not None and point not in mounts.setdefault(kname, []):
            mounts[kname].append(point)
        if point in _SYSTEM_MOUNTS:
            roots.append((point, kname, source))
    for line in sections.get("swaps", [])[1:]:
        fields = line.split()
        if len(fields) >= 2 and fields[1] == "partition":
            source = _unescape(fields[0])
            roots.append(("스왑", names.get(source), source))

    reasons: dict[str, list[str]] = {}

    def climb(kname: str, trail: list[str], label: str, depth: int) -> bool:
        """부모를 따라 맨 위 디스크(부모 없는 장치, TYPE과 무관)까지 가 근거를 단다. 닿으면 True."""
        node = nodes.get(kname)
        if node is None or depth > 32:
            return False
        if node.parents:  # 모든 부모를 따라간다(any에 생성식을 넘기면 첫 부모에서 멈춘다)
            return any([climb(p, [*trail, node.shown], label, depth + 1) for p in node.parents])
        if node.dropped:  # loop·rom 뒤의 디스크는 모른다. RAM 장치(zram 스왑 등)는 디스크가 없다.
            return node.kname.startswith(("zram", "ram"))
        reason = " ← ".join([label, *(trail or [node.shown])])
        if reason not in reasons.setdefault(kname, []):
            reasons[kname].append(reason)
        return True

    for label, kname, source in roots:
        if kname is not None and climb(kname, [], label, 0):
            continue
        why = "목록에서 찾지 못해" if kname is None else "디스크까지 따라가지 못해"
        message = f"{label}의 장치 {source}를 {why} 시스템 디스크를 판별하지 못했다"
        if message not in warnings:
            warnings.append(message)

    return mounts, reasons


def parse_linux(text: str) -> Parsed:
    """Linux 스크립트 출력 → (디스크, 쌓인 장치, 경고). lsblk를 읽지 못하면 `DiskParseError`."""
    sections = _sections(text)
    if "lsblk" not in sections:
        raise DiskParseError("조회 출력에 lsblk 구획이 없다")
    nodes = _lsblk_nodes(sections["lsblk"])
    warnings: list[str] = []
    for name, label in (("mountinfo", "/proc/self/mountinfo"), ("swaps", "/proc/swaps")):
        if "@@failed" in sections.get(name, ["@@failed"]):
            warnings.append(f"{label}를 읽지 못해 시스템 디스크 판별이 빠졌을 수 있다")
    if "end" not in sections:
        warnings.append("조회 출력이 끝까지 오지 않아 일부 정보가 빠졌을 수 있다")

    links: dict[str, list[str]] = {}
    for line in sections.get("links", []):
        link, _, target = line.partition("\t")
        if target.startswith("/dev/") and not link.startswith("/dev/block/"):
            links.setdefault(target.removeprefix("/dev/"), []).append(link)
    mounts, reasons = _linux_mounts(sections, nodes, links, warnings)
    nvme = _nvme_info(sections.get("nvme", []))

    def aliases(node: _Node, *exclude: str) -> list[str]:
        found = {*links.get(node.kname, ()), node.shown} - {f"/dev/{node.kname}", *exclude}
        return sorted(found)

    disks: dict[str, Disk] = {}
    stacked: list[StackedDevice] = []
    for node in nodes.values():
        if node.dropped or node.parents:
            continue
        item = node.item
        info = nvme.get(node.kname)
        first = info.controllers[0] if info and info.controllers else None
        others = aliases(node)
        disks[node.kname] = Disk(
            path=f"/dev/{node.kname}",
            model=_text(item.get("model")) or (first.model if first else None),
            serial=_text(item.get("serial")) or (first.serial if first else None),
            wwn=_text(item.get("wwn")),
            size=_int(item.get("size")),
            bus=_text(item.get("tran")),
            by_id=[a for a in others if a.startswith("/dev/disk/by-id/")],
            aliases=[a for a in others if not a.startswith("/dev/disk/by-id/")],
            nvme=info,
            system=node.kname in reasons,
            system_reasons=reasons.get(node.kname, []),
        )
    for node in nodes.values():
        if node.dropped or not node.parents:
            continue
        parent = disks.get(node.parents[0]) if len(node.parents) == 1 else None
        if node.type == "part" and parent is not None:
            number = re.search(r"(\d+)$", node.kname)
            parent.partitions.append(
                DiskPartition(
                    path=f"/dev/{node.kname}",
                    number=int(number.group(1)) if number else None,
                    size=_int(node.item.get("size")),
                    fstype=_text(node.item.get("fstype")),
                    mountpoints=mounts.get(node.kname, []),
                    aliases=aliases(node),
                )
            )
        else:
            stacked.append(
                StackedDevice(
                    path=node.shown,
                    kname_path=f"/dev/{node.kname}",
                    type=node.type,
                    parents=[f"/dev/{p}" for p in node.parents],
                    aliases=aliases(node, node.shown),
                    mountpoints=mounts.get(node.kname, []),
                )
            )
    return list(disks.values()), stacked, warnings


# --- Windows ---


def _array(value: Any) -> list[Any]:
    """PowerShell JSON의 배열: 항목 하나는 객체로, 옛 직렬화는 `{value: […], Count: n}`으로 온다."""
    if isinstance(value, dict) and isinstance(value.get("value"), list):
        return value["value"]
    return value if isinstance(value, list) else [] if value is None else [value]


def _flag(value: object) -> bool:
    return value is True or str(value).strip().lower() == "true"


def gitbash_letters(number: int) -> str:
    """Git Bash(Cygwin)의 디스크 글자: 0=a, 25=z, 26=aa …"""
    letters = ""
    number += 1
    while number > 0:
        number, rest = divmod(number - 1, 26)
        letters = chr(ord("a") + rest) + letters
    return letters


def parse_windows(text: str) -> Parsed:
    """Windows 스크립트 출력 → (디스크, [], 경고). 해석하지 못하면 `DiskParseError`."""
    lines = text.splitlines()
    marks = [i for i, line in enumerate(lines) if line.strip().strip("\ufeff") == "@@json"]
    body = "\n".join(lines[marks[-1] + 1 :]) if marks else text
    try:
        data = json.loads(body.strip().lstrip("\ufeff"))
        if not isinstance(data, dict):
            raise TypeError
    except (ValueError, TypeError):
        raise DiskParseError("Get-Disk 출력을 해석하지 못했다") from None
    partitions: dict[int, list[DiskPartition]] = {}
    boot_letters: dict[int, list[str]] = {}
    system_partitions: set[int] = set()
    for item in _array(data.get("partitions")):
        if not isinstance(item, dict):
            continue
        disk, number = _int(item.get("DiskNumber")), _int(item.get("PartitionNumber"))
        if disk is None or number is None:
            continue
        letter = str(item.get("DriveLetter") or "").strip("\x00 ")
        drive = f"{letter.upper()}:" if len(letter) == 1 and letter.isalpha() else None
        if _flag(item.get("IsBoot")):
            letters = boot_letters.setdefault(disk, [])
            if drive:
                letters.append(drive)
        if _flag(item.get("IsSystem")):
            system_partitions.add(disk)
        partitions.setdefault(disk, []).append(
            DiskPartition(
                path=f"disk:{disk}:p{number}",
                number=number,
                size=_int(item.get("Size")),
                drive_letter=drive,
                aliases=[f"\\\\.\\{drive}"] if drive else [],
                gitbash_path=f"/dev/sd{gitbash_letters(disk)}{number}",
            )
        )
    disks: list[Disk] = []
    for item in _array(data.get("disks")):
        if not isinstance(item, dict):
            continue
        number = _int(item.get("Number"))
        if number is None:
            continue
        reasons: list[str] = []
        if _flag(item.get("IsBoot")) or number in boot_letters:
            drive_names = ", ".join(boot_letters.get(number, []))
            reasons.append(f"부팅 디스크(IsBoot{', ' + drive_names if drive_names else ''})")
        if _flag(item.get("IsSystem")) or number in system_partitions:
            reasons.append("시스템 디스크(IsSystem)")
        disks.append(
            Disk(
                path=f"\\\\.\\PhysicalDrive{number}",
                number=number,
                model=_text(item.get("Model")) or _text(item.get("FriendlyName")),
                serial=_text(item.get("SerialNumber")),
                wwn=_text(item.get("UniqueId")),
                size=_int(item.get("Size")),
                bus=_text(item.get("BusType")),
                aliases=[f"disk:{number}"],
                gitbash_path=f"/dev/sd{gitbash_letters(number)}",
                partitions=sorted(partitions.get(number, []), key=lambda p: p.number or 0),
                system=bool(reasons),
                system_reasons=reasons,
            )
        )
    disks.sort(key=lambda d: d.number or 0)
    warnings = [
        f"Get-Partition이 실패해 파티션·드라이브 문자 없이 디스크만 보인다: {message}"
        for raw in _array(data.get("warnings"))
        if (message := _text(raw))
    ]
    return disks, [], warnings
