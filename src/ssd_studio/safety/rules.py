"""도구 규칙 선택, 도움말 예외와 미등록 명령 처리 (§7.2)."""

import re

from ssd_studio.safety import rule_block, rule_files, rule_windows
from ssd_studio.safety.risk import DeviceOp
from ssd_studio.safety.rule_inputs import Call, Rule, device_targets, is_sysfs
from ssd_studio.safety.rule_nvme import nvme

RULES: dict[str, Rule] = {
    "nvme": nvme,
    **rule_files.RULES,
    **rule_block.RULES,
    **rule_windows.RULES,
}

# `--help`를 도움말로 처리한다고 확인하지 못한 도구(Windows 명령, cmdlet, 인수를 직접 해석하는
# hdparm, 대화형 gdisk·cfdisk).
_NO_HELP_EXEMPTION = frozenset(("hdparm", "gdisk", "cfdisk", *rule_windows.NO_HELP_EXEMPTION))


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
    return RULES.get(name) or rule_files.filesystem_rule(name)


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
