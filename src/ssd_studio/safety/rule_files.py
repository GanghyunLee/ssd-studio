"""쓰기 대상 인수와 파일시스템 도구 판정."""

from __future__ import annotations

import re

from ssd_studio.safety.lexer import UNKNOWN, Word, literal
from ssd_studio.safety.risk import DeviceOp
from ssd_studio.safety.rule_inputs import Call, Rule, device_targets, short_flags, stdin_text


def _operands(call: Call) -> list[Word]:
    """옵션과 숫자 옵션 값(`-b 4096`)을 뺀 인수."""
    return [
        w
        for w in call.args
        if not w.text.startswith("-") and not re.fullmatch(r"\d[\w.%]*", w.text)
    ]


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
    if any(short_flags(t) & {"n", "N"} for t in call.texts) or "--no-action" in call.low:
        return None
    return call.device_op(f"{call.name}: 파일 시스템 수리(메타데이터 쓰기)")


RULES: dict[str, Rule] = {
    **dict.fromkeys(("dd", "dcfldd", "dc3dd", "sg_dd", "sgp_dd", "sgm_dd"), _dd),
    **dict.fromkeys(("cp", "tee", "shred", "ddrescue"), _writer),
    "fio": _fio,
}


def filesystem_rule(name: str) -> Rule | None:
    if _MKFS.fullmatch(name):
        return _mkfs
    if _FSCK.fullmatch(name):
        return _fsck
    return None
