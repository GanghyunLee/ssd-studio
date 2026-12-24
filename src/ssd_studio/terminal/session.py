"""터미널 세션 하나: 출력 수집, 구독자 배포, 입력 중재, 공유 명령 실행.

PTY 읽기는 전용 reader에서, 쓰기는 작업 스레드에서 실행한다. 루프는 쓰기 순서와 명령 추적을
관리한다. 쓰기 스레드는 `_state_lock`으로 제어권과 쓰기 조건을 검사하고 입력 조각을 보낸다.

입력 중재(docs/architecture.md 5.1)에서 정한 값과 규칙:

- `controller`는 마지막으로 터미널을 조작한 쪽이다. 에이전트 명령/입력 중에는 `agent`,
  끝나면 `none`, 사용자가 입력하거나 제어권을 가져오면 `user`.
- 사용자가 줄을 치는 중(마지막 입력이 Enter/Ctrl-C/Ctrl-U로 끝나지 않았고 `USER_TYPING_WINDOW`
  이내)이면 에이전트는 최대 `AGENT_WAIT_FOR_USER` 기다린 뒤 `user_typing`으로 실패한다.
- 치다 만 줄이 그보다 오래됐으면 에이전트 명령 앞에 줄 지우기 키를 보낸다. 그러지 않으면
  사용자가 남긴 글자 뒤에 명령이 이어 붙는다.
- 에이전트 작업은 세션당 하나다. 겹치면 대기시키지 않고 `terminal_busy`로 거부한다.
- 사용자가 제어권을 가져간 뒤에는 그 전에 시작한 에이전트 작업이 아무것도 입력하지 않는다.
  에이전트 작업은 사용자 입력 대기, Ctrl-C 뒤의 대기, 쓰기 락에서 기다릴 수 있으므로, 제어권을
  얻을 때의 회수 횟수(`_takeovers`)를 쓰기 직전(락 안)에 다시 확인한다.
- 시한을 넘긴 명령은 죽이지 않고 제어권만 놓는다. END 표식이 나오거나 사용자가 입력하거나
  Ctrl-C가 보내질 때까지 "아직 실행 중"으로 기억해 다음 `run_command`를 `terminal_busy`로 막는다
  (실행 중인 프로그램의 입력으로 명령이 들어가는 것을 막기 위함).
"""

from __future__ import annotations

import asyncio
import codecs
import logging
import re
import threading
from collections import deque
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

from ssd_studio.errors import ConflictError, InvalidRequestError
from ssd_studio.models import (
    ArtifactDeployment,
    ArtifactRun,
    CommandResult,
    Controller,
    Environment,
    ShellCommand,
    ShellFamily,
    Terminal,
)
from ssd_studio.terminal.integration import parse_marker
from ssd_studio.terminal.pty import PtyProcess
from ssd_studio.terminal.pty_ssh import SshPtyProcess
from ssd_studio.terminal.screen import ScreenText
from ssd_studio.terminal.sentinel import END_ABRUPT, CommandScript, build_script, new_nonce

logger = logging.getLogger(__name__)

SCROLLBACK_CHARS = 1_500_000  # 재접속 시 재생할 원본 출력 한도
USER_TYPING_WINDOW = 3.0  # 초. 이 시간 안의 미완성 입력은 "입력 중"으로 본다
AGENT_WAIT_FOR_USER = 5.0  # 초. 에이전트가 사용자 입력이 끝나기를 기다리는 한도
MAX_OUTPUT_CHARS = 60_000  # run_command 결과 한도. 넘으면 앞 1/4과 뒤 3/4만 남긴다
MAX_AGENT_INPUT_CHARS = 65_536
# Ctrl-C 직후에 입력한 글자는 버려진다(콘솔과 tty가 인터럽트 때 입력 버퍼를 비운다). 그래서 에이전트
# 명령은 Ctrl-C 뒤에 셸의 반응(^C, 새 프롬프트)이 나오고 출력이 이만큼 잠잠해질 때까지 기다렸다가
# 입력한다. 반응이 전혀 없어도 INTERRUPT_SETTLE_MAX 뒤에는 진행한다.
INTERRUPT_SETTLE_QUIET = 0.3
INTERRUPT_SETTLE_MAX = 3.0
# 명령이 exit code 없이 끝났을 때(sentinel.END_ABRUPT) 셸이 종료하는지 지켜보는 시간.
# PowerShell의 `exit`는 END 표식을 찍고 나서 셸을 끝낸다.
EXIT_AFTER_END_WAIT = 2.0
# 커서 위치 조회(DSR 6)에 대한 터미널의 응답을 기다리는 시간
CURSOR_REPORT_WINDOW = 2.0
SUBSCRIBER_MAX_PENDING_CHARS = 4_000_000  # 구독자가 이만큼 밀리면 끊는다
AGENT_COMMAND_LABEL_CHARS = 200
INTEGRATION_WAIT = 12.0
PROMPT_RETURN_WAIT = 2.0
ARTIFACT_TIMEOUT = 300.0

# Only a hint for input arbitration. Screen text cannot authenticate a program.
_SUDO_COMMAND = re.compile(r"(?:^|[\s;|&(/])sudo(?=$|[\s;|&)])")
_SUDO_PROMPT = re.compile(
    r"(?:\[sudo\]\s*[^\r\n]{1,256}|password(?: for [^:]{1,128})?|암호|비밀번호)\s*[:\uff1a]",
    re.IGNORECASE,
)
_SUDO_QUIET = 0.15  # Wait for a split newline / END before treating output as a prompt.

_OUTPUT_MERGE_CHARS = 65_536
_PUMP_HIGH_WATER = 1 << 20  # 루프가 처리하지 못한 출력이 이만큼 쌓이면 reader를 멈춘다
_PUMP_SLICE = 16 * 1024  # 짧은 줄이 쏟아질 때도 입력과 WebSocket 처리가 끼어들 수 있게 한다.
_HEAD_CAPTURE_LINES = 400
_SCAN_PIECE_CHARS = 4096  # 한 조각의 줄 수가 화면 히스토리 한도보다 훨씬 작아야 한다
_OMITTED = "\n… [출력 {count}자 생략] …\n"

# 사용자가 줄을 끝냈다고 볼 입력의 끝: Enter, Ctrl-C, Ctrl-U
_LINE_END = ("\r", "\n", "\x03", "\x15")
# 입력 줄 전체를 지우는 키. 프롬프트가 비어 있으면 아무 일도 하지 않는다.
# posix: Ctrl-E, Ctrl-U (readline과 tty 정규 모드 모두). powershell/cmd: Ctrl+End, Ctrl+Home
# (PSReadLine과 콘솔 줄 편집기 모두. ESC는 ConPTY가 뒤 글자와 묶어 Alt 조합으로 읽을 수 있다).
_LINE_CLEAR: dict[ShellFamily, str] = {
    "posix": "\x05\x15",
    "powershell": "\x1b[1;5F\x1b[1;5H",
    "cmd": "\x1b[1;5F\x1b[1;5H",
}
# xterm.js가 스스로 보내는 응답(포커스, 장치 속성, 커서 위치, 색 조회 응답 등). 사용자의 타이핑이
# 아니므로 중재하지 않고 그대로 전달한다. ConPTY는 시작할 때 이런 응답을 요청한다.
_TERMINAL_REPLY = re.compile(
    r"(?:\x1b\[[IO]|\x1b\[[?>=]?[\d;]*c|\x1b\[\??\d+(?:;\d+)*[Rn]|\x1b\[\?[\d;]*\$y"
    r"|\x1b\[\d+(?:;\d+)*t|\x1b\]\d+;[^\x07\x1b]*(?:\x07|\x1b\\))+"
)
_CURSOR_QUERY = "\x1b[6n"
_CURSOR_REPORT = re.compile(r"\x1b\[(\d{1,4});(\d{1,4})R")
# 터미널에 응답을 요구하는 시퀀스. 재생할 때 다시 보내면 xterm.js가 또 응답해 셸 입력에 섞인다.
_TERMINAL_QUERY = re.compile(r"\x1b\[[?>=]?[\d;]*c|\x1b\[\??[56]n|\x1b\]1[0-2];\?(?:\x07|\x1b\\)")


@dataclass(frozen=True)
class AgentState:
    """에이전트 Tool이 보는 세션 상태(`TerminalSession.agent_state`)."""

    devices: tuple[str, ...]
    """사용자가 지정한 허용 디스크."""
    version: int
    """허용 목록과 목록 확인 설정의 버전. 종료 때도 오른다."""
    prompt_unknown: bool
    """셸이 프롬프트로 돌아왔는지 확인되지 않음(시한 초과·중단·에이전트 입력·사용자 입력 뒤)."""
    user_activity: int
    """사용자 입력·제어권 회수 횟수. 승인 뒤 바뀌었는지 비교한다."""
    require_disk_inventory: bool = False
    environment_unknown: bool = False
    disk_allowlist_enabled: bool = False
    input_version: int = 0
    """PTY 쓰기 시도 버전. 에이전트 입력 뒤 같은 프롬프트로 돌아와도 바뀐다."""


WriteGuard = Callable[[AgentState], bool]


@dataclass(frozen=True)
class OutputEvent:
    data: str


@dataclass(frozen=True)
class StateEvent:
    terminal: Terminal


TerminalEvent = OutputEvent | StateEvent


class Subscription:
    """세션 출력과 상태 변화의 구독. `async for` 또는 `get()`으로 읽고 `close()`로 끝낸다.

    읽는 쪽이 느려 대기 중인 출력이 한도를 넘으면 구독을 끊는다(`overflowed`). 다시 구독하면
    스크롤백부터 재생되므로 잃는 것은 없다.
    """

    def __init__(self, session: TerminalSession, max_pending_chars: int) -> None:
        self._session = session
        self._max_pending = max_pending_chars
        self._queue: deque[TerminalEvent] = deque()
        self._pending_chars = 0
        self._wakeup = asyncio.Event()
        self._closed = False
        self.overflowed = False

    @property
    def closed(self) -> bool:
        return self._closed

    def push(self, event: TerminalEvent) -> None:
        if self._closed:
            return
        if isinstance(event, OutputEvent):
            self._pending_chars += len(event.data)
            if self._pending_chars > self._max_pending:
                self.overflowed = True
                self._queue.clear()
                self.close()
                return
            last = self._queue[-1] if self._queue else None
            if (
                isinstance(last, OutputEvent)
                and len(last.data) + len(event.data) <= _OUTPUT_MERGE_CHARS
            ):
                self._queue[-1] = OutputEvent(last.data + event.data)
                return
        self._queue.append(event)
        self._wakeup.set()

    async def get(self) -> TerminalEvent | None:
        """다음 이벤트. 구독이 끝났으면(터미널 닫힘, 과부하, `close`) None."""
        while True:
            if self._queue:
                event = self._queue.popleft()
                if isinstance(event, OutputEvent):
                    self._pending_chars -= len(event.data)
                return event
            if self._closed:
                return None
            self._wakeup.clear()
            await self._wakeup.wait()

    def close(self) -> None:
        """구독을 끝낸다. 이미 받은 이벤트는 `get()`으로 마저 읽을 수 있다."""
        self._closed = True
        self._session.unsubscribe(self)
        self._wakeup.set()

    def __aiter__(self) -> Subscription:
        return self

    async def __anext__(self) -> TerminalEvent:
        event = await self.get()
        if event is None:
            raise StopAsyncIteration
        return event


class _OutputPump:
    """PTY의 블로킹 read를 전용 스레드에서 돌려 루프로 넘긴다.

    읽은 조각은 모아 두고 루프 콜백 하나로 처리한다(출력이 많아도 콜백이 쌓이지 않는다).
    루프가 따라오지 못하면 reader가 멈춰 자식 프로세스에 역압이 걸린다.
    """

    def __init__(
        self,
        proc: PtyProcess,
        loop: asyncio.AbstractEventLoop,
        on_data: Callable[[bytes], None],
        on_exit: Callable[[int | None], None],
        name: str,
    ) -> None:
        self._proc = proc
        self._loop = loop
        self._on_data = on_data
        self._on_exit = on_exit
        self._cond = threading.Condition()
        self._chunks: deque[bytes] = deque()
        self._pending = 0
        self._scheduled = False
        self._stopped = False
        self._exit: tuple[int | None] | None = None
        self._thread = threading.Thread(target=self._run, name=name, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        """역압으로 멈춰 있는 reader를 풀어 준다. 이후의 출력은 버린다."""
        with self._cond:
            self._stopped = True
            self._cond.notify_all()

    # ---- reader 스레드 ----

    def _run(self) -> None:
        code: int | None = None
        try:
            while True:
                data = self._proc.read()
                if not data or not self._push(data):
                    break
            code = self._proc.wait(5.0)
        except Exception:
            logger.exception("터미널 reader 스레드 오류")
        finally:
            # 셸이 끝난 뒤 콘솔에 남은 프로세스를 정리하고 핸들을 푼다.
            self._proc.close()
        with self._cond:
            self._exit = (code,)
            if self._scheduled:
                return  # 마지막 출력 뒤에 같은 drain이 종료를 알린다.
        self._schedule()

    def _push(self, data: bytes) -> bool:
        with self._cond:
            while self._pending > _PUMP_HIGH_WATER and not self._stopped:
                self._cond.wait()
            if self._stopped:
                return False
            for start in range(0, len(data), _PUMP_SLICE):
                self._chunks.append(data[start : start + _PUMP_SLICE])
            self._pending += len(data)
            if self._scheduled:
                return True
            self._scheduled = True
        return self._schedule()

    def _schedule(self) -> bool:
        try:
            self._loop.call_soon_threadsafe(self._drain)
        except RuntimeError:
            # 루프가 이미 닫혔다(서비스를 닫지 않고 끝난 경우). reader를 끝낸다.
            self._stopped = True
            return False
        return True

    # ---- 루프 스레드 ----

    def _drain(self) -> None:
        with self._cond:
            taken: list[bytes] = []
            size = 0
            while self._chunks and size + len(self._chunks[0]) <= _PUMP_SLICE:
                chunk = self._chunks.popleft()
                taken.append(chunk)
                size += len(chunk)
            self._pending -= size
            more = bool(self._chunks)
            self._scheduled = more
            exit_info = None if more else self._exit
            if exit_info is not None:
                self._exit = None
            self._cond.notify_all()
        if taken:
            self._on_data(b"".join(taken))
        if more:
            # 다른 콜백(웹소켓 송신 등)이 사이에 돌 수 있게 나눠 처리한다.
            self._loop.call_soon(self._drain)
        elif exit_info is not None:
            self._on_exit(exit_info[0])


class _AgentCommand:
    """터미널에 전송한 Studio 명령 하나의 추적 상태."""

    def __init__(
        self,
        script: CommandScript,
        mark: int,
        done: asyncio.Future[None],
        *,
        nonce: str,
        prompt_id: int | None,
        artifact: bool = False,
    ) -> None:
        self.script = script
        self.mark = mark  # 명령을 입력한 시점의 커서 줄
        self.scan_from = mark
        self.out_start: int | None = None  # START 표식 다음 줄
        self.end: tuple[int, int] | None = None  # END 표식의 (줄, 열)
        self.exit_code: int | None = None
        self.abrupt = False  # END는 나왔지만 exit code가 없다
        self.typed = False  # 명령을 터미널에 쓰기 시작했다(`_write`가 쓰기 직전에 켠다)
        self.interrupted = False
        self.head: str | None = None  # 출력이 히스토리 한도를 넘을 때를 대비한 앞부분
        self.done = done
        self.handoff: asyncio.Future[None] | None = None
        self.sudo_prompt = False
        self.prompt_timer: asyncio.TimerHandle | None = None
        self.prompt_seen = asyncio.Event()
        self.nonce = nonce
        self.prompt_id = prompt_id
        self.artifact = artifact
        self.cancel_requested = False
        self.osc_started = False
        self.osc_code: int | None = None
        self.osc_end: tuple[int, int] | None = None
        self.returned = False
        self.sentinel_completed = False

    @property
    def handed_off(self) -> bool:
        return self.handoff is not None and self.handoff.done()

    def finish(self) -> None:
        if self.prompt_timer is not None:
            self.prompt_timer.cancel()
            self.prompt_timer = None
        self.sudo_prompt = False
        if not self.done.done():
            self.done.set_result(None)

    def rebase(self, screen_top: int) -> None:
        """화면의 줄이 다시 나뉘었다(reflow). 화면에 있던 줄 번호는 버리고 다시 찾게 한다."""
        self.mark = min(self.mark, screen_top)
        self.scan_from = min(self.scan_from, screen_top)
        if self.out_start is not None and self.out_start > screen_top:
            self.out_start = None


class TerminalSession:
    def __init__(
        self,
        *,
        terminal_id: str,
        title: str,
        environment: Environment,
        shell_family: ShellFamily,
        proc: PtyProcess,
        cols: int,
        rows: int,
        workspace_id: str | None,
        cwd: str | None,
        on_change: Callable[[], None],
        on_test_devices_cleared: Callable[[str], None] | None = None,
        artifact_id: str | None = None,
        command: str | None = None,
        deployment: tuple[ArtifactDeployment, str] | None = None,
        integration_scope: str | None = None,
        vm_id: str | None = None,
    ) -> None:
        """`on_test_devices_cleared(reason)`: 셸이 끝나 허용 디스크 지정을 지웠을 때(`exited`).

        `artifact_id`가 있는 터미널은 `command` 실행 전용이다(docs 9.3).
        """
        self.id = terminal_id
        self.artifact_id = artifact_id
        self.vm_id = vm_id
        self._command_line = command
        self.shell_family: ShellFamily = shell_family
        self.workspace_id = workspace_id
        self._title = title
        self._environment = environment
        self._cwd = cwd
        self._created_at = datetime.now(UTC)
        self._proc = proc
        self._on_change = on_change
        self._on_test_devices_cleared = on_test_devices_cleared
        self._loop = asyncio.get_running_loop()
        # 사용자가 지정한 허용 디스크와 그 버전(바꿀 때마다 오른다. 실행 직전 재판정이 비교한다).
        self._test_devices: tuple[str, ...] = ()
        self._test_devices_version = 0
        self._disk_allowlist_enabled = False
        self._require_disk_inventory = False
        # SSH 호스트의 접속 설정을 바꾸기 전에 연 터미널(다시 지정할 수 없다).
        self.host_changed = False

        self._status: str = "running"
        self._state_version = 0
        self._exit_code: int | None = None
        self._deployment: ArtifactDeployment | None = None
        self._deployment_pattern: re.Pattern[str] | None = None
        self._deployment_tail = ""
        if deployment is not None:
            self._deployment, marker = deployment
            self._deployment_pattern = re.compile(
                rf"^{re.escape(marker)}:(running|not_started|integrity|exit:[0-9]{{1,3}})\r?$",
                re.MULTILINE,
            )
        self._disposed = False

        self._decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        self._scrollback: deque[str] = deque()
        self._scrollback_chars = 0
        self._screen = ScreenText(cols, rows)
        self._subscribers: list[Subscription] = []

        self._controller: Controller = "user" if vm_id is not None else "none"
        self._agent_command: str | None = None
        self._agent_busy = False
        self._takeovers = 0  # 사용자가 제어권을 가져간 횟수
        self._command: _AgentCommand | None = None
        self._lingering: _AgentCommand | None = None  # 시한을 넘겨 제어권만 놓은 명령
        # 셸이 프롬프트로 돌아왔는지 확인되지 않음. 에이전트 명령이 끝 표식과 함께 정상 종료해야
        # 풀린다. 시한 초과·중단·에이전트 입력·사용자 입력 뒤에는 터미널이 다른 프로그램(원격 셸
        # 포함) 안에 있을 수 있다. 허용 디스크 지정은 이 값이 거짓일 때만 적용한다.
        self._prompt_unknown = artifact_id is not None
        self._user_activity_count = 0  # 사용자 입력·제어권 회수 횟수
        self._input_version = 0
        self._integration_scope = integration_scope
        self._integration_started = asyncio.Event()
        self._prompt_id: int | None = None
        self._ready = False
        self._user_command_id: int | None = None
        self._user_seen_prompt: int | None = None
        self._user_cancel_requested = False
        self._shell_command: ShellCommand | None = None
        self._artifact_run: ArtifactRun | None = None
        self._artifact_task: asyncio.Task[None] | None = None
        self._artifact_input_uncertain = False
        self._artifact_reset_pending = False
        self._nonce = int(new_nonce(), 16)
        self._environment_unknown = environment.location == "remote"
        # 지정·역할(버전)과 사용자 조작 횟수를 바꾸는 쪽(루프 스레드)과 에이전트 입력 조각을 쓰는
        # 쪽(작업 스레드)의 경계. 쓰는 쪽은 PTY가 쓰기 가능해진 뒤 이 lock 안에서 `WriteGuard`를
        # 확인하고 그 조각을 쓴다. 그래서 지정 해제는 아직 써지지 않은 조각에 반드시 적용된다.
        self._state_lock = threading.Lock()
        self._user_partial = False
        self._last_user_input = 0.0
        self._last_output = 0.0
        self._output_activity = asyncio.Event()
        self._interrupted_at: float | None = None  # 마지막으로 Ctrl-C를 보낸 시각
        self._exited = asyncio.Event()
        self._cursor_report_until = 0.0
        self._background: set[asyncio.Task[bool]] = set()
        self._user_activity = asyncio.Event()
        self._write_lock = asyncio.Lock()

        self._pump = _OutputPump(
            proc, self._loop, self._on_data, self._on_exit, name=f"terminal-{terminal_id}"
        )

    def start(self) -> None:
        if isinstance(self._proc, SshPtyProcess):
            self._proc.on_change = self._emit_state
        self._pump.start()

    # ---- 조회 ----

    def snapshot(self) -> Terminal:
        active = self._command or self._lingering
        environment = self._environment
        ssh = self._proc if isinstance(self._proc, SshPtyProcess) else None
        if ssh and ssh.destination and ssh.destination != environment.detail:
            environment = environment.model_copy(update={"detail": ssh.destination})
        return Terminal(
            id=self.id,
            title=self._title,
            environment=environment,
            workspace_id=self.workspace_id,
            cwd=self._cwd,
            status="exited" if self._status == "exited" else "running",
            exit_code=self._exit_code,
            created_at=self._created_at,
            controller=self._controller,
            agent_command=self._agent_command,
            sudo_prompt=bool(active and active.sudo_prompt and self._status == "running"),
            test_devices=list(self._test_devices),
            test_devices_version=self._test_devices_version,
            disk_allowlist_enabled=self._disk_allowlist_enabled,
            require_disk_inventory=self._require_disk_inventory,
            host_changed=self.host_changed,
            ssh_start_error=ssh.start_error if ssh else None,
            ssh_password_attempt=ssh.password_attempt if ssh else None,
            ssh_password_can_save=ssh.password_can_save if ssh else False,
            vm_id=self.vm_id,
            artifact_id=self.artifact_id,
            command=self._command_line,
            deployment=self._deployment,
            shell_command=self._shell_command,
            artifact_run=self._artifact_run,
            artifact_rerun=self._artifact_rerun(),
            artifact_ready=self._artifact_ready(),
            state_version=self._state_version,
        )

    def mark_host_changed(self) -> bool:
        with self._state_lock:
            self.host_changed = True
        cleared = self.clear_test_devices()
        if not cleared:
            self._emit_state()
        return cleared

    @property
    def test_devices(self) -> tuple[tuple[str, ...], int]:
        """(지정한 허용 디스크, 버전)."""
        return self._test_devices, self._test_devices_version

    def agent_state(self) -> AgentState:
        """에이전트 Tool이 허용 디스크 지정을 적용할지 정하고 쓰기 직전에 다시 확인하는 상태."""
        self._require_agent_access()
        return AgentState(
            devices=self._test_devices,
            version=self._test_devices_version,
            prompt_unknown=self._prompt_unknown or self._lingering is not None,
            user_activity=self._user_activity_count,
            disk_allowlist_enabled=self._disk_allowlist_enabled,
            require_disk_inventory=self._require_disk_inventory,
            environment_unknown=self._environment_unknown or self.host_changed,
            input_version=self._input_version,
        )

    def _artifact_rerun(self) -> Literal["same_tab", "new_tab"] | None:
        if self.artifact_id is None or self._deployment is not None:
            return None
        if self._integration_scope is not None and self._status == "running":
            return "same_tab"
        return "new_tab"

    def _artifact_ready(self) -> bool:
        return (
            self._artifact_rerun() == "same_tab"
            and self._ready
            and not self._artifact_input_uncertain
            and not self._agent_busy
            and self._command is None
            and self._lingering is None
        )

    def ssh_login_state(self) -> str:
        if isinstance(self._proc, SshPtyProcess):
            return self._proc.login_state()
        return "unverified"

    async def wait_for_ssh_login(self) -> str:
        if isinstance(self._proc, SshPtyProcess):
            return await self._proc.wait_for_login()
        return "unverified"

    async def wait_for_output(self, seconds: int) -> None:
        if self._status == "running":
            self._output_activity.clear()
            try:
                async with asyncio.timeout(seconds):
                    await self._output_activity.wait()
            except TimeoutError:
                pass

    async def wait_for_integration(self) -> bool:
        try:
            async with asyncio.timeout(INTEGRATION_WAIT):
                await self._integration_started.wait()
        except TimeoutError:
            self._integration_scope = None
        return self._ready and self._status == "running"

    def read_output(self, lines: int) -> str:
        return "\n".join(self._screen.tail(lines))

    def read_logical_output(self) -> str:
        return "\n".join(text for _, _, text in self._screen.logical_lines())

    def subscribe(self) -> Subscription:
        subscription = Subscription(self, SUBSCRIBER_MAX_PENDING_CHARS)
        subscription.push(StateEvent(self.snapshot()))
        if self._scrollback:
            subscription.push(OutputEvent("".join(self._scrollback)))
        if self._disposed:
            subscription.close()
        else:
            self._subscribers.append(subscription)
        return subscription

    def unsubscribe(self, subscription: Subscription) -> None:
        if subscription in self._subscribers:
            self._subscribers.remove(subscription)

    # ---- 상태 변경 ----

    def rename(self, title: str) -> None:
        title = title.strip()
        if not title:
            raise InvalidRequestError("제목이 비어 있다", code="empty_title")
        if title != self._title:
            self._title = title
            self._emit_state()

    def resize(self, cols: int, rows: int) -> None:
        if self._status == "running":
            self._proc.resize(cols, rows)
        top = self._screen.screen_line
        self._screen.resize(cols, rows)
        for tracked in (self._command, self._lingering):
            if tracked is not None:
                tracked.rebase(top)
        self._scan_commands()

    def set_test_devices(
        self,
        devices: tuple[str, ...],
        *,
        require_disk_inventory: bool | None = None,
        disk_allowlist_enabled: bool = True,
    ) -> None:
        """허용 디스크와 목록 확인 설정을 함께 바꾼다."""
        self._require_running()
        with self._state_lock:
            self._test_devices = devices
            self._disk_allowlist_enabled = disk_allowlist_enabled
            if require_disk_inventory is not None:
                self._require_disk_inventory = require_disk_inventory
            self._test_devices_version += 1
        self._emit_state()

    def clear_test_devices(self) -> bool:
        """지정을 지운다. 지운 것이 있었으면 True."""
        if not self._test_devices:
            return False
        with self._state_lock:
            self._test_devices = ()
            self._test_devices_version += 1
        self._emit_state()
        return True

    def _emit_state(self) -> None:
        self._state_version += 1
        event = StateEvent(self.snapshot())
        for subscription in list(self._subscribers):
            subscription.push(event)
        self._on_change()

    def _set_controller(self, controller: Controller, agent_command: str | None) -> None:
        if controller != self._controller or agent_command != self._agent_command:
            self._controller = controller
            self._agent_command = agent_command
            self._emit_state()

    # ---- 출력 (루프 스레드, pump가 호출) ----

    def _on_data(self, data: bytes) -> None:
        if self._disposed:
            return
        text = self._decoder.decode(data)
        if text:
            self._handle_output(text)

    def _handle_output(self, text: str) -> None:
        self._last_output = self._loop.time()
        self._output_activity.set()
        self._render(text)
        tracked = self._command or self._lingering
        if tracked is not None and tracked.handoff is not None:
            self._check_sudo_prompt(tracked)
        self._track_deployment(text)
        if _CURSOR_QUERY in text:
            self._answer_cursor_query()

    def _check_sudo_prompt(self, tracked: _AgentCommand) -> None:
        if tracked.prompt_timer is not None:
            tracked.prompt_timer.cancel()
            tracked.prompt_timer = None
        if tracked.done.done() or tracked.out_start is None:
            return
        cursor = self._screen.cursor_line
        lines = self._screen.logical_lines(cursor, limit=1)
        if (
            lines
            and lines[0][0] >= tracked.out_start
            and _SUDO_PROMPT.fullmatch(lines[0][2].strip())
        ):
            if not tracked.sudo_prompt:
                tracked.prompt_timer = self._loop.call_later(_SUDO_QUIET, self._yield_sudo, tracked)
        elif tracked.sudo_prompt:
            tracked.sudo_prompt = False
            self._emit_state()

    def _yield_sudo(self, tracked: _AgentCommand) -> None:
        tracked.prompt_timer = None
        if (
            self._status != "running"
            or tracked is not (self._command or self._lingering)
            or tracked.done.done()
            or tracked.handoff is None
        ):
            return
        tracked.sudo_prompt = True
        if not tracked.handed_off:
            tracked.handoff.set_result(None)
        # Revoke even an agent write queued after a late prompt on a timed-out command.
        with self._state_lock:
            self._takeovers += 1
            self._user_activity_count += 1
            self._prompt_unknown = self._environment_unknown = True
        self._user_activity.set()
        self._output_activity.set()
        self._controller = "user"
        self._agent_command = None
        self._emit_state()

    def _finish_lingering(self) -> None:
        tracked = self._lingering
        self._lingering = None
        if tracked is not None and tracked.handed_off:
            tracked.finish()
            if self._shell_command and self._shell_command.status == "running":
                self._shell_command = ShellCommand(
                    source="agent",
                    status="completed" if tracked.exit_code is not None else "unknown",
                    exit_code=tracked.exit_code,
                )
            self._emit_state()

    def _track_deployment(self, text: str) -> None:
        report, pattern = self._deployment, self._deployment_pattern
        if report is None or pattern is None or report.execution not in ("starting", "running"):
            return
        previous = self._deployment_tail
        combined = previous + text
        self._deployment_tail = combined[-128:]
        for match in pattern.finditer(combined):
            # Wait for the newline, including when a read ends halfway through an exit code.
            if match.end() < len(previous) or combined[match.end() : match.end() + 1] != "\n":
                continue
            value = match[1]
            if value == "running":
                report = report.model_copy(update={"execution": "running"})
            elif value.startswith("exit:") and report.execution == "running":
                report = report.model_copy(
                    update={"execution": "finished", "exit_code": int(value.removeprefix("exit:"))}
                )
                break
            elif value in ("not_started", "integrity") and report.execution == "starting":
                error = (
                    "실행 직전 체크섬이 일치하지 않습니다."
                    if value == "integrity"
                    else "대상 파일을 게시하지 못했습니다. 터미널에서 원인을 확인하세요."
                )
                report = report.model_copy(update={"execution": "not_started", "error": error})
                break
        if report is not self._deployment:
            self._deployment = report
            self._emit_state()

    def _answer_cursor_query(self) -> None:
        """커서 위치 조회에 대응한다.

        ConPTY는 크기가 바뀌면 터미널에 커서 위치를 묻고(답이 없으면 0.5초쯤 출력을 멈춘다) 그
        답을 자신의 커서 위치로 삼는다. 화면을 가진 클라이언트(xterm.js)가 붙어 있으면 그쪽이
        답하므로 그 답을 지나가는 길에 읽어 화면 모델을 맞추고, 아무도 없으면 화면 모델의
        위치로 직접 답한다. 어느 쪽이든 ConPTY와 화면 모델의 줄 번호가 다시 일치한다.
        """
        if self._subscribers:
            self._cursor_report_until = self._loop.time() + CURSOR_REPORT_WINDOW
            return
        row, col = self._screen.cursor
        task = self._loop.create_task(self._write(f"\x1b[{row + 1};{col + 1}R"))
        self._background.add(task)
        task.add_done_callback(self._background.discard)

    def _render(self, text: str) -> None:
        kept = _TERMINAL_QUERY.sub("", text)
        if kept:
            self._scrollback.append(kept)
            self._scrollback_chars += len(kept)
            while self._scrollback_chars > SCROLLBACK_CHARS and len(self._scrollback) > 1:
                self._scrollback_chars -= len(self._scrollback.popleft())
        event = OutputEvent(text)
        for subscription in list(self._subscribers):
            subscription.push(event)
        callback = self._on_osc if self._integration_scope is not None else None
        if self._command is None and self._lingering is None:
            self._screen.feed(text, callback)
            return
        # 명령을 추적하는 동안에는 조금씩 그리며 표식을 찾는다. 한 번에 그리면 줄이 많은 출력에서
        # START 줄이 확인하기도 전에 히스토리 한도 밖으로 밀려날 수 있다.
        for offset in range(0, len(text), _SCAN_PIECE_CHARS):
            self._screen.feed(text[offset : offset + _SCAN_PIECE_CHARS], callback)
            self._scan_commands()

    def _on_osc(self, text: str) -> None:
        if self._integration_scope is None:
            return
        marker = parse_marker(text, self._integration_scope)
        if marker is None:
            return
        tracked = self._command or self._lingering
        if marker.run.startswith("p"):
            prompt_id = int(marker.run[1:])
            if marker.kind == "A":
                self._on_prompt(prompt_id, tracked)
            elif prompt_id == self._prompt_id and (tracked is None or not tracked.typed):
                if marker.kind == "C" and self._user_seen_prompt != prompt_id:
                    self._ready = False
                    self._user_seen_prompt = prompt_id
                    self._user_command_id = prompt_id
                    self._user_cancel_requested = False
                    self._shell_command = ShellCommand(source="user", status="running")
                    self._emit_state()
                elif marker.kind == "D" and self._user_command_id == prompt_id:
                    self._user_command_id = None
                    self._shell_command = ShellCommand(
                        source="user",
                        status="cancelled" if self._user_cancel_requested else "completed",
                        exit_code=marker.code,
                    )
                    self._emit_state()
        elif tracked is not None and tracked.typed and marker.run == tracked.nonce:
            if marker.kind == "C" and not tracked.osc_started and not tracked.returned:
                tracked.osc_started = True
                tracked.out_start = self._screen.cursor_line
                if tracked is self._command and not tracked.artifact and not tracked.done.done():
                    self._shell_command = ShellCommand(source="agent", status="running")
                    self._emit_state()
            elif marker.kind == "D" and tracked.osc_started and tracked.osc_end is None:
                tracked.osc_end = (self._screen.cursor_line, self._screen.cursor[1])
                tracked.osc_code = marker.code
                if marker.code is not None and not tracked.done.done():
                    tracked.exit_code = marker.code
                    tracked.end = tracked.osc_end
                    tracked.finish()

    def _on_prompt(self, prompt_id: int, tracked: _AgentCommand | None) -> None:
        if self._prompt_id is None and prompt_id != 1:
            return
        if self._prompt_id is not None and prompt_id <= self._prompt_id:
            return
        self._prompt_id = prompt_id
        self._integration_started.set()
        self._ready = True
        if self._artifact_reset_pending:
            self._artifact_reset_pending = False
            self._artifact_input_uncertain = False
        if self._user_command_id is not None:
            self._user_command_id = None
            self._shell_command = ShellCommand(
                source="user", status="cancelled" if self._user_cancel_requested else "unknown"
            )
        if (
            tracked is not None
            and tracked.typed
            and tracked.prompt_id is not None
            and not tracked.returned
        ):
            # The fallback END can appear in the same PTY chunk as A. Read it before settling.
            self._scan(tracked)
            if prompt_id == tracked.prompt_id + 1 and tracked.osc_code is not None:
                if tracked.end is None:
                    tracked.end = tracked.osc_end
                tracked.exit_code = tracked.osc_code
                tracked.abrupt = False
            tracked.returned = True
            tracked.finish()
            tracked.prompt_seen.set()
            if self._lingering is tracked:
                self._finish_lingering()
        self._emit_state()

    def _scan_commands(self) -> None:
        tracked = self._command
        if (
            tracked is not None
            and tracked.typed
            and not tracked.returned
            and self._scan(tracked)
            and (tracked.prompt_id is None or tracked.sentinel_completed)
        ):
            tracked.finish()
        if (
            self._lingering is not None
            and self._lingering.prompt_id is None
            and self._scan(self._lingering)
        ):
            # 시한을 넘긴 명령이 끝 표식을 냈다. 다음 에이전트 명령을 받을 수 있다. 그동안 보낸
            # 입력이 셸에 남아(먼저 친 글) 끝 표식 뒤에 실행될 수 있으므로 프롬프트로 돌아왔다고
            # 보지는 않는다(`_prompt_unknown`은 다음 정상 종료한 명령이 푼다).
            self._finish_lingering()

    def _on_exit(self, code: int | None) -> None:
        if self._disposed:
            return
        rest = self._decoder.decode(b"", final=True)
        if rest:
            self._handle_output(rest)
        self._status = "exited"
        if self._lingering and self._lingering.handed_off:
            self._lingering.finish()
            if self._shell_command and self._shell_command.status == "running":
                self._shell_command = ShellCommand(source="agent", status="shell_exited")
        if self._user_command_id is not None:
            self._shell_command = ShellCommand(source="user", status="shell_exited")
        if self._deployment is None:
            self._exit_code = code
        else:
            if self._deployment.execution in ("starting", "running"):
                self._deployment = self._deployment.model_copy(
                    update={
                        "execution": "unknown",
                        "error": "실행 결과를 확인하지 못했습니다. 대상에서 상태를 확인하세요.",
                    }
                )
            self._exit_code = self._deployment.exit_code
        cleared = bool(self._test_devices)
        with self._state_lock:
            self._test_devices = ()
            self._test_devices_version += 1
        self._exited.set()
        self._integration_started.set()
        self._output_activity.set()
        self._lingering = None
        if self._command is not None:
            self._command.finish()
            self._command.prompt_seen.set()
        self._user_activity.set()  # 사용자 입력을 기다리던 에이전트를 깨운다
        if self._agent_busy:
            # run_command가 곧 제어권을 놓으며 상태를 알린다. 종료 사실은 지금 알린다.
            self._emit_state()
        else:
            self._controller = "none"
            self._agent_command = None
            self._emit_state()
        if cleared and self._on_test_devices_cleared is not None:
            try:
                self._on_test_devices_cleared("exited")
            except Exception:
                logger.exception("허용 디스크 지정 해제 알림 실패")

    async def dispose(self) -> None:
        """세션을 닫는다. 프로세스 트리를 종료하고 구독을 모두 끝낸다."""
        if self._disposed:
            return
        self._disposed = True
        self._status = "exited"
        with self._state_lock:
            self._test_devices = ()
            self._test_devices_version += 1
        self._exited.set()
        self._integration_started.set()
        self._output_activity.set()
        self._lingering = None
        if self._command is not None:
            self._command.finish()
            self._command.prompt_seen.set()
        self._user_activity.set()
        for subscription in list(self._subscribers):
            subscription.close()
        for task in list(self._background):
            task.cancel()
        if self._artifact_task is not None:
            self._artifact_task.cancel()
        self._pump.stop()
        # taskkill/시그널 대기가 있어 스레드에서 실행한다.
        await asyncio.to_thread(self._proc.close)

    # ---- 입력 ----

    def _require_running(self) -> None:
        if self._status != "running":
            raise ConflictError("종료된 터미널이다", code="terminal_exited")

    def _require_agent_access(self) -> None:
        if self.vm_id is not None:
            raise ConflictError(
                "가상 머신 콘솔에서는 그룹으로 승인한 명령만 실행할 수 있다",
                code="not_shell_terminal",
            )

    async def _write(
        self,
        data: str,
        *,
        agent_turn: int | None = None,
        command: _AgentCommand | None = None,
        guard: WriteGuard | None = None,
        answering: _AgentCommand | None = None,
    ) -> bool:
        """PTY에 쓴다. 썼으면 True.

        `agent_turn`은 에이전트가 제어권을 얻을 때의 `_takeovers`다. 그 뒤에 사용자가 제어권을
        가져갔으면 쓰지 않는다. 락을 기다리는 동안에도 회수될 수 있어 락 안에서 확인한다
        (확인과 쓰기 시작 사이에는 await가 없다). `command`는 쓰기를 시작할 때 `typed`로 표시한다.

        쓰기는 한 번에 하나씩, 끝까지 한다. 자식이 입력을 읽지 않아 쓰기가 막히면 뒤따르는 입력
        (제어권 회수의 Ctrl-C 포함)도 그 뒤에서 기다린다. 실제 터미널의 입력 순서와 같은 동작이다.
        ConPTY는 입력을 스스로 쌓아 두므로 막히지 않고(4MB로 확인), POSIX pty는 tty를 raw 모드로
        두고 읽지 않는 프로그램에 큰 입력을 쓸 때만 막힌다. 긴 입력을 나눠 쓰며 중간에 그만두면
        여러 줄 명령의 앞부분만 실행될 수 있어 그렇게 하지 않는다. 막힌 쓰기는 터미널을 닫으면
        풀린다.

        `guard`는 승인 판정이 기댄 상태(허용 디스크 지정 버전, 사용자 조작, 프롬프트 확인)가
        그대로인지 본다. 락 안에서 `agent_turn`과 함께 한 번 보고, 작업 스레드가 PTY가 쓰기
        가능해진 뒤 조각마다 `_state_lock` 안에서 다시 보고 그 조각을 쓴다(`WriteGate`). 지정·역할
        변경도 같은 lock 안에서 버전을 올리므로, 지정 해제는 아직 써지지 않은 조각에 반드시
        적용된다(이미 써진 명령은 멈추지 않는다). 거짓이면 남은 조각을 쓰지 않고, 일부를 썼으면
        Ctrl-C로 그 줄을 버린 뒤 `ConflictError(code="approval_stale")`를 낸다. 끝의 Enter를 쓰기
        전이라 실행되지 않는다.
        """
        payload = data.encode("utf-8", "replace")
        async with self._write_lock:
            if self._status != "running":
                return False
            if agent_turn is not None and agent_turn != self._takeovers:
                return False
            if guard is not None and not guard(self.agent_state()):
                raise ConflictError(
                    "승인 뒤 허용 디스크 지정이나 터미널 상태가 바뀌어 입력하지 않았다",
                    code="approval_stale",
                )
            if "\x03" in data:
                # 쓰기 전에 기록한다. 셸의 반응이 쓰기 완료보다 먼저 처리될 수 있다.
                self._interrupted_at = self._loop.time()
            revoked = threading.Event()

            @contextmanager
            def gate() -> Iterator[bool]:
                with self._state_lock:
                    allowed = (
                        not revoked.is_set()
                        and self._status == "running"
                        and (agent_turn is None or agent_turn == self._takeovers)
                        and (agent_turn is None or self.vm_id is None or not self.host_changed)
                        and (answering is None or not answering.done.done())
                        and (guard is None or guard(self.agent_state()))
                    )
                    if allowed and command is not None:
                        command.typed = True
                    if allowed and (agent_turn is not None or command is not None):
                        self._ready = False
                    yield allowed

            checked = any(item is not None for item in (agent_turn, command, guard, answering))
            try:
                # 자식이 입력을 읽지 않으면 블록할 수 있으므로 루프 밖에서 쓴다.
                written = await asyncio.to_thread(
                    self._proc.write, payload, gate if checked else None
                )
            except asyncio.CancelledError:
                revoked.set()
                raise
            except OSError:
                logger.debug("터미널 %s 쓰기 실패(종료 중)", self.id)
                return False
            finally:
                with self._state_lock:
                    self._input_version += 1
            if written < len(payload):  # gate가 거짓이라 멈췄다
                if self._status != "running" or (
                    agent_turn is not None and agent_turn != self._takeovers
                ):
                    return False
                if answering is not None and answering.done.done():
                    if answering.handed_off:
                        raise ConflictError(
                            "sudo 명령이 끝나 입력하지 않았습니다.", code="sudo_finished"
                        )
                    raise self._artifact_idle()
                if written > 0:
                    await self._discard_partial_line()
                raise ConflictError(
                    "입력하는 동안 허용 디스크 지정이나 터미널 상태가 바뀌어 입력을 멈췄다"
                    + (" (이미 쓴 부분은 Ctrl-C로 버렸다)" if written else ""),
                    code="approval_stale",
                )
        return True

    async def _discard_partial_line(self) -> None:
        """쓰다 멈춘 줄을 버린다. 끝의 Enter를 쓰기 전이라 셸은 아직 실행하지 않았다.

        Ctrl-C는 셋 셸 모두 이어 쓰는 줄(따옴표 안 줄바꿈)까지 통째로 버린다. 그 뒤 셸이
        프롬프트에 있는지는 확인하지 않았으므로 알 수 없는 상태로 둔다.
        """
        with self._state_lock:
            self._prompt_unknown = True
        self._interrupted_at = self._loop.time()
        try:
            await asyncio.to_thread(self._proc.write, b"\x03")
        except OSError:
            logger.debug("터미널 %s 쓰기 실패(종료 중)", self.id)

    async def _settle_after_interrupt(self, tracked: _AgentCommand) -> None:
        interrupted_at = self._interrupted_at
        if interrupted_at is None:
            return
        self._interrupted_at = None
        deadline = interrupted_at + INTERRUPT_SETTLE_MAX
        # 기다리는 동안 사용자가 제어권을 가져가거나 셸이 끝나면(`tracked`가 끝난다) 그만둔다.
        while self._status == "running" and not tracked.done.done():
            now = self._loop.time()
            if now >= deadline:
                return
            wait = deadline - now
            if self._last_output >= interrupted_at:
                quiet_at = self._last_output + INTERRUPT_SETTLE_QUIET
                if now >= quiet_at:
                    return
                wait = min(wait, quiet_at - now)
            self._output_activity.clear()
            try:
                async with asyncio.timeout(wait):
                    await self._output_activity.wait()
            except TimeoutError:
                pass

    def submit_ssh_password(self, attempt: int, data: str, remember: bool) -> None:
        self._require_running()
        if not isinstance(self._proc, SshPtyProcess):
            raise ConflictError("SSH 비밀번호 입력 요청이 없습니다.", code="ssh_password_expired")
        self._proc.submit_password(attempt, data, remember)

    async def write_user_input(self, data: str) -> None:
        if not data:
            return
        self._require_running()
        if isinstance(self._proc, SshPtyProcess) and self._proc.handle_login_input(data):
            return
        if _TERMINAL_REPLY.fullmatch(data):
            report = _CURSOR_REPORT.search(data)
            if report and self._loop.time() < self._cursor_report_until:
                # 방금 물어본 조회의 답일 때만 반영한다(같은 모양의 기능 키 입력과 구별).
                self._cursor_report_until = 0.0
                self._screen.set_cursor(int(report.group(1)) - 1, int(report.group(2)) - 1)
            await self._write(data)
            return
        if self._controller == "agent":
            raise ConflictError(
                "에이전트가 이 터미널을 사용 중이다. 제어권을 가져온 뒤 입력하라",
                code="agent_in_control",
            )
        answering = None
        if self._artifact_rerun() == "same_tab":
            run = self._command or self._lingering
            if data == "\x03" and (run is None or run.done.done()):
                self._artifact_reset_pending = True
            else:
                answering = self._artifact_input_target()
                if data != "\x03":
                    self._artifact_input_uncertain = True
        if answering is not None and "\x03" in data:
            answering.cancel_requested = True
        if self._user_command_id is not None and "\x03" in data:
            self._user_cancel_requested = True
        self._user_partial = not data.endswith(_LINE_END)
        self._last_user_input = self._loop.time()
        with self._state_lock:
            self._user_activity_count += 1
            self._prompt_unknown = True
            self._environment_unknown = True
            self._ready = False
        self._user_activity.set()
        # Keep the sudo command reserved across user keystrokes, retries and installation.
        active = self._command or self._lingering
        if active and active.handed_off:
            if active.sudo_prompt:
                answering = active
            if data.endswith(("\r", "\n")) or "\x03" in data:
                active.sudo_prompt = False
                self._emit_state()
        elif self._prompt_id is None:
            self._lingering = None
        self._set_controller("user", None)
        await self._write(data, answering=answering)
        if (
            active
            and active.handed_off
            and "\x03" in data
            and self._prompt_id is None
            and self._lingering is active
        ):
            active.finish()
            self._lingering = None
            if self._shell_command and self._shell_command.status == "running":
                self._shell_command = ShellCommand(source="agent", status="cancelled")
            self._emit_state()

    @staticmethod
    def _artifact_idle() -> ConflictError:
        return ConflictError("실행 중인 산출물에만 입력할 수 있다", code="artifact_idle")

    def _artifact_input_target(self) -> _AgentCommand | None:
        if self._artifact_rerun() != "same_tab":
            return None
        run = self._command or self._lingering
        if run is None or not run.typed or run.done.done():
            raise self._artifact_idle()
        return run

    def _user_typing_until(self) -> float | None:
        """사용자가 입력 중이면 그 상태가 저절로 끝나는 시각, 아니면 None."""
        if not self._user_partial:
            return None
        until = self._last_user_input + USER_TYPING_WINDOW
        return until if self._loop.time() < until else None

    async def _acquire_agent(self, label: str | None, *, new_command: bool) -> int:
        """에이전트가 제어권을 얻는다. `_write(agent_turn=...)`에 넘길 값을 돌려준다."""
        if self.ssh_login_state() == "pending":
            raise ConflictError("사용자가 SSH 로그인 중입니다.", code="ssh_login_pending")
        if self._agent_busy:
            raise ConflictError(
                "이 터미널에서 다른 에이전트 작업이 진행 중이다", code="terminal_busy"
            )
        if self._lingering is not None and (
            self._lingering.handed_off or self._lingering.prompt_timer is not None
        ):
            raise ConflictError(
                "사용자에게 넘긴 sudo 명령이 진행 중입니다.", code="sudo_user_control"
            )
        if new_command and self._lingering is not None:
            raise ConflictError(
                "시한을 넘긴 이전 명령이 아직 실행 중이다. 출력을 읽어 끝났는지 확인하거나 "
                "Ctrl-C(\\x03)를 입력으로 보내 중단하라",
                code="terminal_busy",
            )
        self._agent_busy = True
        turn = self._takeovers
        try:
            deadline = self._loop.time() + AGENT_WAIT_FOR_USER
            while self._status == "running" and (until := self._user_typing_until()) is not None:
                now = self._loop.time()
                if now >= deadline:
                    raise ConflictError("사용자가 이 터미널에 입력하는 중이다", code="user_typing")
                self._user_activity.clear()
                try:
                    async with asyncio.timeout(min(until, deadline) - now):
                        await self._user_activity.wait()
                except TimeoutError:
                    pass
            self._require_running()
            if turn != self._takeovers:
                # 기다리는 동안 사용자가 제어권을 가져갔다. 이어서 입력하면 그 의사를 거스른다.
                raise self._taken_over()
        except BaseException:
            self._agent_busy = False
            raise
        self._set_controller("agent", label)
        return turn

    @staticmethod
    def _taken_over() -> ConflictError:
        return ConflictError(
            "사용자가 터미널 제어권을 가져가 입력을 보내지 않았다", code="user_takeover"
        )

    def _release_agent(self) -> None:
        self._agent_busy = False
        if self._controller == "agent":
            self._set_controller("user" if self.vm_id else "none", None)
        elif self._artifact_ready():
            self._emit_state()

    async def send_agent_input(self, text: str, *, guard: WriteGuard | None = None) -> None:
        """에이전트가 실행 중인 프로그램에 답한다. 줄바꿈은 Enter(CR)로 보낸다.

        보낸 뒤에는 셸이 프롬프트에 있는지 알 수 없다(`agent_state().prompt_unknown`).
        """
        self._require_agent_access()
        if not text:
            raise InvalidRequestError("입력이 비어 있다", code="empty_input")
        if len(text) > MAX_AGENT_INPUT_CHARS:
            raise InvalidRequestError("입력이 너무 길다", code="input_too_long")
        self._require_running()
        if self._artifact_rerun() == "same_tab":
            raise ConflictError(
                "전용 산출물 셸에는 에이전트 입력을 보낼 수 없다", code="not_shell_terminal"
            )
        turn = await self._acquire_agent(None, new_command=False)
        try:
            data = text.replace("\r\n", "\r").replace("\n", "\r")
            if not await self._write(data, agent_turn=turn, guard=guard):
                self._require_running()
                if turn != self._takeovers:
                    raise self._taken_over()
                raise ConflictError("터미널에 쓸 수 없다(종료 중)", code="terminal_exited")
            with self._state_lock:
                self._prompt_unknown = True
                self._environment_unknown = True
            if "\x03" in text and self._prompt_id is None:
                # 에이전트가 스스로 중단시켰다. Ctrl-C가 실제로 간 뒤에만 남은 명령 추적을 푼다.
                # 가지 않았는데 풀면 다음 명령이 실행 중인 프로그램의 입력으로 들어간다.
                self._lingering = None
        finally:
            self._release_agent()

    async def takeover(self, *, interrupt: bool) -> None:
        with self._state_lock:
            self._takeovers += 1
            self._user_activity_count += 1
            self._prompt_unknown = True
            self._environment_unknown = True
        command = self._command
        # 아직 쓰기 시작하지 않은 명령(대기 중)은 중단시킬 것이 없고, 이후에도 쓰이지 않는다.
        active = command or self._lingering
        agent_running = active is not None and active.typed and not active.done.done()
        if (
            command is not None
            and not command.artifact
            and not command.done.done()
            and not command.handed_off
        ):
            command.interrupted = True
            command.finish()
            self._output_activity.set()  # Ctrl-C 뒤의 대기 중이면 깨운다
        if self._prompt_id is None and not (active and active.handed_off):
            self._lingering = None
        self._user_partial = False
        self._user_activity.set()  # 사용자 입력이 끝나기를 기다리던 에이전트를 깨운다
        self._set_controller("user", None)
        if interrupt and agent_running and self._status == "running":
            if active is not None:
                active.cancel_requested = True
            if active and active.handed_off:
                await self.write_user_input("\x03")
            else:
                await self._write("\x03")

    # ---- 공유 명령 실행 ----

    def _prepare_command(self, line: str, *, artifact: bool = False) -> _AgentCommand:
        self._nonce = (self._nonce + 1) & 0xFFFFFFFF
        nonce = f"{self._nonce:08x}"
        script = build_script(
            self.shell_family, line, nonce, scope=self._integration_scope, artifact=artifact
        )
        return _AgentCommand(
            script,
            self._screen.cursor_line,
            self._loop.create_future(),
            nonce=nonce,
            prompt_id=self._prompt_id,
            artifact=artifact,
        )

    def start_artifact(self) -> None:
        if self.vm_id is not None:
            raise ConflictError(
                "가상 머신 콘솔에서는 산출물을 실행할 수 없다", code="not_shell_terminal"
            )
        if self._artifact_rerun() != "same_tab" or self._command_line is None:
            raise ConflictError(
                "이 터미널에서는 새 탭에서 다시 실행해야 한다", code="rerun_unsupported"
            )
        if not self._artifact_ready():
            raise ConflictError("산출물 셸이 아직 입력을 받을 수 없다", code="terminal_busy")
        tracked = self._prepare_command(self._command_line, artifact=True)
        self._command = tracked
        self._ready = False
        self._artifact_run = ArtifactRun(id=tracked.nonce, source="artifact", status="running")
        self._artifact_task = self._loop.create_task(self._run_artifact(tracked))
        self._emit_state()

    async def _run_artifact(self, tracked: _AgentCommand) -> None:
        status: Literal["completed", "cancelled", "timed_out", "shell_exited", "unknown"]
        try:
            tracked.scan_from = self._screen.screen_line
            async with asyncio.timeout(ARTIFACT_TIMEOUT):
                if await self._write(tracked.script.text, command=tracked):
                    await asyncio.shield(tracked.done)
            if self._status == "exited" and not tracked.returned:
                status = "shell_exited"
            elif tracked.cancel_requested:
                status = "cancelled"
            elif tracked.exit_code is not None:
                status = "completed"
            else:
                status = "unknown"
        except TimeoutError:
            status = "timed_out"
        except ConflictError:
            status = "unknown"
        finally:
            self._command = None
            self._artifact_task = None
        if self._status == "running" and tracked.typed and not tracked.returned:
            self._lingering = tracked
        self._artifact_run = ArtifactRun(
            id=tracked.nonce,
            source="artifact",
            status=status,
            exit_code=tracked.exit_code if status in ("completed", "cancelled") else None,
        )
        self._emit_state()

    def console_input_version(self) -> int:
        self._require_running()
        if not self.vm_id or self.host_changed or self._user_partial or self._write_lock.locked():
            raise ConflictError("게스트 셸의 빈 프롬프트를 확인하세요.", code="terminal_busy")
        return self._user_activity_count

    async def run_command(
        self,
        command: str,
        timeout: float,  # noqa: ASYNC109
        *,
        guard: WriteGuard | None = None,
        console: tuple[str, int] | None = None,
    ) -> CommandResult:
        """`guard`: 쓰기 직전에 확인할 조건(`_write`). 끝 표식과 함께 정상 종료하면 셸이 프롬프트로
        돌아왔다고 보고, 그렇지 않으면(시한 초과, 중단, 취소) 알 수 없는 상태로 둔다."""
        if console is None:
            self._require_agent_access()
        elif console != (self.vm_id, self.console_input_version()):
            raise ConflictError("승인 뒤 게스트 콘솔이 바뀌었습니다.", code="approval_stale")
        if self.artifact_id is not None:
            raise ConflictError(
                "산출물 전용 터미널에서 에이전트 명령을 실행할 수 없다", code="not_shell_terminal"
            )
        self._require_running()
        if timeout <= 0:
            raise InvalidRequestError("timeout은 0보다 커야 한다", code="invalid_timeout")
        # Validate before acquiring control, even when no PTY bytes can be sent yet.
        tracked = self._prepare_command(command)
        if console and len(tracked.script.text.encode()) > 4096:
            raise InvalidRequestError("시리얼 명령이 너무 깁니다.", code="command_too_long")
        if self.shell_family == "posix" and _SUDO_COMMAND.search(command):
            tracked.handoff = self._loop.create_future()
        label = command.strip()
        if len(label) > AGENT_COMMAND_LABEL_CHARS:
            label = label[:AGENT_COMMAND_LABEL_CHARS] + "…"
        turn = await self._acquire_agent(label, new_command=True)
        if console is not None and console[1] != self._user_activity_count:
            self._release_agent()
            raise ConflictError("승인 뒤 게스트 콘솔이 바뀌었습니다.", code="approval_stale")
        if self._prompt_id is not None and not self._ready:
            self._release_agent()
            raise ConflictError("셸이 프롬프트로 돌아오지 않았다", code="terminal_busy")
        tracked.prompt_id = self._prompt_id
        self._command = tracked
        timed_out = False
        previous_command = self._shell_command
        try:
            if tracked.prompt_id is None:
                await self._settle_after_interrupt(tracked)
            # 기다리는 동안 사용자가 제어권을 가져갔거나 셸이 끝났으면 입력하지 않는다.
            if not tracked.done.done():
                prefix = _LINE_CLEAR[self.shell_family] if self._user_partial else ""
                self._user_partial = False
                tracked.mark = self._screen.cursor_line
                # 표식은 커서 줄 아래에 그려지는 것이 보통이지만, ConPTY가 커서를 화면 위쪽으로
                # 옮겨 그릴 때도 있다(크기 변경 직후). nonce가 명령마다 달라 화면 전체를 봐도 된다.
                tracked.scan_from = self._screen.screen_line
                if await self._write(
                    prefix + tracked.script.text, agent_turn=turn, command=tracked, guard=guard
                ):
                    try:
                        async with asyncio.timeout(timeout):
                            if tracked.handoff is None:
                                await asyncio.shield(tracked.done)
                            else:
                                await asyncio.wait(
                                    (tracked.done, tracked.handoff),
                                    return_when=asyncio.FIRST_COMPLETED,
                                )
                    except TimeoutError:
                        timed_out = not tracked.done.done()
                    if tracked.abrupt and tracked.prompt_id is None and not tracked.interrupted:
                        await self._settle_abrupt_end(tracked)
                    if (
                        tracked.prompt_id is not None
                        and tracked.exit_code is not None
                        and not tracked.returned
                    ):
                        # Native OSC D can arrive before ConPTY flushes the next prompt.
                        # Give ordinary sequential tool calls a chance to use that prompt.
                        try:
                            async with asyncio.timeout(PROMPT_RETURN_WAIT):
                                await tracked.prompt_seen.wait()
                        except TimeoutError:
                            pass
        except asyncio.CancelledError:
            # 호출자가 취소해도 이미 쓰기 시작한 명령은 터미널에서 계속 돈다.
            if (
                self._status == "running"
                and tracked.typed
                and not tracked.returned
                and (tracked.prompt_id is not None or tracked.end is None)
            ):
                self._lingering = tracked
            if tracked.typed:
                self._prompt_unknown = True
                self._shell_command = ShellCommand(source="agent", status="cancelled")
            else:
                self._shell_command = previous_command
            raise
        except ConflictError:
            self._shell_command = (
                ShellCommand(source="agent", status="unknown")
                if tracked.typed
                else previous_command
            )
            if tracked.typed and tracked.prompt_id is not None and not tracked.returned:
                self._lingering = tracked
            raise
        finally:
            self._command = None
            self._release_agent()
        if not tracked.typed:
            self._shell_command = previous_command
            self._emit_state()
            # 입력하기 전에 사용자가 제어권을 가져갔거나(Ctrl-C 뒤의 대기, 쓰기 락 대기 중) 셸이
            # 끝났다. 실행되지 않은 명령을 "실행 중 중단"으로 보고하지 않고 send_agent_input과
            # 같은 오류를 낸다.
            self._require_running()
            if turn != self._takeovers:
                raise self._taken_over()
            raise ConflictError("터미널에 쓸 수 없다(종료 중)", code="terminal_exited")
        if tracked.handed_off and not tracked.done.done() and self._status == "running":
            self._lingering = tracked
            self._emit_state()
            return CommandResult(output="", exit_code=None, needs_user_input=True)
        if self._status == "running" and (
            timed_out or (tracked.prompt_id is not None and not tracked.returned)
        ):
            self._lingering = tracked
        # 끝 표식을 본 정상 종료만 프롬프트로 돌아왔다고 본다.
        self._prompt_unknown = (
            timed_out
            or tracked.interrupted
            or tracked.exit_code is None
            or (tracked.prompt_id is not None and not tracked.returned)
        )
        shell_exited = self._status == "exited" and tracked.exit_code is None
        if (
            tracked.returned
            and tracked.sentinel_completed
            and not self._prompt_unknown
            and self._controller != "user"
        ):
            self._environment_unknown = False
        self._shell_command = ShellCommand(
            source="agent",
            status=(
                "timed_out"
                if timed_out
                else "cancelled"
                if tracked.interrupted
                else "shell_exited"
                if shell_exited
                else "completed"
                if tracked.exit_code is not None
                else "unknown"
            ),
            exit_code=None if timed_out or tracked.interrupted else tracked.exit_code,
        )
        self._emit_state()
        if console and (
            tracked.out_start is None
            or tracked.end is None
            or tracked.end[0] < tracked.out_start
            or tracked.interrupted
        ):
            # Never fall back to serial scrollback when guest command markers are absent.
            output, truncated = "", False
        else:
            output, truncated = self._collect_output(tracked)
        return CommandResult(
            output=output,
            exit_code=None if timed_out or tracked.interrupted else tracked.exit_code,
            timed_out=timed_out,
            interrupted=tracked.interrupted,
            truncated=truncated,
            shell_exited=shell_exited,
        )

    async def _settle_abrupt_end(self, tracked: _AgentCommand) -> None:
        """exit code 없이 끝난 명령이 셸을 끝낸 것인지(`exit`) 확인한다. 아니면 실패(1)로 본다."""
        try:
            async with asyncio.timeout(EXIT_AFTER_END_WAIT):
                await self._exited.wait()
        except TimeoutError:
            tracked.exit_code = 1

    def _scan(self, tracked: _AgentCommand) -> bool:
        """새로 그려진 줄에서 표식을 찾는다. END를 찾으면 True."""
        screen = self._screen
        lines = screen.logical_lines(tracked.scan_from)
        if tracked.out_start is None:
            for _, end, text in lines:
                if tracked.script.start.search(text):
                    tracked.out_start = end
                    if (
                        tracked is self._command
                        and not tracked.artifact
                        and not tracked.done.done()
                    ):
                        self._shell_command = ShellCommand(source="agent", status="running")
                        self._emit_state()
                    break
        # END는 START 아래쪽에서만, START를 본 뒤에만 찾지 않는다. 명령이 커서를 화면 위로 옮겨
        # 다시 그리면 END가 START보다 위에 찍히거나 START 줄이 덮어쓰인다. 숫자까지 채워진 END는
        # 이 명령의 실제 출력에만 있으므로(되울림에는 없다) 어디에 있든 명령이 끝난 것이다.
        for begin, _, text in lines:
            found = tracked.script.end.search(text)
            if found:
                tracked.end = (begin, found.start())
                if found.group(1) == END_ABRUPT:
                    tracked.abrupt = True
                else:
                    if tracked.osc_code is None:
                        tracked.exit_code = int(found.group(1))
                    tracked.sentinel_completed = True
                return True
        # 화면에 있는 줄은 아직 쓰이는 중이거나 다시 그려질 수 있어 다음에 다시 본다. 화면 위로 걸친
        # 줄의 앞부분은 logical_lines가 거슬러 올라가 붙여 준다.
        tracked.scan_from = screen.screen_line
        if (
            tracked.head is None
            and tracked.out_start is not None
            and screen.cursor_line - tracked.out_start >= _HEAD_CAPTURE_LINES
        ):
            head_lines = screen.logical_lines(tracked.out_start, limit=_HEAD_CAPTURE_LINES)
            tracked.head = "\n".join(text for _, _, text in head_lines)[: MAX_OUTPUT_CHARS // 4]
        return False

    def _collect_output(self, tracked: _AgentCommand) -> tuple[str, bool]:
        screen = self._screen
        texts: list[str] = []
        start = tracked.out_start
        end = tracked.end
        if end is not None and (start is None or end[0] < start):
            # START 줄이 덮어쓰였거나 END가 그 위에 찍혔다. 명령이 화면을 위에서부터 다시 그린
            # 경우다. 지금 화면에서 END 위쪽이 남은 출력이다.
            start = min(screen.screen_line, end[0])
        if start is None:
            # START도 END도 나오지 않았다(셸이 다른 프로그램을 실행 중이거나 아직 준비되지 않음).
            # 원인을 알 수 있게 명령을 입력한 뒤의 화면을 그대로 돌려준다.
            texts = [text for _, _, text in screen.logical_lines(tracked.mark)]
        else:
            for begin, _, text in screen.logical_lines(start):
                if begin < start:
                    continue
                if end is not None and begin >= end[0]:
                    if begin == end[0]:
                        texts.append(text[: end[1]])
                    break
                texts.append(text)
        while texts and not texts[-1].strip():
            texts.pop()
        while texts and not texts[0].strip():
            texts.pop(0)
        output = "\n".join(texts)
        truncated = False
        if tracked.out_start is not None and tracked.out_start < screen.first_line:
            # 출력이 히스토리 한도를 넘어 앞부분이 밀려났다.
            truncated = True
            if tracked.head:
                output = tracked.head + "\n… [중간 출력 생략] …\n" + output
        if len(output) > MAX_OUTPUT_CHARS:
            head = MAX_OUTPUT_CHARS // 4
            tail = MAX_OUTPUT_CHARS - head
            omitted = len(output) - MAX_OUTPUT_CHARS
            output = output[:head] + _OMITTED.format(count=omitted) + output[-tail:]
            truncated = True
        return output, truncated
