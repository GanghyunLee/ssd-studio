"""Claude Code 자체 셸 Tool(`Bash`·`PowerShell`)의 명령 정책 (docs/architecture.md 7.7).

agent-loom Claude Runtime의 `command_policy`(PreToolUse 훅)로 건다. 모든 권한 모드와 하위 에이전트의
호출에서 불린다. 순서는 다음과 같다.

1. 다른 호스트로 넘어가는 명령(`ssh` 등): `deny`. 등록된 실행 환경으로 터미널을 열라고 알린다.
2. 위험한 장치 작업(분류기 op가 있음): `ask`. 카드에 대상과 사유를 보인다.
3. 그 밖: "모두 허용"(SDK `acceptEdits`)이면 `allow`, 그 밖의 모드면 None(SDK 기본 흐름).

Claude의 셸은 Studio 서버가 도는 기계의 로컬 환경에서 돈다. 역할은 그 로컬 환경의 역할이고, 터미널
지정이 없으므로 test 환경이어도 위험한 작업은 묻는다(`decide(risk, role, None, disks)`).
`disks`는 `local` machine의 캐시된 디스크 목록이며(Windows `Bash`는 Git Bash 이름 포함)
조회하지 않는다. 대상 중 시스템 디스크가 있으면 사유에 근거를 붙인다.
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence

from agent_claude import CommandPolicy, CommandRequest, CommandVerdict

from ssd_studio.agent.command_policy import classify, decide, remote_hop_message
from ssd_studio.errors import StudioError
from ssd_studio.models import EnvironmentRole, ShellFamily
from ssd_studio.safety import CommandRisk, DeviceOp
from ssd_studio.services import StudioServices
from ssd_studio.services.environments import claude_shell_environment_id

# Claude가 "모두 허용"으로 보여 주는 SDK 권한 모드.
ALLOW_ALL_MODE = "acceptEdits"
# 이보다 긴 명령은 스레드에서 분류한다(분류기는 동기이고 1만 자에 수십 ms까지 걸린다).
_INLINE_CHARS = 4000
_MAX_REASON_CHARS = 1000  # agent-loom `CommandVerdict` 사유 한도

_FAMILY: dict[str, ShellFamily] = {"Bash": "posix", "PowerShell": "powershell"}


def shell_family(tool_name: str) -> ShellFamily | None:
    """Claude 셸 Tool의 셸 종류. 모르는 Tool이면 None(모든 셸 문법으로 검사한다).

    Windows의 `Bash`는 Git Bash다(POSIX 셸).
    """
    return _FAMILY.get(tool_name)


def local_environment_id(tool_name: str) -> str:
    """그 Tool이 도는 로컬 실행 환경 id. Windows의 `Bash`는 Git Bash(`gitbash`)다.

    `/bootstrap`의 `claude_shell_environments`(docs 9.4)와 같은 함수를 쓴다.
    """
    return claude_shell_environment_id(tool_name)


def _one_line(text: str) -> str:
    return "".join(ch if ch.isprintable() else " " for ch in text)


def _describe(op: DeviceOp) -> str:
    if not op.targets:
        return f"{op.reason} (대상 모름)"
    unknown = ", 그 밖에 모르는 대상" if op.target_unknown else ""
    return f"{op.reason} (대상: {', '.join(op.targets)}{unknown})"


def ask_reason(
    risk: CommandRisk, role: EnvironmentRole | None, system_reasons: Sequence[str] = ()
) -> str:
    """승인 카드에 붙일 사유: 한 줄, 1,000자 이하."""
    found = [_describe(op) for op in risk.ops if op.tool != "?"]
    unknown = [op.reason for op in risk.ops if op.tool == "?"]
    head = "위험한 장치 작업" if found else "저장 장치에 쓰는지 확인할 수 없음"
    reason = f"{head}: " + "; ".join(dict.fromkeys([*found, *unknown]))
    if system_reasons:
        reason += " — 시스템 디스크: " + "; ".join(system_reasons)
    if role == "test":
        reason += " — 테스트 PC지만 Claude 셸에는 터미널의 테스트 SSD 지정이 적용되지 않음"
    reason = _one_line(reason)
    if len(reason) > _MAX_REASON_CHARS:
        reason = reason[: _MAX_REASON_CHARS - 1] + "…"
    return reason


class ClaudeCommandPolicy:
    """`CommandPolicy` 구현. Studio 서비스에서 로컬 환경의 역할을 읽는다."""

    def __init__(self, services: StudioServices) -> None:
        self._services = services

    def role(self, tool_name: str) -> EnvironmentRole | None:
        """로컬 환경의 역할. 환경을 확인할 수 없으면 None(dev로 본다)."""
        try:
            return self._services.environments.get(local_environment_id(tool_name)).role
        except StudioError:
            return None

    async def __call__(self, request: CommandRequest) -> CommandVerdict | None:
        family = shell_family(request.tool_name)
        command = request.command
        if len(command) <= _INLINE_CHARS:
            risk = classify(command, family)
        else:
            risk = await asyncio.to_thread(classify, command, family)
        role = self.role(request.tool_name)
        disks = self._services.disks.index_for(local_environment_id(request.tool_name))
        decision = decide(risk, role, None, disks)
        if decision.refuse:
            return CommandVerdict.deny(remote_hop_message(decision.refuse))
        if decision.force:
            return CommandVerdict.ask(ask_reason(risk, role, decision.system_reasons))
        if request.permission_mode == ALLOW_ALL_MODE:
            return CommandVerdict.allow()
        return None


def claude_command_policy(services: StudioServices) -> CommandPolicy:
    return ClaudeCommandPolicy(services)
