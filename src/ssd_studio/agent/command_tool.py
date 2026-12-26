"""명령 Tool의 승인과 실행 직전 재판정 (docs/architecture.md 6.1, 7).

각 Tool은 생성 시 Workspace 하나에 묶인다. 명령 실행과 터미널 입력은 명령 분류기(`safety`)와
`command_policy`를 거쳐 승인 여부를 정한다.

- `normal`: 일반 승인 요청. "모두 허용" 모드에서는 묻지 않는다.
- `destructive`: 장치를 바꾸는 호출(`DeviceOp`)이 하나 이상 있다. 경고와 사유를 싣는다. 셸이
  실행할 글을 알 수 없거나 분류에 실패하면 판정 불가(`?`) op를 더한다.
  `force`(모두 허용 모드에서도 묻기)는 기본적으로 확인된 시스템 디스크 대상에만 적용한다.
  허용 디스크를 켠 셸에서는 지정으로 대상을 확인할 수 없을 때도 묻는다(`command_policy.decide`).
  목록 확인을 켠 공유 터미널에서 지정으로 쓰기 승인을 생략하기 전에는 목록을 새로 조회한다.
- SSD의 일반 명령은 다른 호스트로 넘어가면(`Hop.kind == "remote"`) 묻지 않고 거부한다.
  원격 접속을 허용하는 도구는 `allows_remote_hops`, Dev의 판정은 `judge_dev`를 따른다.
  대화형 컨테이너·VM 셸로 들어가는 명령은 실행하되, 입력하기 전에 그 터미널의 지정을 지운다.

실행을 시작할 때(`run()`, 터미널 제어를 얻거나 프로세스를 띄우기 전) 판정을 다시 한다. 승인한 뒤
명령 줄이나 실행 대상(실행 환경, 작업 디렉터리, 터미널, 터미널에 남은 입력)이 바뀌었거나 승인 때
없던 op가 생겼거나, 파괴적 판정이 기댄 허용 디스크 설정 버전이 바뀌었으면 실행하지 않고 다시
호출하게 한다. 승인 카드와 다른 명령이 실행되지 않게 하기 위해서다.

셸은 입력 조각이 아니라 누적된 줄(이어 쓰기, 열린 따옴표, 줄 편집 포함)을 실행한다. 셸의 줄 편집을
흉내 내지 않고, 터미널마다 마지막으로 깨끗한 프롬프트였다고 아는 때(에이전트 명령의 정상 종료) 뒤로
에이전트가 보낸 글을 모두 이어 붙여 둔다(`TerminalInputs`). `terminal_send_input`은 그 글에 이번
입력을 붙여 분류한다. 제어 입력 때문에 셸이 실행할 글을 알 수 없거나 `terminal_run`이 남은 글 뒤에
이어질 수 있으면 판정 불가 op를 더한다. 셸 종류를 모르면 모든 셸 문법으로 검사해 op를 합친다.

`approval()`은 캐시로 판정한다. 공통 게이트는 `approval_async()`를 호출하며 쓰기 승인 생략에
필요한 디스크 재조회만 기다린다.
"""

from __future__ import annotations

import logging
from abc import abstractmethod
from collections import OrderedDict
from dataclasses import dataclass, replace
from typing import ClassVar

from agent_core import (
    Tool,
    ToolApprovalRequest,
    ToolContext,
    ToolError,
)
from pydantic import BaseModel

from ssd_studio.agent.command_policy import (
    CommandDecision,
    classify,
    decide,
    judge_dev,
    remote_hop_message,
)
from ssd_studio.agent.groups import TargetGroup, selected_group
from ssd_studio.agent.scope import WorkspaceScope
from ssd_studio.agent.terminal_input import CLEAN_LINE, TerminalLine
from ssd_studio.errors import StudioError
from ssd_studio.models import (
    Environment,
    ShellFamily,
    Terminal,
)
from ssd_studio.safety import CommandRisk, DeviceOp
from ssd_studio.safety.devices import DiskIndex
from ssd_studio.terminal.session import AgentState, WriteGuard

logger = logging.getLogger(__name__)


def _undecidable(reason: str) -> DeviceOp:
    """판정 불가 사유 하나. 대상을 모르는 op로 둔다."""
    return DeviceOp("?", reason, (), True)


def _with_unknown(risk: CommandRisk, reason: str) -> CommandRisk:
    """판정 불가 사유를 더한다."""
    return CommandRisk(tuple(dict.fromkeys([*risk.ops, _undecidable(reason)])), risk.hops)


_DESTRUCTIVE_WARNING = "저장 장치의 데이터를 지우거나 바꿀 수 있습니다. 대상 장치를 확인하세요."
_UNDECIDABLE_WARNING = "이 명령이 저장 장치에 쓰는지 확인할 수 없습니다. 쓰기 대상을 확인하세요."


@dataclass(frozen=True)
class AllowedDevices:
    """명령이 실행될 터미널의 허용 디스크."""

    terminal_id: str
    environment_id: str
    devices: tuple[str, ...]
    version: int
    """지정 버전. 바꾸거나 지울 때마다 오른다. 실행 직전 재판정이 비교한다."""
    user_activity: int
    """판정 때 사용자 조작 횟수. 입력 직전 확인(`_write_guard`)이 비교한다."""
    input_version: int
    blocked: str | None = None
    """지정을 이 호출에 적용하지 않는 까닭(사용자가 마지막으로 조작함, 줄이 깨끗하지 않음,
    프롬프트로 돌아왔는지 모름)."""
    require_inventory: bool = False


@dataclass(frozen=True)
class CommandCall:
    """승인 판단에 쓰는 호출 하나의 내용."""

    details: dict[str, object]
    """승인 카드 내용."""
    text: str
    """분류할 문자열(명령, 또는 셸이 실행할 줄)."""
    family: ShellFamily | None
    """셸 종류. 모르면 None(모든 셸 문법으로 검사한다)."""
    unknown_line: str | None = None
    """셸이 실행할 글이 `text`와 다를 수 있는 까닭. 있으면 판정 불가로 본다."""
    line_after: TerminalLine | None = None
    """`terminal_send_input`: 보낸 뒤 그 터미널에 에이전트가 보낸 글."""
    where: tuple[object, ...] = ()
    """실행 대상(실행 환경, 작업 디렉터리, 터미널, 터미널에 남은 입력). 승인 뒤 바뀌면 실행하지
    않는다."""
    terminal_id: str | None = None
    """명령을 입력할 기존 터미널(대화형 컨테이너 진입 뒤 지정을 지울 곳)."""
    console: tuple[Terminal, int] | None = None
    """승인한 게스트 시리얼과 사용자 입력 버전."""
    test_devices: AllowedDevices | None = None
    """그 터미널이 test 환경이면 지정 상태."""
    refusal: str | None = None
    """묻지 않고 실행하지 않는 까닭(셸이 아닌 산출물 터미널에 명령 실행). 모델에 오류로 돌려준다."""
    disks: DiskIndex | None = None
    """명령이 도는 기계의 캐시된 디스크 목록 색인."""
    aliases: int | None = None
    """지정에 목록의 별칭 대응을 쓸 수 있으면 판정 때 목록 버전(docs 7.4). 입력 직전에 비교한다."""
    check_input: bool = False
    requires_approval_record: bool = False
    """예를 들어 Workspace 파일을 표준 입력으로 보낼 때는 승인 기록 없이 실행할 수 없다."""

    @property
    def designated(self) -> tuple[str, ...] | None:
        """기능이 꺼져 있으면 None, 켜져 있지만 적용할 수 없으면 빈 튜플."""
        devices = self.test_devices
        if devices is None:
            return None
        return () if devices.blocked is not None else devices.devices

    def guard(self, risk: CommandRisk) -> tuple[object, ...] | None:
        """파괴적 판정이 기대는 허용 목록 및 설정 버전."""
        if not risk.destructive:
            return None
        devices = self.test_devices
        return (devices.version if devices else None,)


def _tagged(target: str, decision: CommandDecision) -> str:
    tags: list[str] = []
    if decision.designation_applies:
        tags.append("허용 디스크" if target in decision.covered else "지정 안 됨")
    if target in decision.system:
        tags.append("시스템 디스크")
    return " ".join([target, *(f"[{tag}]" for tag in tags)])


def _describe(op: DeviceOp, decision: CommandDecision | None = None) -> str:
    """카드에 보일 사유: 사유와 대상(모르는 대상이 있으면 그 표시).

    허용 목록을 적용할 수 있으면 대상마다 지정에 포함됐는지, 시스템 디스크면 그 표시를
    붙인다.
    """
    if not op.targets:
        return f"{op.reason} (대상 모름)"
    targets = list(op.targets)
    if decision is not None:
        targets = [_tagged(t, decision) for t in targets]
    unknown = ", 그 밖에 모르는 대상" if op.target_unknown else ""
    return f"{op.reason} (대상: {', '.join(targets)}{unknown})"


def _designation_note(call: CommandCall, decision: CommandDecision) -> str | None:
    """승인 카드의 허용 디스크 항목."""
    devices = call.test_devices
    if devices is None:
        return None
    if devices.blocked is not None:
        return f"적용 안 함: {devices.blocked}"
    if not devices.devices:
        return "지정 없음"
    note = f"지정: {', '.join(devices.devices)}"
    system = sorted(decision.covered & decision.system)
    if system:
        note += f" — 지정에 포함되지만 시스템 디스크라 묻는다({', '.join(system)})"
    elif not decision.force and devices.require_inventory:
        note += " — 승인 생략 전 디스크 목록 재조회 필요"
    elif not decision.force:
        note += " — 모든 대상이 지정에 포함됨(모두 허용 모드에서는 묻지 않음)"
    return note


def _request(
    call: CommandCall, risk: CommandRisk, decision: CommandDecision
) -> ToolApprovalRequest:
    """op가 있으면 경고와 사유를 싣는다. `force`는 정책(`command_policy.decide`)을 따른다.

    장치 도구 op가 있으면 파괴적 경고, 판정 불가(`?`)뿐이면 확인할 수 없다는 경고다. 사유는 장치
    도구 op를 앞에 둔다.
    """
    details = dict(call.details)
    if decision.clear_designation and call.test_devices is not None:
        where = (
            "다른 호스트로 접속하므로"
            if decision.clear_reason == "remote_hop"
            else "컨테이너·VM 셸로 들어가므로"
        )
        details["허용 디스크"] = f"이 명령은 {where} 실행하면 이 터미널의 허용 디스크 지정을 지운다"
    if not risk.destructive:
        return ToolApprovalRequest(details=details, force=decision.force)
    found = [_describe(op, decision) for op in risk.ops if op.tool != "?"]
    unknown = [op.reason for op in risk.ops if op.tool == "?"]
    warning = _DESTRUCTIVE_WARNING if found else _UNDECIDABLE_WARNING
    reasons = list(dict.fromkeys([*found, *unknown]))
    details.update({"경고": warning, "사유": reasons})
    if decision.system_reasons:
        details["시스템 디스크"] = list(decision.system_reasons)
    note = _designation_note(call, decision)
    if note is not None:
        details.setdefault("허용 디스크", note)
    return ToolApprovalRequest(details=details, force=decision.force)


class StudioTool[InputT: BaseModel](Tool[InputT]):
    def __init__(self, scope: WorkspaceScope) -> None:
        self._scope = scope

    def _terminal(self, terminal_id: str) -> Terminal:
        """이 Workspace에서 쓸 수 있는 터미널. 다른 프로젝트의 터미널은 없는 것으로 다룬다."""
        terminal = self._scope.find_terminal(terminal_id)
        if terminal is None:
            raise ToolError(
                f"Terminal '{terminal_id}' was not found in this workspace. "
                "Call terminal_list to see the terminals you can use."
            )
        return terminal

    def _terminal_family(self, terminal: Terminal | None) -> ShellFamily | None:
        if terminal is None:
            return None
        try:
            return self._scope.services.terminals.shell_family(terminal.id)
        except StudioError:
            return None

    def _environment_family(self, environment_id: str) -> ShellFamily | None:
        try:
            return self._scope.services.environments.shell_family(environment_id)
        except StudioError:
            return None

    def _default_cwd(self, environment: Environment | None) -> str | None:
        """로컬·WSL은 Workspace 경로에서 시작한다. 원격에서는 로컬 경로가 의미가 없다."""
        if environment is None or environment.kind == "ssh":
            return None
        return self._scope.workspace_path

    def _test_devices(self, terminal: Terminal | None, line: TerminalLine) -> AllowedDevices | None:
        """공유 터미널의 허용 디스크 상태.

        지정은 사용자가 마지막으로 조작하지 않았고(`controller != "user"`), 셸 프롬프트로
        돌아왔다고 서비스가 확인했고(`AgentState.prompt_unknown`이 거짓), 에이전트가 보낸 글이
        남지 않은 깨끗한 줄일 때만 적용한다. 사용자가 손댄 셸이나 시한을 넘겨 아직 도는 프로그램
        (그 안의 다른 호스트·컨테이너일 수 있음)에서는 장치 이름이 이 기계의 것이라고 볼 수 없다.
        """
        if self._scope.dev or terminal is None or terminal.artifact_id is not None:
            return None
        try:
            state = self._scope.services.terminals.agent_state(terminal.id)
        except StudioError:
            return None
        if not state.disk_allowlist_enabled:
            return None
        blocked: str | None = None
        if terminal.status != "running":
            blocked = "터미널이 끝났음"
        elif terminal.host_changed:
            blocked = "터미널을 연 뒤 SSH 접속 설정이 바뀌어 실행 환경을 확인할 수 없음"
        elif terminal.controller == "user":
            blocked = "사용자가 마지막으로 이 터미널을 조작했음(다른 호스트·컨테이너 안일 수 있음)"
        elif state.prompt_unknown:
            blocked = "셸 프롬프트로 돌아왔는지 확인되지 않음(시한을 넘긴 명령이나 입력 뒤)"
        elif state.environment_unknown:
            blocked = "터미널을 연 실행 환경으로 돌아왔는지 확인되지 않음"
        elif not line.clean:
            blocked = "터미널 줄이 깨끗한 프롬프트라고 확인되지 않음"
        devices = state.devices
        if state.require_disk_inventory and devices and blocked is None:
            confirmed = self._scope.services.disks.confirmed_devices(terminal.id, state.version)
            devices = tuple(device for device in devices if device in confirmed)
            if not devices:
                blocked = "목록에서 식별 확인한 허용 디스크가 없음"
        return AllowedDevices(
            terminal.id,
            terminal.environment.id,
            devices,
            state.version,
            state.user_activity,
            state.input_version,
            blocked,
            state.require_disk_inventory,
        )

    def _disks(self, environment_id: str | None) -> DiskIndex | None:
        """그 실행 환경 machine의 캐시된 디스크 목록 색인. 조회하지 않는다."""
        if environment_id is None:
            return None
        return self._scope.services.disks.index_for(environment_id)

    def _aliases(self, devices: AllowedDevices | None) -> int | None:
        """지정에 별칭 대응을 쓸 수 있는가(지정할 때나 그 뒤의 목록이 캐시에 있다)."""
        if devices is None or devices.blocked is not None:
            return None
        return self._scope.services.disks.aliases_allowed(
            devices.terminal_id, devices.version, require_inventory=devices.require_inventory
        )

    def _terminal_line(self, terminal: Terminal | None) -> TerminalLine:
        """그 터미널이 마지막으로 깨끗한 프롬프트였다고 아는 때 뒤로 에이전트가 보낸 글."""
        if terminal is None:
            return CLEAN_LINE
        return self._scope.terminal_inputs.line(terminal.id)


@dataclass(frozen=True)
class _DiskApproval:
    user_activity: int
    input_version: int
    inventory_version: int | None


@dataclass(frozen=True)
class _Approved:
    """승인한 호출의 판정. 실행을 시작할 때 다시 판정한 결과와 비교한다.

    명령 줄, 실행 대상, op만 비교한다(`force`는 op에서 정해진다). 승인 카드 내용 전체
    (`details`)는 비교하지 않는다. 터미널 제목처럼 실행과 무관한 표시만 바뀔 수 있다.
    """

    text: str
    ops: frozenset[DeviceOp]
    where: tuple[object, ...]
    force: bool = False
    """승인 때 "모두 허용" 모드에서도 묻는 판정이었는가."""
    guard: tuple[object, ...] | None = None
    """파괴적 판정이 기댄 허용 디스크 설정 버전(`CommandCall.guard`)."""
    disk_check: _DiskApproval | None = None


_REMOTE_HOP_BLOCKED = "다른 호스트로 접속하는 명령이라 장치 이름이 이 기계의 것이라고 볼 수 없음"

# 승인한 뒤 아직 실행하지 않은 호출을 이만큼 기억한다. 밀려난 호출은 묻지 않고 실행할 수 있는
# 판정(normal)일 때만 실행한다.
_MAX_APPROVED = 256
_STALE_APPROVAL = (
    "Nothing was run: the command line or where it runs (environment, directory, terminal or the "
    "input already typed into that terminal) changed after this call was approved, or the call "
    "now needs a confirmation or warning it was not approved with (for example the user or "
    "another call typed into the terminal, or the terminal settings changed). "
    "Call the tool again to get a fresh approval."
)
_STALE_DISK_CHECK = (
    "Nothing was run: the command, terminal or its allowed disk settings changed while "
    "the disk inventory was being checked. Call the tool again to get a fresh approval."
)


class CommandTool[InputT: BaseModel](StudioTool[InputT]):
    """명령을 실행하거나 터미널에 입력하는 Tool. 승인은 분류기의 판정을 따른다."""

    def __init__(self, scope: WorkspaceScope) -> None:
        super().__init__(scope)
        self._approved: OrderedDict[tuple[str, str], _Approved] = OrderedDict()

    @abstractmethod
    def _command_call(self, args: InputT) -> CommandCall:
        """승인 카드 내용, 분류할 문자열, 셸 종류, 실행 대상(호출할 때의 상태로 다시 만든다)."""

    def _scoped_call(self, args: InputT, ctx: ToolContext) -> CommandCall:
        try:
            group = selected_group(self._scope, ctx.run_client_context)
            if group is None:
                return self._command_call(args)
            call = self._group_call(args, group)
            return replace(call, details={"환경 그룹": group.name, **call.details})
        except (ToolError, StudioError) as exc:
            return CommandCall({}, "", None, refusal=str(exc))

    @abstractmethod
    def _group_call(self, args: InputT, group: TargetGroup) -> CommandCall:
        """그룹에서 실행할 수 있는 대상인지 승인 전과 실행 전에 확인한다."""

    def _evaluate(self, call: CommandCall) -> CommandRisk:
        """판정한다. 닫히거나 끝난 터미널에 보낸 입력의 기억도 여기서 지운다."""
        inputs = self._scope.terminal_inputs
        if inputs.has_lines:
            running = self._scope.services.terminals.list()
            inputs.retain(t.id for t in running if t.vm_id is None and t.status == "running")
        risk = classify(call.text, call.family)
        if call.unknown_line is not None:
            risk = _with_unknown(risk, call.unknown_line)
        return risk

    allows_remote_hops: ClassVar[bool] = False
    """다른 호스트로 넘어가는 명령(remote hop)을 거부하지 않는다. 위험 판정은 그대로 한다."""

    def _judge(self, call: CommandCall) -> tuple[CommandCall, CommandRisk, CommandDecision]:
        """분류하고 판정한다. 돌려주는 호출은 카드·실행에 쓸 것이다(지정 적용 여부가 바뀔 수 있다).

        `allows_remote_hops`면 remote hop을 거부하지 않는다. 대신 그 명령의 장치 이름은 다른
        호스트의 것일 수 있으므로 허용 디스크 지정을 적용하지 않는다(파괴적이면 묻는다).
        """
        risk = self._evaluate(call)
        if self._scope.dev:
            risk, decision = judge_dev(risk, call.disks)
            return call, risk, decision
        remote = any(hop.kind == "remote" for hop in risk.hops)
        devices = call.test_devices
        if remote and self.allows_remote_hops and devices is not None and not devices.blocked:
            blocked = replace(devices, blocked=_REMOTE_HOP_BLOCKED)
            call = replace(call, test_devices=blocked)
        elif (
            devices is not None
            and devices.devices
            and devices.require_inventory
            and call.aliases is None
        ):
            blocked = replace(
                devices, blocked=devices.blocked or "현재 디스크 목록을 확인할 수 없음"
            )
            call = replace(call, test_devices=blocked)
        aliases = call.aliases is not None
        decision = decide(
            risk,
            call.designated,
            call.disks,
            aliases=aliases,
            require_inventory=devices.require_inventory if devices else False,
        )
        if remote and self.allows_remote_hops:
            # 공유 터미널에서는 원격 셸이 남을 수 있다(대화형 접속, 시한 초과). 그 뒤 원격에서 끝난
            # 명령이 프롬프트 확인을 풀어도 이 기계의 지정이 원격 장치에 쓰이지 않게, 대화형
            # 컨테이너 진입처럼 입력하기 전에 그 터미널의 지정을 지운다.
            decision = replace(
                decision, refuse=(), clear_designation=True, clear_reason="remote_hop"
            )
        if call.console:
            decision = replace(decision, force=True)
        return call, risk, decision

    def approval(self, args: InputT, ctx: ToolContext) -> ToolApprovalRequest | None:
        """다른 호스트로 넘어가는 명령과 셸이 아닌 산출물 터미널에 보내는 명령은 묻지 않는다(None).
        `run()`이 실행하지 않고 안내한다."""
        call = self._scoped_call(args, ctx)
        if call.refusal is not None:
            return None
        return self._record_approval(ctx, *self._judge(call))

    async def approval_async(
        self, args: InputT, ctx: ToolContext, *, bypass: bool
    ) -> ToolApprovalRequest | None:
        call = self._scoped_call(args, ctx)
        if call.refusal is not None:
            return None
        call, risk, decision = self._judge(call)
        devices = call.test_devices
        if (
            devices is None
            or not devices.require_inventory
            or not decision.designation_used
            or decision.force
            or decision.refuse
        ):
            return self._record_approval(ctx, call, risk, decision)
        if not bypass:
            request = self._record_approval(ctx, call, risk, decision)
            assert request is not None
            return request.model_copy(update={"bypass_pending": False})

        check = await self._scope.services.disks.recheck_designation(
            devices.environment_id, devices.terminal_id, devices.version, risk.targets
        )
        current = self._scoped_call(args, ctx)
        updated = current.test_devices
        if (
            current.refusal is not None
            or current.text != call.text
            or current.where != call.where
            or updated is None
            or updated.environment_id != devices.environment_id
            or updated.version != devices.version + int(check.cleared)
            or updated.user_activity != devices.user_activity
            or updated.input_version != devices.input_version
            or not updated.require_inventory
        ):
            raise ToolError(_STALE_DISK_CHECK)

        reason = check.reason
        if reason is None and (
            check.inventory_version is None or current.aliases != check.inventory_version
        ):
            reason = "판정에 필요한 디스크 목록을 확인할 수 없음"
        if reason is not None:
            current = replace(current, test_devices=replace(updated, blocked=reason))
        current, current_risk, current_decision = self._judge(current)
        if current_risk != risk:
            raise ToolError(_STALE_DISK_CHECK)
        disk_check = _DiskApproval(
            updated.user_activity,
            updated.input_version,
            check.inventory_version if reason is None else None,
        )
        return self._record_approval(ctx, current, current_risk, current_decision, disk_check)

    def _record_approval(
        self,
        ctx: ToolContext,
        call: CommandCall,
        risk: CommandRisk,
        decision: CommandDecision,
        disk_check: _DiskApproval | None = None,
    ) -> ToolApprovalRequest | None:
        approved = self._approved
        approved[(ctx.run_id, ctx.call_id)] = _Approved(
            call.text, frozenset(risk.ops), call.where, decision.force, call.guard(risk), disk_check
        )
        approved.move_to_end((ctx.run_id, ctx.call_id))
        while len(approved) > _MAX_APPROVED:
            approved.popitem(last=False)
        if decision.refuse:
            return None
        return _request(call, risk, decision)

    def _leave_designation(self, call: CommandCall, decision: CommandDecision) -> None:
        """대화형 컨테이너·VM 셸로 들어가는 명령과 원격 접속하는 산출물: 입력하기 전에 그 터미널의
        지정을 지운다.

        안쪽 셸(다른 호스트 포함)에서는 장치 이름이 바깥 기계의 것이 아니다. 명령이 끝나지 않고
        셸에 머무는 동안 다른 호출이 지정을 쓰지 못하게 실행보다 먼저 지운다.
        """
        if decision.clear_designation and call.terminal_id is not None:
            self._scope.services.terminals.clear_test_devices(
                call.terminal_id, decision.clear_reason
            )

    def _write_guard(self, call: CommandCall, decision: CommandDecision) -> WriteGuard | None:
        """지정 덕에 묻지 않은 파괴적 호출: 입력 직전(서비스의 쓰기 락 안)에 확인할 조건.

        판정과 입력 사이에는 대기가 있다(사용자 입력이 멎기를 기다림, Ctrl-C 뒤 정리, 쓰기 락).
        그사이 지정이 바뀌었거나, 사용자가 조작했거나, 프롬프트로 돌아왔는지 모르게 됐으면
        입력하지 않는다(`approval_stale`). 같은 호출이 지정을 지웠으면(대화형 컨테이너 진입)
        버전이 달라 역시 입력하지 않는다. 별칭 대응을 썼으면 그사이 디스크 목록이 바뀌어도(다시
        조회) 입력하지 않는다.
        """
        devices = call.test_devices
        if devices is None or not (decision.designation_used or call.check_input):
            return None
        version, activity, listed = devices.version, devices.user_activity, call.aliases
        disks = self._scope.services.disks

        def guard(state: AgentState) -> bool:
            return (
                state.version == version
                and state.user_activity == activity
                and (not call.check_input or state.input_version == devices.input_version)
                and not state.prompt_unknown
                and not state.environment_unknown
                and (
                    listed is None
                    or disks.aliases_allowed(
                        devices.terminal_id, version, require_inventory=devices.require_inventory
                    )
                    == listed
                )
            )

        return guard

    def _before_run(self, args: InputT, ctx: ToolContext) -> tuple[CommandCall, CommandDecision]:
        """실행을 시작할 때(터미널 제어를 얻거나 프로세스를 띄우기 전) 판정을 다시 한다.

        승인 카드가 떠 있는 동안 사용자나 다른 호출이 터미널에 입력했거나 산출물이 바뀌었을 수
        있다. 다시 만든 명령 줄이나 실행 대상(`where`)이 승인한 것과 다르거나 승인 때 없던 op가
        생겼으면 실행하지 않는다. 승인 기록이 없으면(밀려남, 직접 호출) 묻지 않고 실행할 수 있는
        판정(normal)일 때만 실행한다.
        """
        call = self._scoped_call(args, ctx)
        approved = self._approved.pop((ctx.run_id, ctx.call_id), None)
        if call.refusal is not None:
            raise ToolError(call.refusal)
        call, risk, decision = self._judge(call)
        if decision.refuse:
            raise ToolError(remote_hop_message(decision.refuse))
        if approved is None:
            if call.requires_approval_record:
                raise ToolError(_STALE_APPROVAL)
            approved = _Approved(call.text, frozenset(), call.where, guard=call.guard(risk))
        if (
            call.text != approved.text
            or call.where != approved.where
            or not approved.ops.issuperset(risk.ops)
            or (decision.force and not approved.force)
            or call.guard(risk) != approved.guard
        ):
            logger.info(
                "승인 뒤 명령·실행 대상·판정이 바뀌어 실행하지 않았다"
                "(tool=%s, run_id=%s, call_id=%s, 승인한 op %d개 → 지금 op %d개)",
                self.name,
                ctx.run_id,
                ctx.call_id,
                len(approved.ops),
                len(risk.ops),
            )
            raise ToolError(_STALE_APPROVAL)
        if (checked := approved.disk_check) is not None:
            devices = call.test_devices
            if (
                devices is None
                or devices.user_activity != checked.user_activity
                or devices.input_version != checked.input_version
                or (
                    checked.inventory_version is not None
                    and call.aliases != checked.inventory_version
                )
            ):
                raise ToolError(_STALE_APPROVAL)
            call = replace(call, check_input=True, aliases=checked.inventory_version)
            if approved.force:
                decision = replace(decision, designation_used=False)
        return call, decision
