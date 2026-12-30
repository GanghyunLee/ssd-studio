"""명령 분류 결과 (docs 7). 분류기와 호출부가 함께 쓰는 계약이다.

분류기는 알려진 장치 제어 도구의 호출과 장치 경로로의 쓰기를 찾아, 하나마다 무엇을 하는지(사유)와
어느 장치에 하는지(대상)를 `DeviceOp`으로 낸다. 하나라도 있으면 `destructive`다. 조회·도움말·모의
실행은 op를 만들지 않는다.

명령이 다른 호스트·컨테이너 안으로 들어가면 그 경계를 `Hop`으로 따로 낸다. hop은 위험 op가 아니어서
`destructive`·`level`에 영향을 주지 않는다. 안쪽 op는 장치 이름이 이 기계의 것이 아니므로 대상
모름이다(wsl은 같은 기계라 그대로 식별한다).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

RiskLevel = Literal["normal", "destructive"]
HopKind = Literal["remote", "container"]


@dataclass(frozen=True)
class DeviceOp:
    """장치를 바꾸는 호출 하나."""

    tool: str
    """표시용 도구 이름(`nvme format`, `dd`, `Clear-Disk`, `diskpart`). 판정 불가는 `?`."""
    reason: str
    """한국어 한 줄 사유."""
    targets: tuple[str, ...] = ()
    """식별한 대상(정규화하지 않은 리터럴. 형태는 `ssd_studio.safety.rule_inputs` 참고)."""
    target_unknown: bool = False
    """대상 자리 중 값을 모르는 것이 있다(변수, 외부 스크립트, 파이프 입력 등)."""
    argument_only: bool = False
    """명령별 쓰기 규칙 없이 인수에 장치 이름만 발견했다."""


@dataclass(frozen=True)
class Hop:
    """다른 호스트(`remote`)나 컨테이너·다른 루트(`container`)로 들어가는 명령 하나."""

    kind: HopKind
    tool: str
    """표시용 이름(`ssh`, `docker exec`, `kubectl exec`, `nsenter`, `chroot`, `wsl` …)."""
    interactive: bool
    """안쪽 명령 없이 셸로 들어간다(`ssh host`, `docker exec -it c bash`)."""


def undecidable(reason: str) -> DeviceOp:
    """분석 한도·내부 오류. 대상을 모르는 파괴적 op로 둔다."""
    return DeviceOp("?", f"판정 불가: {reason}", (), True)


@dataclass(frozen=True)
class CommandRisk:
    """분류 결과. op가 하나라도 있으면 `destructive`다."""

    ops: tuple[DeviceOp, ...] = ()
    hops: tuple[Hop, ...] = ()
    """들어가는 호스트·컨테이너(위험 판정과 무관)."""

    @property
    def level(self) -> RiskLevel:
        return "destructive" if self.ops else "normal"

    @property
    def destructive(self) -> bool:
        return bool(self.ops)

    @property
    def reasons(self) -> list[str]:
        """op의 사유(중복 제거, 순서 유지)."""
        return list(dict.fromkeys(op.reason for op in self.ops))

    @property
    def targets(self) -> tuple[str, ...]:
        """모든 op의 대상(중복 제거, 순서 유지)."""
        return tuple(dict.fromkeys(t for op in self.ops for t in op.targets))

    @property
    def target_unknown(self) -> bool:
        return any(op.target_unknown for op in self.ops)
