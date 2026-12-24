"""분류 결과와 터미널의 허용 디스크 설정으로 명령 승인 정책을 정한다 (docs 7).

Dev Studio는 `judge_dev`로 명시적인 장치 변경을 확인한다. 아래 표는 SSD Studio 정책이다.
순수 함수다. 터미널 상태(줄이 깨끗한지, 누가 마지막으로 조작했는지)는 호출자가 보고, 허용 디스크
기능이 꺼져 있으면 None, 켰지만 적용할 수 있는 지정이 없으면 빈 튜플로 넘긴다.

| 조건 | 결과 |
|---|---|
| `remote` hop | 실행하지 않는다(`refuse`). 승인을 묻지 않는다 |
| 대화형 `container` hop | 실행은 한다. 실행하면 그 터미널의 지정을 지운다(`clear_designation`) |
| 파괴적이 아님 | `force=False` |
| 파괴적 + 대상 중 시스템 디스크가 있음(`disks`가 있을 때) | `force=True` |
| 시스템 디스크 대상 없음 + 허용 디스크 꺼짐 | `force=False` |
| 파괴적 + 허용 디스크 켜짐 + 허용 목록을 적용할 수 없음 | `force=True` |
| 파괴적 + 모든 대상이 허용 범위에 포함 | `force=False` |

허용 목록으로 승인을 생략하려면 모든 op가 대상을 알아야 한다.
목록 확인 설정을 켜면 현재 조회에 근거한 포함 관계를 사용한다.

`disks`(캐시된 목록의 색인)가 None이면 시스템 디스크 판별과 목록 보강(docs 7.3)이 없다. 별칭
대응(`aliases`)은 hop이 있으면 쓰지 않는다(안쪽 장치 이름은 이 목록의 이름이 아닐 수 있다).

`force=False`는 "모두 허용" 모드에서 묻지 않는다는 뜻이다. "일반" 모드는 언제나 묻는다.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from typing import Literal, cast

from ssd_studio.models import ShellFamily
from ssd_studio.safety import CommandRisk, DeviceOp, Hop, classify_command
from ssd_studio.safety.devices import DiskIndex, covers, system_disk

logger = logging.getLogger(__name__)

FAMILIES: tuple[ShellFamily, ...] = ("posix", "powershell", "cmd")


# --- 분류 ---


def _strings(value: object) -> bool:
    """문자열의 tuple이나 list인가. 문자열 하나는 아니다."""
    if not isinstance(value, (tuple, list)):
        return False
    items = cast(Iterable[object], value)
    return all(isinstance(item, str) for item in items)


def _checked(risk: object) -> CommandRisk:
    """분류기 반환값의 형태를 확인한다. 어긋나면 TypeError(호출자가 분류 실패로 본다)."""
    if not isinstance(risk, CommandRisk):
        raise TypeError(f"classify_command가 {type(risk).__name__}을 돌려줬다")
    if not isinstance(risk.ops, tuple):
        raise TypeError("classify_command가 tuple이 아닌 ops를 돌려줬다")
    for op in cast(tuple[object, ...], risk.ops):
        if not (
            isinstance(op, DeviceOp)
            and isinstance(op.tool, str)
            and isinstance(op.reason, str)
            and _strings(op.targets)
            and isinstance(op.target_unknown, bool)
            and isinstance(op.argument_only, bool)
        ):
            raise TypeError("classify_command가 형태가 맞지 않는 op를 돌려줬다")
    if not isinstance(risk.hops, tuple):
        raise TypeError("classify_command가 tuple이 아닌 hops를 돌려줬다")
    for hop in cast(tuple[object, ...], risk.hops):
        if not (
            isinstance(hop, Hop)
            and hop.kind in ("remote", "container")
            and isinstance(hop.tool, str)
            and isinstance(hop.interactive, bool)
        ):
            raise TypeError("classify_command가 형태가 맞지 않는 hop을 돌려줬다")
    return risk


def _undecidable(reason: str) -> DeviceOp:
    """판정 불가 사유 하나. 대상을 모르는 op로 둔다."""
    return DeviceOp("?", reason, (), True)


def _classify_in(command: str, family: ShellFamily) -> CommandRisk:
    """한 셸 문법으로 분류한다. 분류기 예외와 잘못된 반환값은 판정 불가로 바꾼다.

    판정 불가 op의 승인 여부는 다른 op와 함께 정책에서 정한다.
    """
    try:
        return _checked(classify_command(command, family))
    except Exception as exc:
        # 명령 글과 예외 메시지에는 비밀값이 섞일 수 있어 남기지 않는다.
        logger.error("명령 분류 실패(%s): %s", family, type(exc).__name__)
        return CommandRisk(
            (_undecidable(f"명령을 분류하지 못했다(분류기 오류: {type(exc).__name__})"),)
        )


def classify(command: str, family: ShellFamily | None) -> CommandRisk:
    """`command`를 분류한다. 셸 종류를 모르면(None) 모든 셸 문법으로 검사해 op·hop을 합친다(순서
    유지). 예외를 던지지 않는다: 분류기 예외와 잘못된 반환값은 그 셸의 판정 불가 op가 된다."""
    families = (family,) if family is not None else FAMILIES
    risks = [_classify_in(command, candidate) for candidate in families]
    return CommandRisk(
        tuple(dict.fromkeys(op for risk in risks for op in risk.ops)),
        tuple(dict.fromkeys(hop for risk in risks for hop in risk.hops)),
    )


# --- 정책 ---


@dataclass(frozen=True)
class CommandDecision:
    refuse: tuple[str, ...]
    """다른 호스트로 넘어가는 도구(`ssh` 등). 있으면 실행하지 않는다."""
    force: bool
    """파괴적이고 지정으로 풀리지 않는다. "모두 허용" 모드에서도 묻는다."""
    clear_designation: bool
    """대화형 컨테이너·VM 셸로 들어간다. 실행하면 그 터미널의 허용 디스크 지정을 지운다."""
    covered: frozenset[str]
    """허용 디스크에 포함된 대상."""
    designation_applies: bool
    """적용 가능한 지정이 있다. 카드 표시용."""
    clear_reason: Literal["container_hop", "remote_hop"] = "container_hop"
    """`clear_designation`의 까닭(`test_devices_cleared` 이벤트의 `reason`)."""
    designation_used: bool = False
    """파괴적인데 지정 덕에 "모두 허용"에서 묻지 않는다. 입력 직전에 지정 상태를 다시 확인한다."""
    system: frozenset[str] = frozenset()
    """시스템 디스크에 걸린 op 대상(`system_disk`)."""
    system_reasons: tuple[str, ...] = ()
    """그 근거(카드·Claude 사유 표시용)."""


def decide(
    risk: CommandRisk,
    designated: Sequence[str] | None,
    disks: DiskIndex | None = None,
    *,
    aliases: bool = False,
    require_inventory: bool = False,
) -> CommandDecision:
    """`designated`: None은 허용 디스크 꺼짐 또는 공유 셸 밖, 빈 목록은 켜졌지만 적용할 지정 없음.
    `disks`: 명령이 도는 기계의 캐시된 목록 색인. `aliases`: 별칭 대응을 쓸 수 있는가(docs 7.4).
    """
    refuse = tuple(dict.fromkeys(hop.tool for hop in risk.hops if hop.kind == "remote"))
    clear = any(hop.kind == "container" and hop.interactive for hop in risk.hops)
    devices = tuple(designated or ())
    applies = bool(devices)
    use_aliases = aliases and not risk.hops
    if require_inventory:
        covered = frozenset(
            t for t in risk.targets if use_aliases and disks and disks.alias_covers(devices, t)
        )
    else:
        covered = frozenset(
            t for t in risk.targets if devices and covers(devices, t, disks, aliases=use_aliases)
        )
    system: dict[str, str] = {}
    for t in risk.targets:  # 대상이나, 대상을 포함하는 지정 장치가 시스템 디스크면 묻는다
        names = [t, *(d for d in devices if covers(d, t, disks, aliases=use_aliases))]
        if reason := next(filter(None, (system_disk(n, disks) for n in names)), None):
            system[t] = reason
    if not risk.destructive:
        force = False
    elif system or designated is None:
        force = bool(system)
    else:
        force = not all(
            not op.target_unknown and op.targets and all(t in covered for t in op.targets)
            for op in risk.ops
        )
    used = risk.destructive and applies and not force
    hit, reasons = frozenset(system), tuple(dict.fromkeys(system.values()))
    return CommandDecision(
        refuse, force, clear, covered, applies, "container_hop", used, hit, reasons
    )


# 비저장 장치나 통신 포트도 /dev/ 아래에 있다. 목록 없는 Dev에서 강제 승인을
# 요청할 때는 흔한 블록 장치와 저장 장치 별칭만 인정한다. Windows 대상은
# 분류기가 원시 장치·볼륨·디스크 번호와 일반 파일을 이미 구분한다.
_BLOCK_DEVICE = re.compile(
    r"/dev/(?:(?:sd|hd|vd|xvd)[a-z]+\d*|(?:nvme|ng)\d+(?:n\d+(?:p\d+)?)?"
    r"|(?:mmcblk|md|dm-|sg)\d+(?:p\d+)?|(?:disk/by-[^/]+|mapper|md)/.+|root)"
)


def judge_dev(risk: CommandRisk, disks: DiskIndex | None) -> tuple[CommandRisk, CommandDecision]:
    """공유 허용 목록과 무관하게 명시된 디스크 쓰기만 확인한다. 추가 조회는 없다."""
    explicit = tuple(
        op
        for op in risk.ops
        if not op.argument_only
        and any(
            not t.startswith("/dev/") or _BLOCK_DEVICE.fullmatch(t) or system_disk(t, disks)
            for t in op.targets
        )
    )
    risk = CommandRisk(explicit, risk.hops)
    decision = decide(risk, None, disks)
    if decision.refuse:
        # SSD와 공유하는 셸에서 원격 호스트로 이동하면 기존 지정은 더 이상 유효하지 않다.
        decision = replace(decision, refuse=(), clear_designation=True, clear_reason="remote_hop")
    return risk, replace(decision, force=risk.destructive)


def remote_hop_message(tools: Sequence[str]) -> str:
    """다른 호스트로 넘어가는 명령을 실행하지 않을 때 모델에 돌려줄 안내(한 줄)."""
    return (
        f"Nothing was run: this command logs in to another host ({', '.join(tools)}). SSD Studio "
        "does not let agents hop to other hosts from inside a terminal or command, because the "
        "user cannot see or control where the command then runs. Check terminal_list for an "
        "existing SSH session. Use terminal_run there or select its environment_id for "
        "non-interactive commands. If missing, ask the user to register that host as an SSH "
        "execution environment and use terminal_open. Copying files with scp or rsync is still "
        "allowed."
    )
