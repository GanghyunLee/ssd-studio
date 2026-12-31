"""터미널 세션 관리. Service API의 `TerminalService` (docs/architecture.md 3.2, 5).

사용자(WebSocket)와 에이전트(Tool)가 같은 세션을 쓴다. 모든 메서드는 서버의 asyncio 루프
스레드에서 호출한다.

OSC 133 통합을 확인한 셸에서는 시작한 셸의 프롬프트에서 명령을 보낸다. 선행 프롬프트를
확인할 수 없는 셸은 기존 sentinel을 쓰므로 현재 프로그램과 셸 문법을 확인할 수 없다.
"""

from __future__ import annotations

import asyncio
import logging
import re
import secrets
from collections.abc import Awaitable, Callable, Coroutine, Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path, PureWindowsPath
from typing import Literal

from ssd_studio.errors import ConflictError, InvalidRequestError, NotFoundError, UnavailableError
from ssd_studio.models import (
    ArtifactDeployment,
    CommandResult,
    Environment,
    LaunchSpec,
    ShellFamily,
    Terminal,
)
from ssd_studio.terminal.pty import PtyBackend, PtyProcess, default_backend
from ssd_studio.terminal.pty_pipe import PipeBackend
from ssd_studio.terminal.sentinel import build_script
from ssd_studio.terminal.session import AgentState, Subscription, TerminalSession, WriteGuard

logger = logging.getLogger(__name__)

MAX_COLS = 1000
MAX_ROWS = 500
MAX_TITLE_CHARS = 120
MAX_READ_LINES = 5000
MAX_TEST_DEVICES = 32
MAX_TEST_DEVICE_CHARS = 256

# 허용 디스크 지정이 사용자 아닌 이유로 지워진 까닭(`test_devices_cleared`의 `reason`, docs 7.4):
# 셸이 끝남, 에이전트가 컨테이너·VM 셸로 들어감, 원격 접속 산출물을 공유 터미널에서 실행함,
# 디스크 목록을 다시 조회했더니 지정한 장치가 없어졌거나 바뀜.
ClearedReason = Literal[
    "exited", "container_hop", "remote_hop", "device_changed", "host_changed", "disk_in_use"
]
# (터미널 id, 사유)
TestDevicesCleared = Callable[[str, str], None]
_Location = tuple[str | None, str | None]  # workspace ID and resolved local launch directory

ResolveLaunch = Callable[[str, str | None], tuple[Environment, LaunchSpec]]
ResolveUserLaunch = Callable[[str, str | None, bool], Awaitable[tuple[Environment, LaunchSpec]]]
# (environment_id, command, cwd) → 명령 한 줄을 실행하고 끝나는 프로세스(산출물 터미널, docs 9.3)
ResolveCommandLaunch = Callable[[str, str, str | None], tuple[Environment, LaunchSpec]]
ResolveIntegration = Callable[[Environment, LaunchSpec, str | None, str, bool], LaunchSpec | None]


def _resolve_local_cwd(cwd: str, strict: bool) -> str:
    return str(Path(cwd).expanduser().resolve(strict=strict))


def _check_size(cols: int, rows: int) -> None:
    if not (2 <= cols <= MAX_COLS and 1 <= rows <= MAX_ROWS):
        raise InvalidRequestError(
            f"터미널 크기가 범위를 벗어났다(cols 2~{MAX_COLS}, rows 1~{MAX_ROWS})",
            code="invalid_size",
        )


class TerminalService:
    def __init__(
        self,
        resolve_launch: ResolveLaunch,
        notify: Callable[[], None] | None = None,
        *,
        backend: PtyBackend | None = None,
        on_test_devices_cleared: TestDevicesCleared | None = None,
        resolve_user_launch: ResolveUserLaunch | None = None,
        resolve_command_launch: ResolveCommandLaunch | None = None,
        resolve_integration: ResolveIntegration | None = None,
        resolve_wsl_cwd: Callable[[str, str], Awaitable[tuple[str, str]]] | None = None,
    ) -> None:
        """`resolve_launch(environment_id, cwd)`는 대화형 셸의 실행 명세를 돌려준다.
        `resolve_command_launch(environment_id, command, cwd)`는 산출물 터미널의 실행 명세다.

        `notify`는 터미널 목록이나 상태가 바뀔 때마다 호출된다. `backend`는 테스트와 향후
        다른 콘솔 구현을 위한 것이며 기본값은 호스트 OS의 PTY다.
        """
        self._resolve_launch = resolve_launch
        self._resolve_user_launch = resolve_user_launch
        self._resolve_command_launch = resolve_command_launch
        self._resolve_integration = resolve_integration
        self._resolve_wsl_cwd = resolve_wsl_cwd
        self._notify_callback = notify
        self._on_test_devices_cleared = on_test_devices_cleared
        self._backend = backend if backend is not None else default_backend()
        self._sessions: dict[str, TerminalSession] = {}
        self._opening: dict[object, _Location] = {}
        self._closing: dict[asyncio.Task[None], _Location] = {}
        self._removing: dict[str, Callable[[_Location], bool]] = {}
        self._console_lock = asyncio.Lock()
        # 환경별 SSH 호스트 접속 설정 변경 횟수. 여는 도중에 바뀐 터미널도 `host_changed`로 연다.
        self._host_generations: dict[str, int] = {}
        self._closed = False

    def _notify(self) -> None:
        if self._notify_callback is None:
            return
        try:
            self._notify_callback()
        except Exception:
            logger.exception("터미널 변경 알림 실패")

    def _session(self, terminal_id: str) -> TerminalSession:
        session = self._sessions.get(terminal_id)
        if session is None:
            raise NotFoundError(f"터미널을 찾을 수 없다: {terminal_id}", code="terminal_not_found")
        return session

    @contextmanager
    def reserve_removal(
        self, workspace_id: str, checkout_key: Callable[[str], str] = str, root: Path | None = None
    ) -> Iterator[None]:
        def matches(location: _Location) -> bool:
            other, cwd = location
            return (other is not None and checkout_key(other) == checkout_key(workspace_id)) or (
                cwd is not None and root is not None and Path(cwd).is_relative_to(root)
            )

        changing = (*self._opening.values(), *self._closing.values())
        if (
            any(matches((ws, None)) for ws in self._removing)
            or any(matches(location) for location in changing)
            or any(
                t.workspace_id != workspace_id
                and matches((t.workspace_id, t.launch_cwd))
                and t.status == "running"
                for t in self.list()
            )
        ):
            raise ConflictError(
                "Worktree 또는 터미널 작업이 진행 중입니다.", code="worktree_in_use"
            )
        self._removing[workspace_id] = matches
        try:
            yield
        finally:
            del self._removing[workspace_id]

    @contextmanager
    def _starting(self, location: _Location) -> Iterator[None]:
        if any(matches(location) for matches in self._removing.values()):
            raise ConflictError("Worktree를 제거하고 있습니다.", code="worktree_in_use")
        key = object()
        self._opening[key] = location
        try:
            yield
        finally:
            del self._opening[key]

    async def wait_for_closing(self, workspace_id: str) -> None:
        # A concurrent close may already have removed a terminal from list().
        pending = [task for task, (ws, _) in self._closing.items() if ws == workspace_id]
        if pending:
            await asyncio.shield(asyncio.gather(*pending))

    async def create(
        self,
        environment_id: str,
        *,
        connection_version: str | None = None,
        workspace_id: str | None = None,
        cwd: str | None = None,
        title: str | None = None,
        cols: int = 120,
        rows: int = 30,
        command: str | None = None,
        artifact_id: str | None = None,
        deployment: tuple[ArtifactDeployment, str, LaunchSpec, str | None] | None = None,
        user_launch: bool = False,
        allow_saved_ssh_password: bool = False,
        openssh: bool = False,
    ) -> Terminal:
        """새 셸이나 `command` 실행 전용 산출물 터미널을 연다(docs 9.3)."""
        if self._closed:
            raise UnavailableError("터미널 서비스가 종료됐다", code="service_closed")
        if (command is None) != (artifact_id is None):
            raise InvalidRequestError("command와 artifact_id는 함께 줘야 한다")
        _check_size(cols, rows)
        title = self._clean_title(title) if title is not None else None
        generation = self._host_generations.get(environment_id, 0)
        requested_cwd = cwd
        launch_cwd = None
        if deployment is not None:
            launch_cwd = deployment[3]
        elif cwd and not environment_id.startswith("ssh:"):
            wsl = environment_id.startswith("wsl:")
            try:
                with self._starting((workspace_id, cwd)):
                    windows = PureWindowsPath(cwd)
                    if wsl and (
                        not windows.is_absolute()
                        or windows.drive.lower().startswith(("\\\\wsl$\\", "\\\\wsl.localhost\\"))
                    ):
                        if self._resolve_wsl_cwd:
                            cwd, launch_cwd = await self._resolve_wsl_cwd(environment_id, cwd)
                    else:
                        strict = bool(workspace_id and command is None and Path(cwd).is_absolute())
                        launch_cwd = await asyncio.to_thread(_resolve_local_cwd, cwd, strict)
                        cwd = launch_cwd
            except (OSError, RuntimeError, ValueError) as exc:
                raise InvalidRequestError("터미널 시작 경로를 확인할 수 없습니다.") from exc
        location = (workspace_id, launch_cwd)
        terminal_deployment = None
        if deployment is not None:
            report, marker, spec, _ = deployment
            terminal_deployment = (report, marker)
            environment = report.target_environment
            if environment.id != environment_id or artifact_id is None:
                raise InvalidRequestError("배포 터미널의 환경과 산출물이 필요하다.")
        elif command is None:
            if user_launch and self._resolve_user_launch:
                with self._starting(location):
                    environment, spec = await self._resolve_user_launch(
                        environment_id, cwd, openssh
                    )
                if not allow_saved_ssh_password and spec.ssh_credentials is not None:
                    spec = replace(spec, ssh_credentials=None)
            else:
                environment, spec = self._resolve_launch(environment_id, cwd)
        elif self._resolve_command_launch is None:
            raise UnavailableError("명령 터미널을 열 수 없다", code="unsupported")
        else:
            environment, spec = self._resolve_command_launch(environment_id, command, cwd)
        # A local launch without an explicit directory defaults to the user's home.
        if launch_cwd is None and environment.location == "local" and spec.cwd:
            with self._starting((workspace_id, spec.cwd)):
                try:
                    launch_cwd = str(await asyncio.to_thread(Path(spec.cwd).resolve))
                except (OSError, RuntimeError, ValueError) as exc:
                    raise InvalidRequestError("터미널 시작 경로를 확인할 수 없습니다.") from exc
            location = (workspace_id, launch_cwd)
            spec = replace(spec, cwd=launch_cwd)
        if connection_version is not None and environment.connection_version != connection_version:
            raise ConflictError(
                "SSH 호스트 설정이 바뀌었습니다. PC를 다시 선택하세요.",
                code="environment_changed",
            )
        scope = secrets.token_hex(8)
        integration = None
        if self._resolve_integration is not None and deployment is None:
            integration = self._resolve_integration(
                environment, spec, cwd, scope, command is not None
            )
            if integration is not None and command is not None:
                try:
                    build_script(integration.shell_family, command, "00000000", scope=scope)
                except InvalidRequestError:
                    integration = None  # Preserve commands valid only for a one-shot launch.
        terminal_id = secrets.token_hex(6)

        async def open_session(
            launch: LaunchSpec, integration_scope: str | None
        ) -> TerminalSession:
            proc = await self._spawn(environment, launch, cols, rows, location)
            session = TerminalSession(
                terminal_id=terminal_id,
                title=title or environment.label,
                environment=environment,
                shell_family=launch.shell_family,
                proc=proc,
                cols=cols,
                rows=rows,
                workspace_id=workspace_id,
                cwd=requested_cwd,
                launch_cwd=launch_cwd,
                artifact_id=artifact_id,
                command=command,
                deployment=terminal_deployment,
                integration_scope=integration_scope,
                on_change=self._notify,
                on_test_devices_cleared=lambda reason: self._devices_cleared(terminal_id, reason),
            )
            session.start()
            return session

        session: TerminalSession | None = None
        with self._starting(location):
            try:
                if integration is not None:
                    try:
                        session = await open_session(integration, scope)
                    except UnavailableError:
                        if self._closed:
                            raise
                    if session is not None:
                        if not await session.wait_for_integration():
                            fallback, session = session, None
                            await self._cleanup(location, fallback.dispose())
                        elif command is not None:
                            session.start_artifact()
                if session is None:
                    session = await open_session(spec, None)
                if self._closed:
                    raise UnavailableError("터미널 서비스가 종료됐다", code="service_closed")
            except BaseException:
                if session is not None:
                    await self._cleanup(location, session.dispose())
                raise
        if self._host_generations.get(environment_id, 0) != generation:
            session.host_changed = True
        self._sessions[terminal_id] = session
        self._notify()
        return session.snapshot()

    async def create_console(
        self,
        *,
        environment: Environment,
        vm_id: str,
        workspace_id: str | None,
        spec: LaunchSpec,
    ) -> Terminal:
        """서버가 만든 시리얼 연결 명세로 게스트 콘솔을 연다(docs 5.5)."""
        generation = self._host_generations.get(environment.id, 0)
        async with self._console_lock:
            if self._closed:
                raise UnavailableError("터미널 서비스가 종료됐다", code="service_closed")
            for session in self._sessions.values():
                if session.vm_id != vm_id:
                    continue
                terminal = session.snapshot()
                if terminal.status != "running":
                    continue
                if (
                    terminal.environment.id != environment.id
                    or terminal.workspace_id != workspace_id
                    or session.host_changed
                ):
                    raise ConflictError(
                        "열려 있는 가상 머신 콘솔 탭을 닫은 뒤 다시 연결하세요.",
                        code="vm_console_in_use",
                    )
                return terminal
            cols, rows = 120, 30
            location = (workspace_id, None)
            with self._starting(location):
                proc = await self._spawn(
                    environment, spec, cols, rows, location, backend=PipeBackend()
                )
                try:
                    if self._host_generations.get(environment.id, 0) != generation:
                        raise ConflictError(
                            "SSH 호스트 설정이 바뀌었습니다. 가상 머신 상태를 다시 조회하세요.",
                            code="environment_changed",
                        )
                    session = TerminalSession(
                        terminal_id=secrets.token_hex(6),
                        title=f"가상 머신 · {environment.label}",
                        environment=environment,
                        shell_family="posix",  # 선택한 게스트 셸. spec은 호스트의 실행 명세다.
                        proc=proc,
                        cols=cols,
                        rows=rows,
                        workspace_id=workspace_id,
                        cwd=None,
                        vm_id=vm_id,
                        on_change=self._notify,
                    )
                    session.start()
                except BaseException:
                    await self._cleanup(location, asyncio.to_thread(proc.close))
                    raise
            self._sessions[session.id] = session
            self._notify()
            return session.snapshot()

    async def _spawn(
        self,
        environment: Environment,
        spec: LaunchSpec,
        cols: int,
        rows: int,
        location: _Location,
        *,
        backend: PtyBackend | None = None,
    ) -> PtyProcess:
        if spec.shared_ssh:
            from ssd_studio.terminal.pty_ssh import SshPtyProcess

            return SshPtyProcess(spec, cols, rows, self._notify)
        backend = backend if backend is not None else self._backend
        spawn = asyncio.create_task(asyncio.to_thread(backend.spawn, spec, cols, rows))
        try:
            # ConPTY 생성과 프로세스 시작은 수십 ms 이상 걸릴 수 있다.
            proc = await asyncio.shield(spawn)
        except asyncio.CancelledError:

            async def reap() -> None:
                try:
                    pending = await spawn
                except OSError:
                    return
                await asyncio.to_thread(pending.close)

            await self._cleanup(location, reap())
            raise
        except OSError as exc:
            raise UnavailableError(
                f"{environment.label} 터미널을 시작할 수 없다: {exc}", code="spawn_failed"
            ) from exc
        if self._closed:
            await self._cleanup(location, asyncio.to_thread(proc.close))
            raise UnavailableError("터미널 서비스가 종료됐다", code="service_closed")
        return proc

    def rerun_artifact(self, terminal_id: str) -> Terminal:
        session = self._session(terminal_id)
        session.start_artifact()
        return session.snapshot()

    def list(self, workspace_id: str | None = None) -> list[Terminal]:
        return [
            session.snapshot()
            for session in self._sessions.values()
            if workspace_id is None or session.workspace_id == workspace_id
        ]

    def get(self, terminal_id: str) -> Terminal:
        return self._session(terminal_id).snapshot()

    def shell_family(self, terminal_id: str) -> ShellFamily:
        return self._session(terminal_id).shell_family

    def rename(self, terminal_id: str, title: str) -> Terminal:
        session = self._session(terminal_id)
        session.rename(self._clean_title(title))
        return session.snapshot()

    async def close(self, terminal_id: str) -> None:
        """프로세스 트리를 종료하고 세션을 목록에서 뺀다."""
        if self._session(terminal_id).vm_id is not None:
            async with self._console_lock:
                # 다음 연결은 이전 시리얼 연결이 정리된 뒤에 연다.
                close = asyncio.create_task(self._close_session(terminal_id))
                try:
                    await asyncio.shield(close)
                except asyncio.CancelledError:
                    await close
                    raise
            return
        await self._close_session(terminal_id)

    async def _close_session(self, terminal_id: str) -> None:
        session = self._session(terminal_id)
        del self._sessions[terminal_id]
        try:
            await self._cleanup(
                (session.workspace_id, session.snapshot().launch_cwd), session.dispose()
            )
        finally:
            self._notify()

    async def _cleanup(self, location: _Location, work: Coroutine[object, object, None]) -> None:
        closing = asyncio.create_task(work)
        self._closing[closing] = location
        closing.add_done_callback(self._closing.pop)
        await asyncio.shield(closing)

    # ---- 허용 디스크 지정 (docs 7) ----
    # 메모리에만 둔다. 키는 터미널 id(세션)다. 셸이 끝나거나 터미널을 닫거나 서버가 다시 시작하면
    # 지워지고, 바꿀 때마다 버전이 오른다. 지정은 사용자만 REST로 한다(Tool에는 지정 API가 없다).

    def test_devices(self, terminal_id: str) -> tuple[tuple[str, ...], int]:
        """(지정한 허용 디스크, 버전). 에이전트 Tool의 판정과 실행 직전 재판정이 쓴다."""
        return self._session(terminal_id).test_devices

    def set_test_devices(
        self,
        terminal_id: str,
        devices: list[str],
        *,
        expected_version: int | None = None,
        check: Callable[[Terminal], None] | None = None,
        disk_allowlist_enabled: bool = True,
        require_disk_inventory: bool | None = None,
    ) -> Terminal:
        """실행 중인 셸의 허용 디스크 목록과 목록 확인 설정을 바꾼다.

        앞뒤 공백을 자르고 중복을 없앤다. 빈 값, 제어 문자, 너무 긴 값, 너무 많은 목록은
        `InvalidRequestError`다. `expected_version`이 지금 버전(`Terminal.test_devices_version`)과
        다르면 `ConflictError(code="test_devices_changed")`다. 화면의 오래된 목록으로 서버가 지운
        지정을 되살리지 않게 한다. `check(터미널)`은 그 뒤 디스크 목록 버전을 확인한다(7.4).
        예외를 내면 바꾸지 않는다.
        """
        session = self._session(terminal_id)
        if session.vm_id is not None:
            raise ConflictError(
                "가상 머신 콘솔에는 허용 디스크를 지정할 수 없다", code="not_shell_terminal"
            )
        if session.artifact_id is not None:
            raise ConflictError(
                "산출물 전용 터미널에는 허용 디스크를 지정할 수 없다",
                code="not_shell_terminal",
            )
        if session.host_changed:
            raise ConflictError(
                "SSH 호스트 설정을 바꾸기 전에 연 터미널이다. 새 터미널을 열어 지정하라",
                code="environment_changed",
            )
        cleaned = _clean_devices(devices)
        if expected_version is not None and expected_version != session.test_devices[1]:
            raise ConflictError(
                "그사이 허용 디스크 지정이 바뀌었다. 목록을 다시 읽고 다시 지정하라",
                code="test_devices_changed",
            )
        if check is not None:
            check(session.snapshot())
        session.set_test_devices(
            cleaned,
            disk_allowlist_enabled=disk_allowlist_enabled,
            require_disk_inventory=require_disk_inventory,
        )
        return session.snapshot()

    def clear_test_devices(self, terminal_id: str, reason: ClearedReason) -> bool:
        """지정을 지운다(에이전트가 컨테이너 셸로 들어감, 장치 바뀜 등). 지운 것이 있었으면 알리고
        True."""
        session = self._sessions.get(terminal_id)
        if session is None or not session.clear_test_devices():
            return False
        self._devices_cleared(terminal_id, reason)
        return True

    def host_changed(self, environment_id: str) -> None:
        """SSH 호스트의 접속 설정이 바뀌었거나 호스트를 지웠다. 그 환경의 실행 중 터미널은 예전
        설정으로 연 것(다른 기계일 수 있다)이라 지정을 지우고(`host_changed`) 다시 지정하지 못하게
        한다."""
        self._host_generations[environment_id] = self._host_generations.get(environment_id, 0) + 1
        for session in list(self._sessions.values()):
            terminal = session.snapshot()
            if terminal.environment.id != environment_id or terminal.status != "running":
                continue
            if session.mark_host_changed():
                self._devices_cleared(session.id, "host_changed")

    def _devices_cleared(self, terminal_id: str, reason: str) -> None:
        if self._on_test_devices_cleared is None:
            return
        try:
            self._on_test_devices_cleared(terminal_id, reason)
        except Exception:
            logger.exception("허용 디스크 지정 해제 알림 실패")

    def resize(self, terminal_id: str, cols: int, rows: int) -> None:
        _check_size(cols, rows)
        self._session(terminal_id).resize(cols, rows)

    def ssh_login_state(self, terminal_id: str) -> str:
        return self._session(terminal_id).ssh_login_state()

    async def wait_for_ssh_login(self, terminal_id: str) -> str:
        return await self._session(terminal_id).wait_for_ssh_login()

    async def wait_for_output(self, terminal_id: str, seconds: int) -> None:
        await self._session(terminal_id).wait_for_output(seconds)

    def read_output(self, terminal_id: str, *, lines: int = 200) -> str:
        """최근 출력의 마지막 `lines`줄. ANSI 시퀀스를 해석해 화면에 보이는 텍스트로 돌려준다."""
        if lines < 1:
            raise InvalidRequestError("lines는 1 이상이어야 한다", code="invalid_lines")
        return self._session(terminal_id).read_output(min(lines, MAX_READ_LINES))

    def submit_ssh_password(
        self, terminal_id: str, attempt: int, data: str, remember: bool = False
    ) -> None:
        self._session(terminal_id).submit_ssh_password(attempt, data, remember)

    async def write_user_input(self, terminal_id: str, data: str) -> None:
        """사용자 키 입력. 에이전트가 제어 중이면 `ConflictError(code="agent_in_control")`."""
        await self._session(terminal_id).write_user_input(data)

    async def takeover(self, terminal_id: str, *, interrupt: bool = True) -> Terminal:
        """사용자가 제어권을 가져온다. 진행 중인 `run_command`는 `interrupted=True`로 끝난다
        (아직 입력하지 않았으면 `ConflictError(code="user_takeover")`).

        `interrupt`가 참이면 에이전트 명령이 돌고 있을 때 Ctrl-C를 보낸다. 거짓이면 명령은
        계속 돌고 사용자가 이어서 입력할 수 있다(비밀번호 입력 등). Ctrl-C는 한 번 보낼 뿐이며
        프로그램이 실제로 멈췄는지는 확인하지 않는다(무시하는 프로그램, 막 시작한 프로그램).
        """
        session = self._session(terminal_id)
        await session.takeover(interrupt=interrupt)
        return session.snapshot()

    def console_input_version(self, terminal_id: str) -> int:
        return self._session(terminal_id).console_input_version()

    async def run_console_command(
        self, terminal_id: str, command: str, wait: float, *, vm_id: str, input_version: int
    ) -> CommandResult:
        """그룹에 포함된 POSIX 게스트에서 개별 승인한 명령만 실행한다."""
        return await self._session(terminal_id).run_command(
            command, wait, console=(vm_id, input_version)
        )

    async def run_command(
        self,
        terminal_id: str,
        command: str,
        *,
        timeout: float = 120.0,  # noqa: ASYNC109 - 시한을 넘겨도 예외가 아니라 결과를 돌려준다
        guard: WriteGuard | None = None,
    ) -> CommandResult:
        """에이전트가 공유 터미널에서 명령을 실행하고 출력과 exit code를 받는다.

        - 끝나기 전에 `timeout`이 지나면 `timed_out=True`와 그때까지의 출력을 돌려준다. 명령은
          죽이지 않고 제어권만 놓는다. 명령이 끝나기 전의 다음 `run_command`는 `terminal_busy`다.
        - sudo 인증 대기는 즉시 사용자에게 넘긴다(needs_user_input=True). 명령은 계속 돈다.
        - 입력한 뒤 사용자가 제어권을 가져가면 `interrupted=True`, 명령 도중 셸이 끝나면
          `exit_code=None`.
        - 오류: `user_typing`, `terminal_busy`, `terminal_exited`(ConflictError),
          실행할 수 없는 명령 형식(InvalidRequestError). 명령을 입력하기 전에 사용자가 제어권을
          가져가면 `user_takeover`, 셸이 끝나면 `terminal_exited`(아무것도 입력하지 않았다).
          셸별 제약은 `sentinel` 모듈 참고.
        - `guard`: 쓰기 직전(락 안)에 `AgentState`로 확인할 조건. 거짓이면 입력하지 않고
          `approval_stale`(ConflictError)이다.
        """
        return await self._session(terminal_id).run_command(command, timeout, guard=guard)

    async def send_agent_input(
        self, terminal_id: str, text: str, *, guard: WriteGuard | None = None
    ) -> None:
        """에이전트가 실행 중인 프로그램의 프롬프트에 글자를 그대로 보낸다. 중재 규칙은 같다."""
        await self._session(terminal_id).send_agent_input(text, guard=guard)

    def agent_state(self, terminal_id: str) -> AgentState:
        """허용 디스크 설정과 버전, 프롬프트 확인 여부, 사용자 조작 횟수(에이전트 Tool용)."""
        return self._session(terminal_id).agent_state()

    def subscribe(self, terminal_id: str) -> Subscription:
        """현재 상태, 스크롤백 재생, 이후의 출력과 상태 변화를 차례로 받는 구독."""
        return self._session(terminal_id).subscribe()

    async def aclose(self) -> None:
        """모든 세션을 닫는다. 이후 `create`는 실패한다."""
        self._closed = True
        async with self._console_lock:
            sessions = list(self._sessions.values())
            self._sessions.clear()
        if not sessions and not self._closing:
            return
        results = await asyncio.gather(
            *(session.dispose() for session in sessions), *self._closing, return_exceptions=True
        )
        for result in results:
            if isinstance(result, Exception):
                logger.error("터미널 종료 실패: %r", result)
        self._notify()

    @staticmethod
    def _clean_title(title: str) -> str:
        title = title.strip()
        if not title:
            raise InvalidRequestError("제목이 비어 있다", code="empty_title")
        if len(title) > MAX_TITLE_CHARS:
            raise InvalidRequestError(
                f"제목이 너무 길다(한도 {MAX_TITLE_CHARS}자)", code="title_too_long"
            )
        return title


_DEVICE_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


def _clean_devices(devices: list[str]) -> tuple[str, ...]:
    cleaned: list[str] = []
    for device in devices:
        value = device.strip()
        if not value:
            raise InvalidRequestError("허용 디스크 값이 비어 있다", code="invalid_test_device")
        if len(value) > MAX_TEST_DEVICE_CHARS or _DEVICE_CONTROL.search(value):
            raise InvalidRequestError(
                f"허용 디스크 값은 {MAX_TEST_DEVICE_CHARS}자 이하이고 제어 문자가 없어야 한다",
                code="invalid_test_device",
            )
        cleaned.append(value)
    unique = tuple(dict.fromkeys(cleaned))
    if len(unique) > MAX_TEST_DEVICES:
        raise InvalidRequestError(
            f"허용 디스크는 {MAX_TEST_DEVICES}개까지 지정할 수 있다", code="too_many_test_devices"
        )
    return unique
