"""블록 장치, 파티션, 스토리지 관리 도구 판정."""

from __future__ import annotations

import re

from ssd_studio.safety.risk import DeviceOp
from ssd_studio.safety.rule_inputs import Call, Rule, short_flags


def _always(reason: str) -> Rule:
    return lambda call: call.device_op(reason)


# --- 블록·파티션 도구


_WIPEFS_ERASE = re.compile(r"-[a-z]*a[a-z]*|-[a-z]*o\S*|--all|--offset(=.*)?")


def _wipefs(call: Call) -> DeviceOp | None:
    # -a/-o가 없으면 시그니처 조회만 한다. -n은 모의 실행이다.
    options = call.low[: call.low.index("--")] if "--" in call.low else call.low
    if any(t in ("-n", "--no-act") for t in options):
        return None
    if any(_WIPEFS_ERASE.fullmatch(t) for t in options):
        return call.device_op("wipefs: 파일 시스템/파티션 시그니처 삭제")
    return None


def _badblocks(call: Call) -> DeviceOp | None:
    if any(short_flags(t) & {"w", "n"} for t in call.texts):
        return call.device_op("badblocks -w/-n: 쓰기 검사(데이터 덮어씀)")
    return None


# hdparm man page(9.65)가 위험하다고 표시한 긴 옵션. 쓰기 캐시·전원 설정 등은 정상으로 둔다.
_HDPARM_DANGEROUS = (
    *("--security-", "--trim-sector-ranges", "--write-sector", "--repair-sector"),
    *("--make-bad-sector", "--fwdownload", "--dco-restore", "--dco-setmax", "--dco-freeze"),
    *("--drq-hsm-error", "--set-sector-size", "--yes-i-know-what-i-am-doing"),
)


def _hdparm(call: Call) -> DeviceOp | None:
    texts = call.texts
    for position, text in enumerate(texts):
        following = texts[position + 1] if position + 1 < len(texts) else ""
        if text.lower().startswith(_HDPARM_DANGEROUS):
            return call.device_op(f"hdparm {text}: 보안 삭제/TRIM/펌웨어/섹터 쓰기")
        # -N: 값이 있으면 최대 섹터 수(HPA) 변경, -s0/-s1: 대기 상태 전원 켜기, -w: 장치 리셋.
        if re.fullmatch(r"-Np?\d*", text) and (
            text not in ("-N", "-Np") or re.fullmatch(r"p?\d+", following)
        ):
            return call.device_op("hdparm -N: 최대 섹터 수(HPA) 변경")
        if re.fullmatch(r"-s[01]?", text) and (text != "-s" or following in ("0", "1")):
            return call.device_op("hdparm -s: 대기 상태 전원 켜기 설정")
        if "w" in short_flags(text):
            return call.device_op("hdparm -w: 장치 리셋")
    return None


def _list_or_edit(tool: str, safe_flags: set[str], safe_long: set[str]) -> Rule:
    """조회 옵션(`-l` 등)이 없으면 대화형 편집으로 본다."""

    def rule(call: Call) -> DeviceOp | None:
        for text in call.texts:
            if text.lower() in safe_long or short_flags(text) & safe_flags:
                return None
        return call.device_op(f"{tool}: 파티션 테이블 편집")

    return rule


_SFDISK_WRITE = frozenset(
    (
        *("--delete", "--activate", "--part-type", "--part-label", "--part-uuid", "--part-attrs"),
        *("--reorder", "--relocate", "--append", "--move-data", "--disk-id", "--wipe"),
        "--wipe-partitions",
    )
)
_SFDISK_READ = frozenset(
    (
        *("--list", "--dump", "--json", "--show-size", "--verify", "--show-geometry"),
        *("--list-free", "--help", "--version", "--backup-pt-sectors"),
    )
)


def _sfdisk(call: Call) -> DeviceOp | None:
    longs = {t.split("=", 1)[0] for t in call.low if t.startswith("--")}
    flags: set[str] = set().union(*(short_flags(t) for t in call.texts))
    if "n" in flags or "--no-act" in longs:
        return None
    if longs & _SFDISK_WRITE or flags & {"N", "A", "a", "r"}:
        return call.device_op("sfdisk: 파티션 테이블 변경")
    if longs & _SFDISK_READ or flags & {"l", "d", "J", "s", "V", "v", "g", "F", "h"}:
        return None
    return call.device_op("sfdisk: 파티션 테이블 쓰기(표준 입력 스크립트)")


_SGDISK_SAFE = frozenset(
    (
        *("-p", "--print", "-i", "--info", "-v", "--verify", "-b", "--backup", "-D"),
        *("--display-alignment", "-O", "--print-mbr", "-L", "--list-types", "-V", "--version"),
        *("-?", "--help"),
    )
)


def _sgdisk(call: Call) -> DeviceOp | None:
    options = [t.split("=", 1)[0] for t in call.texts if t.startswith("-")]
    if "-P" in options or "--pretend" in options:
        return None
    unsafe = [o for o in options if o not in _SGDISK_SAFE]
    return call.device_op(f"sgdisk {' '.join(unsafe)}: GPT 변경") if unsafe else None


_PARTED_WRITE = frozenset(
    (
        *("mklabel", "mktable", "mkpart", "mkpartfs", "rm", "resizepart", "resize", "rescue"),
        *("name", "set", "toggle", "disk_set", "disk_toggle", "move", "cp", "mkfs", "type"),
    )
)
_PARTED_READ = frozenset(("-l", "--list", "print", "p", "help", "-h", "--help", "-v", "--version"))


def _parted(call: Call) -> DeviceOp | None:
    words = set(call.low)
    written = words & _PARTED_WRITE
    if written:
        return call.device_op(f"parted {' '.join(sorted(written))}: 파티션 테이블 변경")
    if words & _PARTED_READ:
        return None
    return call.device_op("parted: 대화형 파티션 편집")


def _subcommand(writes: dict[str, str], reads: frozenset[str] = frozenset()) -> Rule:
    """첫 위치 인수가 하위 명령인 도구. 조회 하위 명령이면 None."""

    def rule(call: Call) -> DeviceOp | None:
        first = next((t for t in call.low if not t.startswith("-")), None)
        if first in reads:
            return None
        for text in call.low:
            if text in writes:
                return call.device_op(f"{call.name} {text}: {writes[text]}")
        return None

    return rule


_MDADM_WRITE = frozenset(
    ("-C", "--create", "--zero-superblock", "--add", "--add-spare", "--re-add")
)


def _mdadm(call: Call) -> DeviceOp | None:
    """구성원에 슈퍼블록을 쓰는 동작. 구성원이 보이면 RAID 장치(`/dev/md0`)는 대상에서 뺀다.

    `-a`는 관리 모드에서 `--add`다(생성·조립 모드에서는 `--auto`).
    """
    modes = {"-C", "--create", "-B", "--build", "-A", "--assemble", "-I", "--incremental"}
    manage = not modes & set(call.texts)
    for text in call.texts:
        if text.split("=", 1)[0] in _MDADM_WRITE or (manage and text == "-a"):
            op = call.device_op(f"mdadm {text.split('=', 1)[0]}: RAID 구성원 쓰기/슈퍼블록 삭제")
            members = tuple(t for t in op.targets if not re.match(r"/dev/md", t)) if op else ()
            if op and members:
                return DeviceOp(op.tool, op.reason, members, op.target_unknown)
            return op
    return None


def _sdparm(call: Call) -> DeviceOp | None:
    """모드 페이지 변경·기본값 복원·시작/정지 명령. 그 밖은 조회다."""
    for text in call.texts:
        key = text.split("=", 1)[0]
        if key in ("--set", "--clear", "--defaults", "--command") or (
            short_flags(text) & {"s", "c", "D", "C"}
        ):
            return call.device_op(f"sdparm {key}: 모드 페이지·장치 상태 변경")
    return None


def _sg_persist(call: Call) -> DeviceOp | None:
    """기본은 조회(--in). --out이면 예약을 바꾼다."""
    if any(t.lower() == "--out" or "o" in short_flags(t) for t in call.texts):
        return call.device_op("sg_persist --out: 예약 변경")
    return None


# 조회 명령: `--scan`, `--query`, `--isValidSED`, `--printDefaultPassword`.
_SEDUTIL_READ = frozenset(
    ("--scan", "--query", "--isvalidsed", "--printdefaultpassword", "--help", "--version")
)


def _sedutil(call: Call) -> DeviceOp | None:
    """조회 외에는 모두 잠금·암호·MBR 설정을 바꾸거나 데이터를 지운다."""
    for text in call.texts:
        low = text.lower()
        if low.startswith(("--revert", "--psidrevert", "--yesireallywanttoerase")):
            return call.device_op(f"sedutil-cli {text}: SED 초기화(데이터 삭제)")
        if low.startswith("--") and low not in _SEDUTIL_READ:
            return call.device_op(f"sedutil-cli {text}: SED 설정 변경(잠금·암호·초기화)")
    return None


_ZPOOL_READ = frozenset(("list", "status", "iostat", "get", "history", "version", "help"))
_CRYPTSETUP_READ = frozenset(
    ("status", "isluks", "luksdump", "tcryptdump", "bitlkdump", "fvault2dump", "benchmark")
)
_BLKZONE_READ = frozenset(("report", "capacity"))
_FWUPD_READ = frozenset(
    (
        *("get-devices", "get-topology", "get-updates", "get-upgrades", "get-history"),
        *("get-details", "get-releases", "get-remotes", "get-plugins", "get-bios-settings"),
        *("get-bios-setting", "get-approved-firmware", "get-blocked-firmware", "security"),
        *("hwids", "get-device-flags", "get-firmware-types", "get-firmware-gtypes"),
    )
)
# sg3_utils(src/ 목록 기준) 중 쓰기·포맷·임의 명령·장치 상태 변경.
_SG_TOOLS = {
    "sg_raw": "임의 SCSI 명령",
    "sg_format": "SCSI 포맷",
    "sg_sanitize": "SCSI Sanitize",
    "sg_write_buffer": "펌웨어 쓰기",
    "sg_ses_microcode": "펌웨어 쓰기",
    "sg_unmap": "UNMAP(데이터 삭제)",
    "sg_write_same": "블록 쓰기",
    "sg_write_long": "블록 쓰기",
    "sg_write_verify": "블록 쓰기",
    "sg_write_x": "블록 쓰기",
    "sg_compare_and_write": "블록 쓰기",
    "sg_xcopy": "장치 간 복사(쓰기)",
    "sg_reassign": "블록 재할당",
    "sg_reset_wp": "존 쓰기 포인터 리셋(데이터 삭제)",
    "sg_zone": "존 상태 변경",
    "sg_wr_mode": "모드 페이지 변경",
    "sg_write_attr": "속성 쓰기",
    "sg_sat_set_features": "ATA 기능 변경",
    "sg_senddiag": "진단 명령 전송",
    "sg_reset": "장치/버스 리셋",
    "sg_start": "장치 시작/정지",
    "sg_stpg": "대상 포트 그룹 변경",
    "sg_bg_ctl": "백그라운드 작업 제어",
    "sg_emc_trespass": "경로 소유권 변경",
}

RULES: dict[str, Rule] = {
    "wipefs": _wipefs,
    "blkdiscard": _always("blkdiscard: 장치 discard(데이터 삭제)"),
    "badblocks": _badblocks,
    "hdparm": _hdparm,
    **{name: _always(f"{name}: {reason}") for name, reason in _SG_TOOLS.items()},
    "sg_persist": _sg_persist,
    "fdisk": _list_or_edit(
        "fdisk", {"l", "x", "V", "h"}, {"--list", "--list-details", "--help", "--version"}
    ),
    "gdisk": _list_or_edit("gdisk", {"l"}, {"--help", "--version"}),
    "cfdisk": _always("cfdisk: 대화형 파티션 편집"),
    "sfdisk": _sfdisk,
    "sgdisk": _sgdisk,
    "parted": _parted,
    "blkzone": _subcommand(
        {
            "reset": "존 쓰기 포인터 리셋(데이터 삭제)",
            "finish": "존 상태 변경",
            "open": "존 상태 변경",
            "close": "존 상태 변경",
        },
        _BLKZONE_READ,
    ),
    "cryptsetup": _subcommand(
        {
            "luksformat": "LUKS 포맷",
            "erase": "키 슬롯 삭제",
            "lukserase": "키 슬롯 삭제",
            "reencrypt": "재암호화",
        },
        _CRYPTSETUP_READ,
    ),
    "zpool": _subcommand(
        {"create": "풀 생성", "destroy": "풀 삭제", "labelclear": "레이블 삭제"},
        _ZPOOL_READ,
    ),
    "mdadm": _mdadm,
    "pvcreate": _always("pvcreate: LVM 물리 볼륨 생성"),
    "pvremove": _always("pvremove: LVM 물리 볼륨 삭제"),
    "vgremove": _always("vgremove: LVM 볼륨 그룹 삭제"),
    "lvremove": _always("lvremove: LVM 논리 볼륨 삭제"),
    "fwupdmgr": _subcommand(
        dict.fromkeys(("install", "update", "upgrade", "reinstall", "downgrade"), "펌웨어 갱신"),
        _FWUPD_READ,
    ),
    "fwupdtool": _subcommand(
        dict.fromkeys(("install", "install-blob", "update"), "펌웨어 갱신"),
        _FWUPD_READ,
    ),
    "sedutil-cli": _sedutil,
    "vgcreate": _always("vgcreate: LVM 볼륨 그룹 생성(물리 볼륨 레이블 쓰기)"),
    "vgextend": _always("vgextend: LVM 볼륨 그룹 확장(물리 볼륨 레이블 쓰기)"),
    "bmaptool": _subcommand({"copy": "이미지 쓰기"}),
    "sdparm": _sdparm,
}
