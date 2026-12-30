"""Windows 볼륨, diskpart, Storage cmdlet 판정."""

from __future__ import annotations

import re
from collections.abc import Callable

from ssd_studio.safety.lexer import UNKNOWN, Command, Word
from ssd_studio.safety.risk import DeviceOp
from ssd_studio.safety.rule_inputs import DRIVE, Call, Rule, stdin_text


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
        position = call.low.index("/s") + 1
        path = call.texts[position] if position < len(call.texts) else ""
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


RULES: dict[str, Rule] = {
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

NO_HELP_EXEMPTION = ("format", "diskpart", "chkdsk", "convert", "cipher", *_CMDLETS)
