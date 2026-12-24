"""알려진 장치 도구의 규칙과 대상 찾기 (docs 7).

규칙은 명령 자리에서 찾은 도구 하나(`Call`)를 보고, 장치를 바꾸는 호출이면 사유와 대상을 담은
`DeviceOp`을 돌려준다. 조회·도움말·모의 실행은 None이다. 규칙 표의 뼈대는 개편 전 분류기의 것이고,
nvme-cli 조회 명령·모의 실행 옵션 등의 목록은 그 뒤에 조사한 출처를 적어 옮겼다.

대상 문자열(파티션→디스크 같은 정규화는 하지 않는다):
- 장치 경로 그대로: `/dev/nvme0n1`, `/dev/nvme0`, `/dev/sdb1`, `/dev/disk/by-id/…`
- Windows 물리 디스크 `\\\\.\\PhysicalDrive2`(`//./physicaldrive2` 등도 이 꼴로), 그 밖의 원시 장치
  경로는 그대로(`\\\\.\\E:`)
- sysfs 제거·리셋: `/sys/block/X/…`·`/sys/class/{block,nvme}/X/…`는 `/dev/X`
- Windows 디스크 번호 `disk:2`, 드라이브 문자 `E:`, diskpart 볼륨 번호 `volume:3`

대상 자리의 값을 모르면(출처를 모르는 변수, 외부 스크립트, 모르는 파이프 입력, 와일드카드, PCI
주소·일련번호·이름 같은 다른 선택자) 대상에 넣지 않고 `target_unknown`으로 표시한다.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from functools import cached_property

from ssd_studio.models import ShellFamily
from ssd_studio.safety.lexer import UNKNOWN, Command, Context, Word, echo_text, literal
from ssd_studio.safety.risk import DeviceOp

# --- 장치 경로

_NON_STORAGE_DEV = re.compile(
    r"/dev/(?:null|zero|full|u?random|stdin|stdout|stderr|tty\w*|pts/\d+|fd/\d+|console|ptmx"
    r"|kmsg|log|shm/.*|tcp/.*|udp/.*)",
    re.I,
)
# `\\.\PhysicalDrive1`, `\\?\GLOBALROOT\Device\Harddisk1\Partition0`, `\\.\E:` 등 Windows 원시 장치.
# posix에서 `\\\\.\\X`를 따옴표 없이 쓰면 앞 역슬래시 하나가 이스케이프로 빠진다. 뜻은 같으므로
# 앞 구분자는 하나부터 받는다.
_WINDOWS_RAW_DEVICE = re.compile(
    r"[\\/]{1,4}[.?][\\/]{0,2}(?:globalroot[\\/]{1,2})?(?:device[\\/]{1,2})?"
    r"(?:physicaldrive\d+|harddisk\d+(?:[\\/]+(?:partition\d+|dr\d+))?|harddiskvolume\d+"
    r"|[a-z]:(?![\\/]*[\w.])"
    r"|volume(?:\{[^}]*\}|)(?![\\/]*[\w.]))",
    re.I,
)
_DEVICE_PREFIX = re.compile(r"/dev/|/sys/|[\\/]{1,4}[.?][\\/]", re.I)
_GLOB = re.compile(r"[*?\[]")
DRIVE = re.compile(r"[a-z]:\\?", re.I)


_PHYSICAL_DRIVE = re.compile(r"[\\/]{1,4}\.[\\/]{0,2}physicaldrive(\d+)", re.I)
# sysfs에 쓰면 장치를 떼거나 리셋하는 속성. 성능 설정·재검색(`queue/scheduler`, `rescan`)은 보지
# 않는다(휘발성이고 데이터를 지우지 않는다).
_SYSFS_DANGEROUS = frozenset(("delete", "remove", "reset", "reset_controller", "unbind"))


def is_device(path: str) -> bool:
    low = path.lower()
    if any(c.isspace() for c in path):
        return False  # 장치 경로에는 공백이 없다(`git commit -m "/dev/sdb 수정"`)
    if low.startswith("/dev/"):
        return len(path) > 5 and not path.endswith("/") and not _NON_STORAGE_DEV.fullmatch(path)
    return bool(_WINDOWS_RAW_DEVICE.match(path))


def device_name(path: str) -> str:
    """대상 표기. Windows 물리 디스크는 `\\\\.\\PhysicalDriveN`으로 맞추고, 나머지는 그대로 둔다."""
    match = _PHYSICAL_DRIVE.fullmatch(path)
    return f"\\\\.\\PhysicalDrive{match.group(1)}" if match else path


def is_sysfs(path: str) -> bool:
    return path.startswith("/sys/") or path == "/proc/sysrq-trigger"


def device_prefix(value: str) -> bool:
    """앞부분이 장치 경로이고 뒤가 모르는 값(`/dev/$X`, `\\\\.\\PhysicalDrive%N%`)."""
    return (
        UNKNOWN in value
        and bool(_DEVICE_PREFIX.match(value))
        and not _NON_STORAGE_DEV.match(value.split(UNKNOWN, 1)[0] + "x")
    )


def sysfs_write(path: str) -> tuple[bool, str | None]:
    """sysfs 경로에 쓰는 것이 장치를 떼거나 리셋하는가, 그 장치는 무엇인가(모르면 None).

    `/sys/block/X/…`·`/sys/class/{block,nvme}/X/…`는 `/dev/X`다. PCI 주소(BDF) 등은 문자열만으로
    장치에 대응하지 못하므로 모름이다. `/proc/sysrq-trigger`는 시스템 전체라 대상 모름이다.
    """
    if path == "/proc/sysrq-trigger":
        return True, None
    if path.rstrip("/").rsplit("/", 1)[-1] not in _SYSFS_DANGEROUS:
        return False, None
    match = re.match(r"/sys/(?:block|class/block|class/nvme)/([^/]+)", path)
    return True, ("/dev/" + match.group(1) if match else None)


def resolve_cwd(value: str, cwd: str | None) -> str:
    """`cd /dev && dd of=sda`의 상대 경로를 작업 디렉터리 아래로 놓는다(/dev·/sys 아래일 때만)."""
    if (
        cwd
        and len(cwd) <= 256  # 장치 디렉터리 경로는 짧다(긴 입력에서 문자열을 키우지 않는다)
        and value
        and UNKNOWN not in value
        and not value.startswith(("/", "-", "~", "\\"))
        and re.match(r"/(dev|sys)\b", cwd)
    ):
        return cwd.rstrip("/") + "/" + value
    return value


_PATH_AFTER_UNKNOWN = re.compile(UNKNOWN + r"[^\\/]*[\\/].")
_FILE_SUFFIX = re.compile(r"\.[A-Za-z][A-Za-z0-9]{0,4}$")


def unknown_slot(value: str) -> bool:
    """모르는 값이 대상 자리를 채우는가(`$DEV`, `${DEV}p1`, `/dev/$X`).

    모르는 값 뒤로 경로나 확장자가 이어지거나(`$DIR/x`, `$NAME.img`) 앞에 글자가 있으면
    (`out$((i+1)).bin`) 파일로 본다.
    """
    if UNKNOWN not in value:
        return False
    if device_prefix(value):
        return True
    return (
        value.startswith(UNKNOWN)
        and not _PATH_AFTER_UNKNOWN.search(value)
        and not _FILE_SUFFIX.search(value)
    )


def device_targets(
    words: list[Word], cwd: str | None = None, *, bare: bool = True
) -> tuple[list[str], bool]:
    """인수에서 장치 대상을 모은다: (대상, 대상 자리에 모르는 값이 있음).

    `--opt=값`은 값을 본다. 장치 경로 앞부분에 붙은 모르는 값(`/dev/$X`), 와일드카드(`/dev/sd?`),
    대상을 모르는 sysfs 쓰기는 언제나 대상 모름이다. 홀로 쓰인 모르는 값(`$DEV`)은 `bare`일 때,
    다른 장치 대상이 없을 때만 대상 모름이다(옵션 값일 수 있다).
    """
    found: list[str] = []
    partial = loose = False
    for word in words:
        for value in word.values:
            if value.startswith("-"):
                if "=" not in value:
                    continue
                value = value.split("=", 1)[1]
            if UNKNOWN in value:
                partial = partial or device_prefix(value)
                loose = loose or (bare and unknown_slot(value))
                continue
            value = resolve_cwd(value, cwd)
            if is_sysfs(value):
                dangerous, target = sysfs_write(value)
                if dangerous and target:
                    found.append(target)
                partial = partial or (dangerous and not target)
            elif is_device(value):
                if _GLOB.search(value):
                    partial = True
                else:
                    found.append(device_name(value))
    return list(dict.fromkeys(found)), partial or (loose and not found)


# --- 호출


@dataclass
class Call:
    """명령 자리에서 찾은 도구 호출 하나."""

    name: str
    """경로·실행 파일 확장자를 뗀 소문자 이름."""
    args: list[Word]
    command: Command
    shell: ShellFamily
    ctx: Context
    source: str
    """최상위 입력 원문(diskpart 스크립트를 같은 입력에서 찾을 때 쓴다)."""

    @cached_property
    def texts(self) -> list[str]:
        return [w.text for w in self.args]

    @cached_property
    def low(self) -> list[str]:
        return [t.lower() for t in self.texts]

    def op(self, reason: str, targets: list[str], unknown: bool, tool: str = "") -> DeviceOp:
        return DeviceOp(tool or self.name, reason, tuple(targets), unknown)

    def device_op(self, reason: str, tool: str = "") -> DeviceOp | None:
        """인수의 장치 경로를 대상으로 한다. 대상이 장치가 아닌 리터럴 파일뿐이면 None."""
        targets, unknown = device_targets(self.args, self.command.cwd)
        if not targets and not unknown:
            files = [
                t
                for t in self.texts
                if not t.startswith("-") and re.search(r"[./\\]", t) and not is_device(t)
            ]
            if files:
                return None  # `mkfs.ext4 -F fs_test.img`, `sgdisk -Z disk.img`
        return self.op(reason, targets, unknown or not targets, tool)


Rule = Callable[[Call], DeviceOp | None]


def _always(reason: str) -> Rule:
    return lambda call: call.device_op(reason)


def _short_flags(text: str) -> set[str]:
    """`-wsv` 같은 짧은 옵션 묶음의 글자들(대소문자 유지)."""
    return set(text[1:]) if re.fullmatch(r"-[A-Za-z]+", text) else set()


def _operands(call: Call) -> list[Word]:
    """옵션과 숫자 옵션 값(`-b 4096`)을 뺀 인수."""
    return [
        w
        for w in call.args
        if not w.text.startswith("-") and not re.fullmatch(r"\d[\w.%]*", w.text)
    ]


def stdin_text(command: Command, ctx: Context) -> str | None:
    """명령이 표준 입력으로 받는 글(here-document, `echo … |`, 같은 입력에서 쓴 파일).

    모르면 None.
    """
    if not command.feeders:
        if command.stdin is not None:
            return command.stdin
        return ctx.files.get(command.stdin_file) if command.stdin_file else None
    parts: list[str] = []
    for feeder in command.feeders:
        text = echo_text(feeder)
        words = feeder.words
        if text is None and words and all(w.quoted for w in words):
            text = "\n".join(w.text.rstrip(",") for w in words)  # PowerShell 문자열 목록
        if text is None and words and words[0].text.lower() in ("cat", "type", "get-content", "gc"):
            if feeder.stdin is not None:
                text = feeder.stdin
            elif len(words) == 2:
                text = ctx.files.get(words[1].text)
        if text is None:
            return None
        parts.append(text)
    return "\n".join(parts)


# --- nvme-cli

# 데이터를 쓰거나 장치 상태를 바꾸는 내장 명령. 출처: nvme-cli completions/bash-nvme-completion.sh.
_NVME_DESTRUCTIVE = {
    "format": "미디어 포맷(데이터 삭제)",
    "sanitize": "Sanitize(데이터 삭제)",
    "sanitize-ns": "네임스페이스 Sanitize(데이터 삭제)",
    "write": "LBA 쓰기",
    "write-zeroes": "LBA 0 쓰기",
    "write-uncor": "LBA를 정정 불가로 표시",
    "dsm": "Dataset Management(TRIM/Deallocate)",
    "copy": "LBA 복사(쓰기)",
    "fw-download": "펌웨어 다운로드",
    "fw-commit": "펌웨어 커밋/활성화",
    "fw-activate": "펌웨어 활성화",
    "delete-ns": "네임스페이스 삭제",
    "create-ns": "네임스페이스 생성",
    "attach-ns": "네임스페이스 연결 변경",
    "detach-ns": "네임스페이스 분리",
    "capacity-mgmt": "용량 구성 변경",
    "virt-mgmt": "가상화 자원 변경",
    "reset": "컨트롤러 리셋",
    "subsystem-reset": "서브시스템 리셋",
    "admin-passthru": "임의 Admin 명령",
    "io-passthru": "임의 I/O 명령",
    "nvme-mi-send": "임의 NVMe-MI 명령",
    "security-send": "보안 명령(잠금/삭제 가능)",
    "set-feature": "기능 설정 변경",
    "set-property": "컨트롤러 속성 변경",
    "set-reg": "컨트롤러 레지스터 쓰기",
    "dir-send": "Directive 설정 변경",
    "io-mgmt-send": "I/O 관리 명령",
    "lockdown": "명령/기능 잠금",
    "resv-acquire": "예약 획득/선점",
    "resv-register": "예약 키 등록",
    "resv-release": "예약 해제",
}
# 조회뿐인 내장 명령. 출처: nvme-cli v2.11 `nvme-builtin.h`의 명령 설명. `device-self-test`는 사용자
# 데이터에 영향이 없다(NVMe Base Specification "Device Self-test").
_NVME_READ = frozenset(
    """
    list list-subsys id-ctrl id-ns id-ns-granularity id-ns-lba-format list-ns list-ctrl nvm-id-ctrl
    nvm-id-ns nvm-id-ns-lba-format primary-ctrl-caps list-secondary cmdset-ind-id-ns ns-descs
    id-nvmset id-uuid id-iocs id-domain list-endgrp get-ns-id get-log telemetry-log fw-log
    changed-ns-list-log smart-log ana-log error-log effects-log endurance-log predictable-lat-log
    pred-lat-event-agg-log persistent-event-log endurance-event-agg-log lba-status-log
    resv-notif-log boot-part-log phy-rx-eom-log get-feature self-test-log supported-log-pages
    fid-support-effects-log mi-cmd-support-effects-log media-unit-stat-log
    supported-cap-config-log get-property security-recv get-lba-status resv-report compare read
    verify sanitize-log show-regs get-reg show-hostnqn show-topology io-mgmt-recv device-self-test
    """.split()  # noqa: SIM905 - 출처의 명령 이름 표를 그대로 둔다
)
# `nvme <플러그인> <하위 명령>` 중 쓰기·상태 변경. 벤더 플러그인 공통으로 `set-*`·`clear-*`도 본다.
_NVME_PLUGIN_DESTRUCTIVE: dict[str, frozenset[str]] = {
    "zns": frozenset(
        (
            *("reset-zone", "finish-zone", "offline-zone", "open-zone", "close-zone"),
            *("set-zone-desc", "zone-append", "zone-mgmt-send", "zrwa-flush-zone"),
        )
    ),
    "sed": frozenset(("initialize", "lock", "unlock", "password", "revert")),
    "ns": frozenset(("attach", "create", "delete", "detach")),
    "fw": frozenset(("activate", "commit", "download")),
    "resv": frozenset(("acquire", "register", "release")),
    "rpmb": frozenset(("program-key", "write-config", "write-data")),
    "security": frozenset(("send",)),
    "dir": frozenset(("send",)),
    "io-mgmt": frozenset(("send",)),
    "nvme-mi": frozenset(("send",)),
    "fdp": frozenset(("set-events", "update", "feature")),
    "lm": frozenset(("create-cdq", "delete-cdq", "set-cdq", "migration-send", "track-send")),
    "sfx": frozenset(("change-cap", "expand-cap")),
    "wdc": frozenset(
        ("drive-resize", "namespace-resize", "purge", "vs-telemetry-controller-option")
    ),
    "sndk": frozenset(("drive-resize", "namespace-resize", "vs-telemetry-controller-option")),
    "micron": frozenset(
        (
            *("select-download", "vs-smbus-option", "vs-telemetry-controller-option"),
            "latency-tracking",
        )
    ),
    "memblaze": frozenset(("select-download", "lat-set-feature-x")),
    "intel": frozenset(("lat-stats-tracking",)),
    "ocp": frozenset(("eol-plp-failure-mode",)),
}
# 플러그인 하위 명령 중 조회뿐인 것. 출처: nvme-cli v2.11 `plugins/*/*-nvme.h`의 명령 설명.
_SMART = "smart-log-add"
_NVME_PLUGIN_READ: dict[str, frozenset[str]] = {
    "zns": frozenset(
        ("list", "id-ctrl", "id-ns", "report-zones", "changed-zone-list", "zone-mgmt-recv")
    ),
    "sed": frozenset(("discover",)),
    "fdp": frozenset(("configs", "usage", "stats", "events", "status")),
    "ocp": frozenset(
        (
            *("smart-add-log", "latency-monitor-log", "internal-log", "fw-activate-history"),
            *("unsupported-reqs-log", "error-recovery-log", "device-capability-log"),
            *("telemetry-string-log", "tcg-configuration-log", "hardware-component-log"),
        )
    ),
    "wdc": frozenset(
        (
            *("id-ctrl", "vs-internal-log", "vs-nand-stats", "vs-smart-add-log", "drive-log"),
            *("vs-fw-activate-history", "enc-get-log", "log-page-directory", "vs-drive-info"),
            *("vs-temperature-stats", "capabilities", "vs-pcie-stats", "vs-cloud-log"),
            "vs-hw-rev-log",
        )
    ),
    "intel": frozenset(
        ("id-ctrl", "internal-log", "lat-stats", "market-name", _SMART, "temp-stats")
    ),
    "micron": frozenset(
        (
            *("vs-temperature-stats", "vs-pcie-stats", "vs-internal-log", "vs-nand-stats"),
            *("vs-smart-ext-log", "vs-drive-info", "plugin-version", "cloud-ssd-plugin-version"),
            *("log-page-directory", "vs-fw-activate-history", "latency-stats", "latency-logs"),
            "vs-smart-add-log",
        )
    ),
    "solidigm": frozenset(
        (
            *("id-ctrl", _SMART, "vs-smart-add-log", "vs-internal-log", "garbage-collect-log"),
            *("market-log", "parse-telemetry-log", "vs-fw-activate-history"),
            *("log-page-directory", "temp-stats", "vs-drive-info"),
        )
    ),
    "seagate": frozenset(
        (
            *("vs-temperature-stats", "vs-log-page-sup", "vs-smart-add-log", "vs-pcie-stats"),
            *("vs-internal-log", "vs-fw-activate-history", "plugin-version"),
            "cloud-ssd-plugin-version",
        )
    ),
    "memblaze": frozenset(
        (
            *(_SMART, "lat-stats-print", "lat-log-print", "smart-log-add-x", "lat-get-feature-x"),
            *("lat-stats-print-x", "lat-log-print-x", "perf-stats-print-x"),
        )
    ),
    "sfx": frozenset((_SMART, "lat-stats", "query-cap", "dump-evtlog")),
    "toshiba": frozenset(("vs-smart-add-log", "vs-internal-log")),
    "shannon": frozenset((_SMART, "id-ctrl")),
    "huawei": frozenset(("list", "id-ctrl")),
    "netapp": frozenset(("smdevices", "ontapdevices")),
    "dera": frozenset((_SMART,)),
    "dapustor": frozenset((_SMART,)),
    "ymtc": frozenset((_SMART,)),
    "ssstc": frozenset((_SMART,)),
    "inspur": frozenset(("nvme-vendor-log",)),
    "transcend": frozenset(("healthvalue", "badblock")),
    "virtium": frozenset(("show-identify",)),
    "amzn": frozenset(("id-ctrl",)),
    "dell": frozenset(("id-ctrl",)),
    "nvidia": frozenset(("id-ctrl",)),
    "nbft": frozenset(("show",)),
}
# `nvme feat <기능>`은 값을 주면 설정을 바꾼다. 조회와 구분하지 않는다.
_NVME_ALWAYS_PLUGINS = frozenset(("feat",))
# Admin 명령 중 조회뿐인 opcode: Get Log Page(0x02), Identify(0x06), Get Features(0x0A).
_NVME_ADMIN_READ_OPCODES = frozenset((0x02, 0x06, 0x0A))


def _admin_read(call: Call) -> bool:
    """`admin-passthru`의 opcode가 조회 명령인가."""
    for position, text in enumerate(call.low):
        value = None
        if text.startswith("--opcode="):
            value = text.partition("=")[2]
        elif text in ("--opcode", "-o", "-O") and position + 1 < len(call.low):
            value = call.low[position + 1]
        if value is not None:
            try:
                return int(value, 0) in _NVME_ADMIN_READ_OPCODES
            except ValueError:
                return False
    return False


def _nvme(call: Call) -> DeviceOp | None:
    # `nvme <명령>` 또는 `nvme <플러그인> <명령>`. 옵션 값이 앞에 올 수 있어 두 단어를 본다.
    words = [t for t in call.low if not t.startswith("-")][:2]
    if not words or words[0] == "help" or words[0] in _NVME_READ:
        return None
    for position, word in enumerate(words):
        if word in _NVME_DESTRUCTIVE:
            if word == "admin-passthru" and _admin_read(call):
                return None
            return call.device_op(f"nvme {word}: {_NVME_DESTRUCTIVE[word]}", f"nvme {word}")
        if word in _NVME_ALWAYS_PLUGINS:
            return call.device_op(f"nvme {word}: 기능 설정(값을 주면 변경)", f"nvme {word}")
        if position + 1 < len(words):
            sub = words[position + 1]
            if sub in _NVME_PLUGIN_READ.get(word, ()) or sub.startswith("get-"):
                return None
            if sub in _NVME_PLUGIN_DESTRUCTIVE.get(word, ()) or sub.startswith(("set-", "clear-")):
                reason = f"nvme {word} {sub}: 쓰기 또는 장치 상태 변경"
                return call.device_op(reason, f"nvme {word} {sub}")
    return None


# --- 쓰기 대상 자리가 정해진 도구


def _dd(call: Call) -> DeviceOp | None:
    # dc3dd는 hof=, ofs=, hofs=도 출력이다.
    outputs = [
        Word(tuple(v.split("=", 1)[1] for v in w.values), w.raw)
        for w in call.args
        if re.match(r"(of|hof|ofs|hofs)=", w.text, re.I)
    ]
    if not outputs:
        return None
    targets, unknown = device_targets(outputs, call.command.cwd)
    if targets:
        return call.op(f"{call.name} of=: 장치에 직접 쓰기", targets, unknown)
    if unknown:  # `of=$X`, `of=/dev/$X`(`of=$DIR/x.img`는 파일)
        return call.op(f"{call.name} of=: 대상 모름", [], True)
    return None


def _writer(call: Call) -> DeviceOp | None:
    """cp(마지막 인수 또는 -t 값), tee·shred(모든 인수), ddrescue(둘째 인수)의 쓰기 대상."""
    operands = _operands(call)
    slot = {"cp": operands[-1:], "ddrescue": operands[1:2]}.get(call.name, operands)
    if call.name == "cp":
        for position, text in enumerate(call.texts):
            if text == "-t" and position + 1 < len(call.args):
                slot = [call.args[position + 1]]
            elif text.startswith("--target-directory="):
                slot = [literal(text.split("=", 1)[1])]
    # cp·tee의 `$X`는 일반 쓰기라 범위 밖이다. `/dev/$X`, sysfs 제거, shred·ddrescue의 모르는
    # 대상은 묻는다.
    bare = call.name in ("shred", "ddrescue")
    targets, unknown = device_targets(slot, call.command.cwd, bare=bare)
    if targets or unknown:
        return call.op(f"{call.name}: 장치에 쓰기", targets, unknown)
    return None


# fio: 이 rw 값만 읽기다. 실행하지 않거나 쓰지 않는 옵션(`--readonly`는 쓰기와 trim을 막는다).
_FIO_READ_RW = frozenset(("read", "randread"))
_FIO_NO_WRITE = frozenset(
    ("readonly", "showcmd", "parse-only", "verify_only", "enghelp", "cmdhelp", "version", "help")
)
_FIO_JOB_FILE = re.compile(r"[\\/]|\.(fio|ini|job|cfg|conf)$", re.I)


def _fio(call: Call) -> DeviceOp | None:
    """쓰기 rw가 하나라도 있고 대상 파일이 장치면 파괴적이다.

    작업 파일은 같은 입력에서 쓴 것(`-`는 표준 입력)만 읽고, 볼 수 없으면 대상 모름이다. 작업이
    여럿이어도 어느 작업이 어느 파일에 쓰는지 따지지 않고 합쳐서 본다. SPDK 주소(`traddr=`)는
    문자열만으로 장치에 대응하지 못하므로 대상 모름이다.
    """
    if any(t.lstrip("-").split("=")[0] in _FIO_NO_WRITE for t in call.low if t.startswith("-")):
        return None
    modes: list[str] = []
    files: list[str] = []
    jobs: list[Word] = []
    args = call.args
    position = 0
    while position < len(args):
        word = args[position]
        text = word.text
        if text.startswith("-") and text != "-":
            key, eq, _ = text.lstrip("-").partition("=")
            key = key.lower()
            values = [v.partition("=")[2] for v in word.values]
            if not eq and position + 1 < len(args) and not args[position + 1].text.startswith("-"):
                following = args[position + 1]
                if not (_FIO_JOB_FILE.search(following.text) and key not in ("filename", "output")):
                    values = list(following.values)
                    position += 1
            if key in ("rw", "readwrite"):
                modes += values
            elif key == "filename":
                for value in values:
                    parts = [value] if "trtype" in value else re.split(r"(?<!\\):", value)
                    files += [part for part in parts if part]
        else:
            jobs.append(word)
        position += 1
    unknown_job = False
    for job in jobs:
        if job.text == "-":
            body = stdin_text(call.command, call.ctx)
        else:
            body = None if job.unknown else call.ctx.files.get(job.text)
        if body is None:
            unknown_job = True
            continue
        modes += re.findall(r"(?m)^\s*(?:rw|readwrite)\s*=\s*(\S+)", body)
        files += re.findall(r"(?m)^\s*filename\s*=\s*(\S+)", body)
    writes = [mode for mode in modes if mode.split(":")[0].lower() not in _FIO_READ_RW]
    if unknown_job:
        return call.op("fio 작업 파일: 내용을 볼 수 없음(쓰기일 수 있음)", [], True)
    if not writes:
        return None
    reason = f"fio --rw={writes[0].replace(UNKNOWN, '…')}: 장치에 쓰기"
    targets, unknown = device_targets([literal(f) for f in files], call.command.cwd)
    if targets or unknown or any("trtype" in f for f in files):
        return call.op(reason, targets, unknown or not targets)
    return None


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
    if any(_short_flags(t) & {"w", "n"} for t in call.texts):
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
        if "w" in _short_flags(text):
            return call.device_op("hdparm -w: 장치 리셋")
    return None


def _list_or_edit(tool: str, safe_flags: set[str], safe_long: set[str]) -> Rule:
    """조회 옵션(`-l` 등)이 없으면 대화형 편집으로 본다."""

    def rule(call: Call) -> DeviceOp | None:
        for text in call.texts:
            if text.lower() in safe_long or _short_flags(text) & safe_flags:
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
    flags: set[str] = set().union(*(_short_flags(t) for t in call.texts))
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


def _subcommand(tool: str, writes: dict[str, str], reads: frozenset[str] = frozenset()) -> Rule:
    """첫 위치 인수가 하위 명령인 도구. 조회 하위 명령이면 None."""

    def rule(call: Call) -> DeviceOp | None:
        operands = [t for t in call.low if not t.startswith("-")]
        if operands[:1] and operands[0] in reads:
            return None
        for text in call.low:
            if text in writes:
                return call.device_op(f"{tool} {text}: {writes[text]}")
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
            _short_flags(text) & {"s", "c", "D", "C"}
        ):
            return call.device_op(f"sdparm {key}: 모드 페이지·장치 상태 변경")
    return None


def _sg_persist(call: Call) -> DeviceOp | None:
    """기본은 조회(--in). --out이면 예약을 바꾼다."""
    if any(t.lower() == "--out" or "o" in _short_flags(t) for t in call.texts):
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


# 모의 실행 옵션. 출처: mke2fs(8) `-n`, mkfs.xfs(8) `-N`, mkntfs(8) `-n`/`--no-action`.
_MKFS = re.compile(r"mkfs(?:\..+)?|mkfs_\w+|mke2fs|mkntfs|mkdosfs|mkexfatfs|mkswap")
_MKFS_DRY_RUN = {
    "mke2fs": ("-n",),
    "mkfs.ext2": ("-n",),
    "mkfs.ext3": ("-n",),
    "mkfs.ext4": ("-n",),
    "mkfs.xfs": ("-N",),
    "mkntfs": ("-n", "--no-action"),
    "mkfs.ntfs": ("-n", "--no-action"),
}


def _mkfs(call: Call) -> DeviceOp | None:
    name = call.name
    texts = call.texts
    if name == "mkfs":  # `mkfs -t ext4 …`는 `mkfs.ext4 …`를 실행한다
        for position, text in enumerate(texts[:-1]):
            if text in ("-t", "--type"):
                name = "mkfs." + texts[position + 1].lower()
    if any(t in _MKFS_DRY_RUN.get(name, ()) for t in texts):
        return None
    return call.device_op(f"{call.name}: 파일 시스템 생성(기존 데이터 삭제)")


_FSCK = re.compile(r"fsck(?:\..+)?|e2fsck|xfs_repair|dosfsck|fsck_\w+|ntfsfix")


def _fsck(call: Call) -> DeviceOp | None:
    """수리는 메타데이터를 고쳐 쓴다. `-n`(검사만)·`-N`(실행하지 않음)은 정상이다."""
    if any(_short_flags(t) & {"n", "N"} for t in call.texts) or "--no-action" in call.low:
        return None
    return call.device_op(f"{call.name}: 파일 시스템 수리(메타데이터 쓰기)")


# --- Windows


def _format(call: Call) -> DeviceOp | None:
    """`format D:`. posix(Git Bash 등)에서는 드라이브 글자가 리터럴일 때만 본다."""
    drives = [v.rstrip("\\").upper() for w in call.args for v in w.values if DRIVE.fullmatch(v)]
    if drives:
        return call.op("format: 볼륨 포맷", list(dict.fromkeys(drives)), False)
    operands = [w for w in call.args if not w.text.startswith(("-", "/"))]
    if call.shell != "posix" and any(w.unknown for w in operands):
        return call.op("format: 볼륨 포맷(대상 모름)", [], True)
    return None


_DISKPART_DANGER = re.compile(
    r"(?i)\b(clean|format|delete|create|convert|assign|remove|extend|shrink|attributes|offline"
    r"|online|active|uniqueid|merge)\b"
)


def _diskpart_script(call: Call) -> str | None:
    script = stdin_text(call.command, call.ctx)
    if script is not None:
        return script
    if "/s" in call.low:
        path = (
            call.texts[call.low.index("/s") + 1]
            if call.low.index("/s") + 1 < len(call.texts)
            else ""
        )
        script = call.ctx.files.get(path)
        if script is None and re.search(
            r"(?im)^\W*(?:echo\s+)?select\s+(disk|volume)", call.source
        ):
            script = call.source  # 같은 입력의 다른 방식(Set-Content 등)으로 만든 스크립트
    return script


def _diskpart(call: Call) -> DeviceOp | None:
    """표준 입력·`/s` 스크립트에 바꾸는 명령이 있으면 `select disk`·`select volume`을 대상으로 한다.

    스크립트를 볼 수 없으면(대화형, 모르는 파일) 대상 모름으로 묻는다.
    """
    script = _diskpart_script(call)
    if script is None:
        return call.op("diskpart: 스크립트 내용을 볼 수 없음(디스크 편집 가능)", [], True)
    danger = _DISKPART_DANGER.search(script)
    if not danger:
        return None
    targets = ["disk:" + n for n in re.findall(r"(?i)\bsel(?:ect)?\s+dis(?:k)?\s+(\d+)\b", script)]
    targets += [
        x.upper() + ":" if x.isalpha() else "volume:" + x
        for x in re.findall(r"(?i)\bsel(?:ect)?\s+vol(?:ume)?\s+([a-z]|\d+)\b", script)
    ]
    unknown = bool(re.search(r"(?i)select\s+(disk|volume)\s+(?![\da-z]\b)", script)) or not targets
    return call.op(f"diskpart {danger.group(1).lower()}", list(dict.fromkeys(targets)), unknown)


# PowerShell 저장소 cmdlet의 대상 매개변수: 디스크 번호, 드라이브 문자, 파이프 대신 넘긴 객체,
# 대상 모름(계약의 대상 표기가 없는 선택자), 대상이 아님.
_PS_PARAMS: dict[str, str] = {
    "-number": "disk",
    "-disknumber": "disk",
    "-devicenumber": "disk",
    "-driveletter": "drive",
    "-inputobject": "object",
    **dict.fromkeys(
        (
            *("-uniqueid", "-friendlyname", "-serialnumber", "-path", "-objectid"),
            *("-filesystemlabel", "-diskid", "-diskpath", "-volumeid", "-partitionid"),
            *("-diskuniqueid", "-storagepoolfriendlyname", "-storagepooluniqueid"),
            "-storagepoolname",
        ),
        "unknown",
    ),
    "-partitionnumber": "none",
}
_PS_SWITCHES = frozenset(
    (
        *("-removedata", "-removeoem", "-passthru", "-force", "-usemaximumsize", "-full"),
        *("-assigndriveletter", "-whatif", "-wi", "-confirm", "-asjob", "-retrim", "-defrag"),
        *("-analyze", "-slabconsolidate", "-tieroptimize", "-verbose", "-isdefault"),
    )
)
_PS_DISK_SOURCES = frozenset(
    ("get-disk", "get-physicaldisk", "get-partition", "get-volume", "new-partition")
)


_PS_PIPE_DEPTH = 8


# 새로 만들 것의 값이라 대상이 아닌 매개변수(만들 파티션·볼륨에 붙일 드라이브 문자·이름·경로).
# Set-Partition `-NewDriveLetter`, Format-Volume `-NewFileSystemLabel`, Set-Disk `-Guid` 같은 것은
# 애초에 대상 매개변수 표에 없어 값으로 건너뛴다.
_PS_NEW_VALUES: dict[str, frozenset[str]] = {
    "new-partition": frozenset(("-driveletter",)),
    "new-volume": frozenset(("-driveletter", "-friendlyname", "-accesspath")),
}


def ps_targets(
    words: list[Word], feeders: list[Command], depth: int = 0, cmdlet: str = ""
) -> tuple[list[str], bool]:
    """PowerShell 저장소 cmdlet의 대상: 매개변수, 첫 위치 인수(디스크 번호), 파이프 입력."""
    new_values = _PS_NEW_VALUES.get(cmdlet, frozenset())
    targets: list[str] = []
    unknown = False
    positional: list[Word] = []
    position = 0
    while position < len(words):
        text = words[position].text
        key, colon, value = text.partition(":") if text.startswith("-") else (text, "", "")
        key = key.lower()
        if text.startswith("-") and key in _PS_PARAMS:
            kind = "none" if key in new_values else _PS_PARAMS[key]
            if colon:
                values = [value]
            elif position + 1 < len(words):
                position += 1
                values = list(words[position].values)
            else:
                values = [UNKNOWN]
            items = [i.strip() for v in values for i in v.split(",")] if kind != "none" else []
            for item in items:
                if kind == "unknown" or UNKNOWN in item or not item:
                    unknown = True
                elif kind == "drive":
                    targets.append(item.rstrip(":").upper() + ":")
                elif ":" in item or re.fullmatch(r"\d+", item):
                    targets.append(item if ":" in item else "disk:" + item)
                else:
                    unknown = True
        elif text.startswith("-"):
            following = words[position + 1].text if position + 1 < len(words) else "-"
            if key not in _PS_SWITCHES and not colon and not following.startswith("-"):
                position += 1  # 매개변수 값
        else:
            positional.append(words[position])
        position += 1
    if not targets and positional:
        first = positional[0]
        if re.fullmatch(r"\d+", first.text):
            targets.append("disk:" + first.text)
        elif DRIVE.fullmatch(first.text + ":") or DRIVE.fullmatch(first.text):
            targets.append(first.text.rstrip(":\\").upper() + ":")
        elif first.unknown:
            unknown = True
    if targets or unknown or not feeders:
        return targets, unknown or not targets
    source = feeders[-1]
    name = source.words[0].text.lower() if source.words else ""
    if (name in _PS_DISK_SOURCES or name in _CMDLETS) and depth < _PS_PIPE_DEPTH:
        # `-PassThru`로 넘기는 cmdlet 포함
        return ps_targets(source.words[1:], source.feeders, depth + 1, name)
    if len(source.words) == 1 and source.words[0].raw.startswith("$"):
        values = source.words[0].values
        if all(UNKNOWN not in v for v in values):
            return [v if ":" in v else "disk:" + v for v in values], False
    return [], True


# Windows 저장소 cmdlet: (표시 이름, 사유). `-WhatIf`를 지원하는 것은 Windows PowerShell 5.1의
# `Get-Command`로 확인했다(New-Partition, New-Volume, Reset-PhysicalDisk, Update-StorageFirmware,
# Set-Disk는 지원하지 않는다).
_CMDLETS = {
    "format-volume": ("Format-Volume", "볼륨 포맷"),
    "clear-disk": ("Clear-Disk", "디스크 초기화(데이터 삭제)"),
    "initialize-disk": ("Initialize-Disk", "파티션 테이블 생성"),
    "remove-partition": ("Remove-Partition", "파티션 삭제"),
    "new-partition": ("New-Partition", "파티션 생성"),
    "resize-partition": ("Resize-Partition", "파티션 크기 변경"),
    "new-volume": ("New-Volume", "볼륨 생성/포맷"),
    "reset-physicaldisk": ("Reset-PhysicalDisk", "디스크 초기화"),
    "update-storagefirmware": ("Update-StorageFirmware", "펌웨어 갱신"),
    "set-disk": ("Set-Disk", "디스크 상태 변경(오프라인·읽기 전용·파티션 형식)"),
    "set-partition": ("Set-Partition", "파티션 속성 변경(드라이브 문자·오프라인 등)"),
    "repair-volume": ("Repair-Volume", "파일 시스템 수리(쓰기)"),
}
_WHAT_IF = frozenset(
    (
        *("format-volume", "clear-disk", "initialize-disk", "remove-partition"),
        *("resize-partition", "set-partition"),
    )
)
# Set-Disk: 이 값을 켜거나 파티션 형식·서명을 바꿀 때만 파괴적이다(되돌리는 `$false`는 정상).
_SET_DISK_FLAGS = frozenset(("-isoffline", "-isreadonly"))
_SET_DISK_CHANGES = frozenset(("-partitionstyle", "-signature", "-guid"))


def _set_disk_changes(call: Call) -> bool:
    for position, low in enumerate(call.low):
        key, colon, value = low.partition(":")
        if key in _SET_DISK_CHANGES:
            return True
        if key in _SET_DISK_FLAGS:
            if not colon:
                value = call.low[position + 1] if position + 1 < len(call.low) else "true"
            if value.lstrip("$") not in ("false", "0"):
                return True
    return False


def _cmdlet(call: Call) -> DeviceOp | None:
    switches = {
        t for w, t in zip(call.args, call.low, strict=True) if t.startswith("-") and not w.quoted
    }
    if "-?" in switches:
        return None
    if call.name in _WHAT_IF and switches & {"-whatif", "-wi", "-whatif:$true", "-wi:$true"}:
        return None  # 무엇을 할지만 출력한다
    if call.name == "set-disk" and not _set_disk_changes(call):
        return None
    if call.name == "repair-volume" and not switches & {"-offlinescanandfix", "-spotfix"}:
        return None  # `-Scan`은 검사만
    tool, reason = _CMDLETS[call.name]
    targets, unknown = ps_targets(call.args, call.command.feeders, cmdlet=call.name)
    return call.op(f"{tool}: {reason}", targets, unknown, tool)


def _windows_volume(reason: str, needs: Callable[[list[str]], bool]) -> Rule:
    """chkdsk·convert·defrag: 드라이브 문자 대상. `needs`가 참인 옵션일 때만 바꾼다."""

    def rule(call: Call) -> DeviceOp | None:
        if not needs(call.low):
            return None
        drives = [t.rstrip("\\").upper() for t in call.texts if DRIVE.fullmatch(t)]
        return call.op(reason, drives, not drives)

    return rule


def _cipher(call: Call) -> DeviceOp | None:
    """`cipher /w:E:\\dir`는 그 볼륨의 빈 공간 전체를 덮어쓴다."""
    for word in call.args:
        if word.text.lower().startswith("/w:"):
            path = word.text[3:]
            if DRIVE.match(path) and UNKNOWN not in path[:2]:
                return call.op("cipher /w: 볼륨 빈 공간 덮어쓰기", [path[:2].upper()], False)
            return call.op("cipher /w: 볼륨 빈 공간 덮어쓰기(대상 모름)", [], True)
    return None


def _diskspd(call: Call) -> DeviceOp | None:
    if not any(re.fullmatch(r"-w[1-9]\d*", t) for t in call.low):
        return None
    targets = ["disk:" + t[1:] for t in call.low if re.fullmatch(r"#\d+", t)]
    targets += [t.rstrip("\\").upper() for t in call.texts if DRIVE.fullmatch(t)]
    files = [t for t in call.low if not t.startswith(("-", "#")) and not DRIVE.fullmatch(t)]
    if targets or not files:
        return call.op("diskspd -w: 쓰기 부하", targets, not targets)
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
    "nvme": _nvme,
    **dict.fromkeys(("dd", "dcfldd", "dc3dd", "sg_dd", "sgp_dd", "sgm_dd"), _dd),
    **dict.fromkeys(("cp", "tee", "shred", "ddrescue"), _writer),
    "fio": _fio,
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
        "blkzone",
        {
            "reset": "존 쓰기 포인터 리셋(데이터 삭제)",
            "finish": "존 상태 변경",
            "open": "존 상태 변경",
            "close": "존 상태 변경",
        },
        _BLKZONE_READ,
    ),
    "cryptsetup": _subcommand(
        "cryptsetup",
        {
            "luksformat": "LUKS 포맷",
            "erase": "키 슬롯 삭제",
            "lukserase": "키 슬롯 삭제",
            "reencrypt": "재암호화",
        },
        _CRYPTSETUP_READ,
    ),
    "zpool": _subcommand(
        "zpool",
        {"create": "풀 생성", "destroy": "풀 삭제", "labelclear": "레이블 삭제"},
        _ZPOOL_READ,
    ),
    "mdadm": _mdadm,
    "pvcreate": _always("pvcreate: LVM 물리 볼륨 생성"),
    "pvremove": _always("pvremove: LVM 물리 볼륨 삭제"),
    "vgremove": _always("vgremove: LVM 볼륨 그룹 삭제"),
    "lvremove": _always("lvremove: LVM 논리 볼륨 삭제"),
    "fwupdmgr": _subcommand(
        "fwupdmgr",
        dict.fromkeys(("install", "update", "upgrade", "reinstall", "downgrade"), "펌웨어 갱신"),
        _FWUPD_READ,
    ),
    "fwupdtool": _subcommand(
        "fwupdtool",
        dict.fromkeys(("install", "install-blob", "update"), "펌웨어 갱신"),
        _FWUPD_READ,
    ),
    "sedutil-cli": _sedutil,
    "vgcreate": _always("vgcreate: LVM 볼륨 그룹 생성(물리 볼륨 레이블 쓰기)"),
    "vgextend": _always("vgextend: LVM 볼륨 그룹 확장(물리 볼륨 레이블 쓰기)"),
    "bmaptool": _subcommand("bmaptool", {"copy": "이미지 쓰기"}),
    "sdparm": _sdparm,
    "format": _format,
    "diskpart": _diskpart,
    **dict.fromkeys(_CMDLETS, _cmdlet),
    "chkdsk": _windows_volume(
        "chkdsk: 볼륨 수리",
        lambda low: bool({"/f", "/r", "/x", "/b", "/spotfix", "/offlinescanandfix"} & set(low)),
    ),
    "convert": _windows_volume(
        "convert: 파일 시스템 변환", lambda low: any(t.startswith("/fs") for t in low)
    ),
    "cipher": _cipher,
    "diskspd": _diskspd,
}

# `--help`를 도움말로 처리한다고 확인하지 못한 도구(Windows 명령, cmdlet, 인수를 직접 해석하는
# hdparm, 대화형 gdisk·cfdisk).
_NO_HELP_EXEMPTION = frozenset(
    ("hdparm", "gdisk", "cfdisk", "format", "diskpart", "chkdsk", "convert", "cipher", *_CMDLETS)
)


def _asks_help(texts: list[str]) -> bool:
    """getopt 계열 도구가 도움말·버전만 내고 끝나는가.

    `--` 뒤(위치 인수)와 짧은 옵션 바로 뒤(그 옵션의 값일 수 있다: `wipefs -t --help`)는 세지
    않는다. 긴 옵션은 값을 `=`로 붙인다고 본다(`--force --help`는 도움말).
    """
    previous = ""
    for text in texts:
        if text == "--":
            return False
        if text.lower() in ("--help", "--version") and not re.fullmatch(r"-\w", previous):
            return True
        previous = text
    return False


def find_rule(name: str) -> Rule | None:
    rule = RULES.get(name)
    if rule is None and _MKFS.fullmatch(name):
        return _mkfs
    if rule is None and _FSCK.fullmatch(name):
        return _fsck
    return rule


# --- 규칙이 없는 명령

# 장치 경로를 인수로 받아도 읽기만 하거나 데이터를 바꾸지 않는 흔한 명령. 이 밖의 모르는 명령
# (스크립트, 경로로 실행한 프로그램, python·bash 같은 실행기)은 장치 경로 인수를 대상으로 묻는다.
_READ_ONLY = frozenset(
    """
    ls dir stat file lsblk blkid udevadm echo printf print readlink realpath basename dirname
    cat tac head tail less more hexdump hd od xxd strings md5sum sha1sum sha256sum sha512sum
    b2sum cksum cmp diff pv wc grep egrep fgrep rg findstr type find tree du df findmnt lsof
    fuser mount umount partprobe partx kpartx blockdev losetup smartctl lsscsi sginfo
    sg_inq sg_readcap sg_logs sg_vpd sg_modes sg_turs sg_luns sg_opcodes sg_ses sg_get_config
    sg_map sg_map26 sg_scan sg_requests sg_rdac sg_rep_zones sg_senddiag_read sg_seek
    sg_verify sg_read sg_read_buffer sg_read_long sg_get_lba_status sg_rtpg sg_safte
    iostat blktrace btrace blkparse test [ [[ true false export local declare readonly
    typeset set unset alias unalias read cd pushd popd which whereis man help info chmod
    chown chgrp ln sleep wait jq awk sed cut sort uniq tr xxhsum wmic fsutil pvs pvdisplay
    vgs vgdisplay lvs lvdisplay pvscan vgscan lvscan dumpe2fs xfs_info findfs
    """.split()  # noqa: SIM905 - 이름 목록
)
_READ_ONLY_CMDLET = re.compile(
    r"(get|test|select|measure|show|out|write|where|foreach|sort|group|convertto|convertfrom"
    r"|compare|resolve|join|split|format-(table|list|hex|wide|custom))-"
)


def _device_arguments(call: Call) -> DeviceOp | None:
    """규칙이 없는 명령에 장치 경로 인수(`--dev=/dev/x` 값 포함)가 있으면 그 경로가 대상이다.

    내부는 분석하지 않는다. 숫자·이름만 넘기거나 설정 파일·환경 변수로 넘기는 장치는 보지 않는다.
    """
    if (
        call.name in _READ_ONLY
        or _READ_ONLY_CMDLET.match(call.name)
        or call.name in call.ctx.functions
    ):
        return None  # 같은 입력의 함수는 본문을 정의한 자리에서 분석했다
    words = [w for w in call.args if not any(is_sysfs(v.partition("=")[2] or v) for v in w.values)]
    targets, unknown = device_targets(words, bare=False)  # 작업 디렉터리는 보지 않는다(이름일 뿐)
    if not targets and not unknown:
        return None
    return DeviceOp(
        call.name,
        f"{call.name}: 장치 경로를 인수로 받는 실행(내부는 분석하지 않음)",
        tuple(targets),
        unknown,
        argument_only=True,
    )


def check(call: Call) -> DeviceOp | None:
    """도구 규칙을 적용한다. 규칙이 없는 명령은 장치 경로 인수만 본다."""
    rule = find_rule(call.name) or _device_arguments
    if "/?" in call.low:
        return None
    if call.name not in _NO_HELP_EXEMPTION and _asks_help(call.texts):
        return None
    return rule(call)
