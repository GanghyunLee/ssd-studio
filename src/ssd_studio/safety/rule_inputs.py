"""도구 규칙의 입력과 장치 대상 찾기 (docs 7).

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
from ssd_studio.safety.lexer import UNKNOWN, Command, Context, Word, echo_text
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


def short_flags(text: str) -> set[str]:
    """`-wsv` 같은 짧은 옵션 묶음의 글자들(대소문자 유지)."""
    return set(text[1:]) if re.fullmatch(r"-[A-Za-z]+", text) else set()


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
