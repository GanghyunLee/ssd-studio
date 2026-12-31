"""세션·서비스 동작을 가짜 PTY로 확인한다(셸 없이 결정적으로 재현할 수 있는 부분)."""

from __future__ import annotations

import asyncio
import queue
import re
import threading
import time
from collections.abc import AsyncIterator, Callable
from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from ssd_studio.errors import (
    ConflictError,
    InvalidRequestError,
    NotFoundError,
    StudioError,
    UnavailableError,
)
from ssd_studio.models import Environment, LaunchSpec, ShellFamily, Terminal
from ssd_studio.services import create_services
from ssd_studio.terminal import OutputEvent, StateEvent, Subscription, TerminalService, _output
from ssd_studio.terminal import session as session_module
from ssd_studio.terminal.pty import WriteGate

ENVIRONMENT = Environment(id="fake", kind="bash", label="Fake", location="local")
# 입력된 명령 줄에서 표식의 nonce를 찾는다(posix `%s_<n>_`, powershell `'S_<n>__'`, cmd `^S_<n>__`).
_NONCE = re.compile(rb"[sS]_([0-9a-f]{8})_")
SCRIPT = b"__SDS_"  # 명령 줄이 입력됐는지 확인하는 표시


class FakeProcess:
    """`PtyProcess` 구현. 테스트가 출력을 밀어 넣고 입력을 관찰한다."""

    pid = None

    def __init__(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop
        self._output: queue.Queue[bytes] = queue.Queue()
        self._written_event = asyncio.Event()
        self.written: list[bytes] = []
        self.pieces: list[bytes] = []  # PTY에 실제로 들어간 조각(쓰다 멈춘 입력 포함)
        self.sizes: list[tuple[int, int]] = []
        self.exit_code: int | None = 0
        self.closed = False
        # 입력을 받았을 때 돌려줄 출력(셸 흉내). None이면 아무것도 출력하지 않는다.
        self.reply: Callable[[bytes], bytes | None] | None = None
        # 설정하면 쓰기가 이 이벤트를 기다린다(자식이 입력을 읽지 않아 쓰기가 막힌 상황).
        self.gate: threading.Event | None = None
        # 설정하면 이 크기의 조각으로 나눠 쓰고, 조각 사이에 `writable`을 기다린다(출력이 많아
        # PTY가 다시 쓰기 가능해지기까지 걸리는 상황). `paused`는 그 대기에 들어가면 선다.
        self.chunk: int | None = None
        self.writable = threading.Event()
        self.paused = threading.Event()

    def read(self) -> bytes:
        return self._output.get()

    def write(self, data: bytes, gate: WriteGate | None = None) -> int:
        if self.gate is not None:
            self.gate.wait(30)
        size = self.chunk or max(len(data), 1)
        pieces = [data[start : start + size] for start in range(0, len(data), size)]
        done = 0
        for index, piece in enumerate(pieces):
            if index and self.chunk is not None:
                self.paused.set()
                self.writable.wait(30)
                self.writable.clear()
            # 실제 PTY처럼 쓰기 가능해진 뒤 확인하고 그 안에서 조각을 쓴다.
            with gate() if gate is not None else nullcontext(True) as allowed:
                if not allowed:
                    return done
                self.pieces.append(piece)
            done += len(piece)
        self.written.append(data)
        self._loop.call_soon_threadsafe(self._written_event.set)
        if self.reply is not None:
            answer = self.reply(data)
            if answer:
                self.emit(answer)
        return len(data)

    def resize(self, cols: int, rows: int) -> None:
        self.sizes.append((cols, rows))

    def wait(self, timeout: float | None = None) -> int | None:
        return self.exit_code

    def close(self) -> None:
        self.closed = True
        self._output.put(b"")

    def emit(self, data: bytes | str) -> None:
        self._output.put(data.encode() if isinstance(data, str) else data)

    def finish(self, code: int | None) -> None:
        self.exit_code = code
        self._output.put(b"")

    async def wait_written(self, needle: bytes, wait: float = 10.0) -> bytes:
        async with asyncio.timeout(wait):
            while True:
                joined = b"".join(self.written)
                if needle in joined:
                    return joined
                self._written_event.clear()
                await self._written_event.wait()


def nonce_of(written: bytes) -> str:
    found = _NONCE.search(written)
    assert found is not None, written
    return found.group(1).decode()


def osc(kind: str, scope: str, run: str, end: str = "\x07") -> str:
    return f"\x1b]133;{kind};sds={scope}:{run}{end}"


def shell_reply(output: str = "out", code: int = 0) -> Callable[[bytes], bytes | None]:
    """명령 줄을 받으면 되울림, START, 출력, END, 프롬프트를 돌려주는 셸 흉내."""

    def reply(data: bytes) -> bytes | None:
        found = _NONCE.search(data)
        if found is None:
            return None
        nonce = found.group(1).decode()
        echoed = data.decode().replace("\r", "\r\n")
        return (
            f"{echoed}__SDS_S_{nonce}__\r\n{output}\r\n\r\n__SDS_E_{nonce}_{code}__\r\n$ "
        ).encode()

    return reply


class Fixture:
    def __init__(self) -> None:
        self.processes: list[FakeProcess] = []
        self.notified = 0
        self.family: ShellFamily = "posix"
        self.spawn_error: OSError | None = None
        self.loop = asyncio.get_running_loop()
        self.integrate = False
        self.prompt_on_launch = True
        self.service = TerminalService(
            self._resolve,
            self._notify,
            backend=self,
            resolve_command_launch=self._resolve_command,
            resolve_integration=self._integration,
        )
        self.specs: list[LaunchSpec] = []

    def _resolve(self, environment_id: str, cwd: str | None) -> tuple[Environment, LaunchSpec]:
        if environment_id != ENVIRONMENT.id:
            raise NotFoundError("환경 없음", code="environment_not_found")
        return ENVIRONMENT, LaunchSpec(["fake"], self.family, cwd=cwd)

    def _resolve_command(
        self, environment_id: str, command: str, cwd: str | None
    ) -> tuple[Environment, LaunchSpec]:
        environment, _ = self._resolve(environment_id, cwd)
        return environment, LaunchSpec(["fake", "-c", command], self.family, cwd=cwd)

    def _notify(self) -> None:
        self.notified += 1

    def _integration(
        self,
        environment: Environment,
        spec: LaunchSpec,
        cwd: str | None,
        scope: str,
        artifact: bool,
    ) -> LaunchSpec | None:
        return replace(spec, argv=["osc", scope]) if self.integrate else None

    def spawn(self, spec: LaunchSpec, cols: int, rows: int) -> FakeProcess:
        if self.spawn_error is not None:
            raise self.spawn_error
        self.specs.append(spec)
        process = FakeProcess(self.loop)  # spawn은 작업 스레드에서 호출된다
        self.processes.append(process)
        if spec.argv[0] == "osc" and self.prompt_on_launch:
            process.emit(osc("A", spec.argv[1], "p1") + "$ ")
        return process

    async def open(self, family: ShellFamily = "posix") -> tuple[Terminal, FakeProcess]:
        self.family = family
        terminal = await self.service.create(ENVIRONMENT.id)
        return terminal, self.processes[-1]


@pytest.fixture
async def fx(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Fixture]:
    # 가짜 셸은 Ctrl-C에 반응하지 않는다. 반응을 기다리는 시간을 줄여 둔다.
    monkeypatch.setattr(session_module, "INTERRUPT_SETTLE_MAX", 0.1)
    fixture = Fixture()
    yield fixture
    await fixture.service.aclose()


async def next_output(subscription: Subscription, wait: float = 10.0) -> str:
    async with asyncio.timeout(wait):
        async for event in subscription:
            if isinstance(event, OutputEvent):
                return event.data
    raise AssertionError("구독이 끝났다")


async def next_state(
    subscription: Subscription, predicate: Callable[[Terminal], bool], wait: float = 10.0
) -> Terminal:
    async with asyncio.timeout(wait):
        async for event in subscription:
            if isinstance(event, StateEvent) and predicate(event.terminal):
                return event.terminal
    raise AssertionError("구독이 끝났다")


# ---- 생성·조회·종료 ----


async def test_create_list_get_rename_close(fx: Fixture, tmp_path: Path) -> None:
    first = await fx.service.create(
        ENVIRONMENT.id, workspace_id="ws1", cwd=str(tmp_path), title=" Build "
    )
    second = await fx.service.create(ENVIRONMENT.id)
    assert first.title == "Build" and first.cwd == str(tmp_path) and first.workspace_id == "ws1"
    assert second.title == "Fake" and second.status == "running" and second.controller == "none"
    assert [t.id for t in fx.service.list()] == [first.id, second.id]
    assert [t.id for t in fx.service.list("ws1")] == [first.id]
    assert fx.service.shell_family(first.id) == "posix"

    notified = fx.notified
    assert fx.service.rename(first.id, "Logs").title == "Logs"
    assert fx.notified == notified + 1
    with pytest.raises(InvalidRequestError):
        fx.service.rename(first.id, "   ")

    await fx.service.close(first.id)
    assert fx.processes[0].closed
    assert fx.notified == notified + 2
    with pytest.raises(NotFoundError):
        fx.service.get(first.id)
    with pytest.raises(NotFoundError):
        await fx.service.close(first.id)


async def test_worktree_removal_observes_opening_and_closing_terminals(
    fx: Fixture, repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    services = create_services(repo.parent / "state")
    services.terminals = fx.service
    project = services.projects.register(str(repo))
    ws = await services.projects.add_worktree(project.id, "topic", True)
    with fx.service.reserve_removal(ws.id):
        with pytest.raises(ConflictError):
            await fx.service.create("fake", workspace_id=ws.id)
        other = await fx.service.create("fake", workspace_id="other")
        await fx.service.close(other.id)
    entered = asyncio.Event()
    resume = asyncio.Event()
    spawn = fx.service._spawn

    async def delayed_spawn(*args, **kwargs):
        entered.set()
        await resume.wait()
        return await spawn(*args, **kwargs)

    monkeypatch.setattr(fx.service, "_spawn", delayed_spawn)
    opening = asyncio.create_task(fx.service.create("fake", workspace_id=ws.id))
    try:
        await entered.wait()
        with pytest.raises(ConflictError):
            await services.remove_worktree(project.id, ws.id, force=True)
    finally:
        resume.set()
        shell = await opening
    entered.clear()
    resume.clear()
    session = fx.service._session(shell.id)
    dispose = session.dispose

    async def delayed_dispose():
        entered.set()
        await resume.wait()
        await dispose()

    monkeypatch.setattr(session, "dispose", delayed_dispose)
    closing = asyncio.create_task(fx.service.close(shell.id))
    try:
        await entered.wait()
        with pytest.raises(ConflictError):
            await services.remove_worktree(project.id, ws.id, force=True)
    finally:
        resume.set()
        await closing
        await services.aclose()


@pytest.mark.parametrize("restart", [False, True, "root", "linked"])
async def test_worktree_removal_respects_other_registered_prefix(
    fx: Fixture, repo: Path, restart: bool | str
) -> None:
    services = create_services(repo.parent / "state")
    services.terminals = fx.service
    try:
        project = services.projects.register(str(repo))
        folder = repo / "sub/dir"
        if restart == "linked":
            link = repo.parent / "alias"
            try:
                link.symlink_to(repo, target_is_directory=True)
            except OSError:
                pytest.skip("Directory symlinks unavailable")
            folder = link / "sub/dir"
        nested = services.projects.register(str(folder))
        ws = await services.projects.add_worktree(project.id, "alias", True)
        _, alias = await services.projects.workspaces(nested.id)
        assert alias.checkout_root_id == ws.id
        if restart:
            services.projects._checkout_keys.clear()
        from_alias = restart is True
        shell = await fx.service.create("fake", workspace_id=ws.id if from_alias else alias.id)
        with pytest.raises(ConflictError):
            await services.remove_worktree(
                nested.id if from_alias else project.id,
                alias.id if from_alias else ws.id,
                close_terminals=True,
            )
        assert fx.service.get(shell.id).status == "running"
    finally:
        await services.aclose()


@pytest.mark.parametrize("retarget", [False, True])
async def test_terminal_in_direct_subfolder_link_blocks_removal(
    fx: Fixture, repo: Path, retarget: bool
) -> None:
    services = create_services(repo.parent / "state")
    services.terminals = fx.service
    try:
        project = services.projects.register(str(repo))
        ws = await services.projects.add_worktree(project.id, "root-alias", True)
        link = repo.parent / "direct"
        try:
            link.symlink_to(Path(ws.path) / "sub/dir", target_is_directory=True)
        except OSError:
            pytest.skip("Directory symlinks unavailable")
        nested = services.projects.register(str(link))
        [alias] = await services.projects.workspaces(nested.id)
        await fx.service.create("fake", workspace_id=alias.id, cwd=str(link))
        if retarget:
            link.unlink()
            link.symlink_to(repo / "sub/dir", target_is_directory=True)
        with pytest.raises(ConflictError):
            await services.remove_worktree(project.id, ws.id, force=True)
    finally:
        await services.aclose()


@pytest.mark.parametrize("artifact", [False, True])
async def test_untagged_local_terminal_protects_launch_path(
    fx: Fixture, tmp_path: Path, artifact: bool
) -> None:
    (tmp_path / "child").mkdir()
    alias = tmp_path / "child" / ".."
    shell = await fx.service.create(
        "fake",
        cwd=str(alias),
        command="tool" if artifact else None,
        artifact_id="build" if artifact else None,
    )
    assert fx.specs[0].cwd == str(await asyncio.to_thread(tmp_path.resolve))
    assert shell.cwd == str(alias)
    with pytest.raises(ConflictError), fx.service.reserve_removal("ws", root=tmp_path):
        pass
    await fx.service.close(shell.id)


@pytest.mark.parametrize("requested", ["/alias", r"\\wsl.localhost\Other\alias"])
async def test_wsl_terminal_protects_mapped_checkout(
    fx: Fixture, tmp_path: Path, requested: str
) -> None:
    environment = Environment(id="wsl:Dev", kind="wsl", label="Dev", location="wsl")

    async def resolve_cwd(environment_id: str, cwd: str) -> tuple[str, str]:
        assert (environment_id, cwd) == ("wsl:Dev", requested)
        return "/custom/d/repo", str(tmp_path)

    service = TerminalService(
        lambda _, cwd: (environment, LaunchSpec(["wsl", cwd or ""], "posix")),
        backend=fx,
        resolve_wsl_cwd=resolve_cwd,
    )
    try:
        shell = await service.create(environment.id, cwd=requested)
        assert shell.cwd == requested
        assert fx.specs[0].argv[-1] == "/custom/d/repo"
        with pytest.raises(ConflictError), service.reserve_removal("ws", root=tmp_path):
            pass
    finally:
        await service.aclose()


async def test_repeated_cancel_during_spawn_keeps_removal_blocked(
    fx: Fixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    started = asyncio.Event()
    release = threading.Event()
    spawn = fx.spawn

    def slow_spawn(*args):
        fx.loop.call_soon_threadsafe(started.set)
        release.wait(10)
        return spawn(*args)

    monkeypatch.setattr(fx, "spawn", slow_spawn)
    opening = asyncio.create_task(fx.service.create("fake", workspace_id="busy"))
    try:
        await asyncio.wait_for(started.wait(), 5)
        opening.cancel()
        await asyncio.sleep(0)
        opening.cancel()
        await asyncio.sleep(0)
        with pytest.raises(ConflictError), fx.service.reserve_removal("busy"):
            pass
    finally:
        release.set()
        await asyncio.gather(opening, return_exceptions=True)
        await fx.service.aclose()
    assert fx.processes[0].closed


async def test_cancelled_integration_cleanup_keeps_removal_blocked(
    fx: Fixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    fx.integrate = True
    started = asyncio.Event()
    release = threading.Event()
    close = FakeProcess.close

    def slow_close(proc):
        fx.loop.call_soon_threadsafe(started.set)
        release.wait(10)
        close(proc)

    async def fallback(_session):
        return False

    monkeypatch.setattr(FakeProcess, "close", slow_close)
    monkeypatch.setattr(session_module.TerminalSession, "wait_for_integration", fallback)
    opening = asyncio.create_task(fx.service.create("fake", workspace_id="busy"))
    try:
        await asyncio.wait_for(started.wait(), 5)
        opening.cancel()
        with pytest.raises(asyncio.CancelledError):
            await opening
        with pytest.raises(ConflictError), fx.service.reserve_removal("busy"):
            pass
    finally:
        release.set()
        await fx.service.aclose()
    assert fx.processes[0].closed


async def test_spawn_failure_and_resolve_errors(fx: Fixture) -> None:
    with pytest.raises(NotFoundError):
        await fx.service.create("missing")
    fx.spawn_error = FileNotFoundError("no such shell")
    with pytest.raises(UnavailableError) as raised:
        await fx.service.create(ENVIRONMENT.id)
    assert raised.value.code == "spawn_failed"
    assert fx.service.list() == []


@pytest.mark.parametrize(("cols", "rows"), [(1, 30), (120, 0), (5000, 30)])
async def test_invalid_sizes_are_rejected(fx: Fixture, cols: int, rows: int) -> None:
    with pytest.raises(InvalidRequestError):
        await fx.service.create(ENVIRONMENT.id, cols=cols, rows=rows)
    terminal, process = await fx.open()
    with pytest.raises(InvalidRequestError):
        fx.service.resize(terminal.id, cols, rows)
    fx.service.resize(terminal.id, 90, 20)
    assert process.sizes == [(90, 20)]


async def test_aclose_closes_everything_and_blocks_create(fx: Fixture) -> None:
    terminal, process = await fx.open()
    subscription = fx.service.subscribe(terminal.id)
    await fx.service.aclose()
    assert process.closed
    assert fx.service.list() == []
    async with asyncio.timeout(5):
        assert [event async for event in subscription if isinstance(event, OutputEvent)] == []
    with pytest.raises(UnavailableError):
        await fx.service.create(ENVIRONMENT.id)


# ---- 출력 ----


async def test_multibyte_characters_split_across_reads_survive(fx: Fixture) -> None:
    terminal, process = await fx.open()
    subscription = fx.service.subscribe(terminal.id)
    encoded = "가나".encode()
    process.emit(encoded[:4])  # "가" + "나"의 첫 바이트
    assert await next_output(subscription) == "가"
    process.emit(encoded[4:])
    assert await next_output(subscription) == "나"
    assert fx.service.read_output(terminal.id) == "가나"


async def test_late_subscriber_gets_state_then_scrollback_then_live_output(fx: Fixture) -> None:
    terminal, process = await fx.open()
    early = fx.service.subscribe(terminal.id)
    # ConPTY가 시작할 때 보내는 장치 속성 조회(\x1b[c)가 섞인 출력
    process.emit("\x1b[c\x1b[?1004hhello\r\n")
    live = await next_output(early)
    assert "\x1b[c" in live  # 접속해 있던 클라이언트에는 그대로 전달한다

    late = fx.service.subscribe(terminal.id)
    first = await late.get()
    assert isinstance(first, StateEvent) and first.terminal.id == terminal.id
    replay = await late.get()
    assert isinstance(replay, OutputEvent)
    assert "hello" in replay.data
    # 재생분에서는 조회를 뺀다. 다시 보내면 xterm.js가 응답을 입력으로 돌려보낸다.
    assert "\x1b[c" not in replay.data and "\x1b[?1004h" in replay.data

    process.emit("more")
    assert await next_output(late) == "more"
    assert await next_output(early) == "more"


async def test_read_output_strips_ansi_and_limits_lines(fx: Fixture) -> None:
    terminal, process = await fx.open()
    subscription = fx.service.subscribe(terminal.id)
    process.emit("".join(f"\x1b[32mline {i}\x1b[0m\r\n" for i in range(50)) + "END")
    async with asyncio.timeout(10):
        while "END" not in fx.service.read_output(terminal.id):
            await subscription.get()
    assert fx.service.read_output(terminal.id, lines=3) == "line 48\nline 49\nEND"
    assert fx.service.read_output(terminal.id).splitlines()[0] == "line 0"
    with pytest.raises(InvalidRequestError):
        fx.service.read_output(terminal.id, lines=0)


async def test_detached_rename_only_builds_the_returned_snapshot(
    fx: Fixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    terminal, _ = await fx.open()
    snapshot = session_module.TerminalSession.snapshot
    calls = 0

    def counted(session: session_module.TerminalSession) -> Terminal:
        nonlocal calls
        calls += 1
        return snapshot(session)

    monkeypatch.setattr(session_module.TerminalSession, "snapshot", counted)
    renamed = fx.service.rename(terminal.id, "Logs")
    assert calls == 1
    assert renamed.state_version > terminal.state_version
    assert await fx.service.subscribe(terminal.id).get() == StateEvent(renamed)


async def test_cursor_query_is_answered_when_no_terminal_is_attached(fx: Fixture) -> None:
    terminal, process = await fx.open()
    # ConPTY가 크기 변경 뒤에 보내는 커서 위치 조회. 화면을 가진 클라이언트가 없으면 직접 답한다.
    process.emit("line1\r\n$ \x1b[6n")
    assert await process.wait_written(b"R") == b"\x1b[2;3R"
    assert fx.service.get(terminal.id).controller == "none"


async def test_attached_terminal_answers_cursor_query_and_model_follows(fx: Fixture) -> None:
    terminal, process = await fx.open()
    subscription = fx.service.subscribe(terminal.id)  # xterm.js 역할
    process.emit("line1\r\n\x1b[6n")
    assert "\x1b[6n" in await next_output(subscription)
    await fx.service.write_user_input(terminal.id, "\x1b[4;3R")
    assert process.written == [b"\x1b[4;3R"]  # 서버는 답하지 않고 클라이언트의 답을 전달한다
    process.emit("X")
    await next_output(subscription)
    assert fx.service.read_output(terminal.id) == "line1\n\n\n  X"

    # 조회가 없을 때 같은 모양의 입력(수정 키와 함께 누른 F3)은 화면 모델을 건드리지 않는다.
    await fx.service.write_user_input(terminal.id, "\x1b[1;2R")
    process.emit("Y")
    await next_output(subscription)
    assert fx.service.read_output(terminal.id) == "line1\n\n\n  XY"


async def test_slow_subscriber_is_dropped_without_affecting_others(
    fx: Fixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 한도는 한 번에 전달되는 출력 조각(약 64KB)보다 커야 읽는 쪽이 살아남는다.
    monkeypatch.setattr(session_module, "SUBSCRIBER_MAX_PENDING_CHARS", 200_000)
    terminal, process = await fx.open()
    slow = fx.service.subscribe(terminal.id)  # 아무도 읽지 않는다
    fast = fx.service.subscribe(terminal.id)
    received = 0
    for _ in range(500):
        process.emit("x" * 1000)
    async with asyncio.timeout(10):
        while received < 500_000:
            received += len(await next_output(fast))
    assert slow.closed and slow.overflowed
    assert await slow.get() is None
    assert not fast.closed


async def test_single_large_read_yields_to_input_before_exit() -> None:
    loop = asyncio.get_running_loop()
    proc = FakeProcess(loop)
    callbacks: list[bytes] = []
    exited = asyncio.Event()

    def receive(data: bytes) -> None:
        if not callbacks:
            loop.call_soon(callbacks.append, b"input")
        callbacks.append(data)

    pump = _output.OutputPump(proc, loop, receive, lambda _: exited.set(), "test-burst")
    data = b"test\r\n" * 20_000
    proc.emit(data)
    proc.finish(0)
    pump.start()
    await asyncio.wait_for(exited.wait(), 5)
    assert callbacks.pop(1) == b"input"
    assert max(map(len, callbacks)) <= _output._PUMP_SLICE
    assert b"".join(callbacks) == data


async def test_large_burst_is_delivered_completely_and_in_order(fx: Fixture) -> None:
    terminal, process = await fx.open()
    subscription = fx.service.subscribe(terminal.id)
    total = 0
    expected = 0
    for index in range(300):
        chunk = f"{index:06d}" + "y" * 9994
        process.emit(chunk)
        expected += len(chunk)
    process.emit("TAIL")
    collected: list[str] = []
    async with asyncio.timeout(30):
        while total < expected + 4:
            data = await next_output(subscription)
            collected.append(data)
            total += len(data)
    joined = "".join(collected)
    assert joined.endswith("TAIL")
    assert [joined[i : i + 6] for i in range(0, expected, 10_000)] == [
        f"{index:06d}" for index in range(300)
    ]


async def test_exit_is_reported_and_session_stays_readable(fx: Fixture) -> None:
    terminal, process = await fx.open()
    subscription = fx.service.subscribe(terminal.id)
    notified = fx.notified
    process.emit("bye\r\n")
    process.finish(3)
    exited = await next_state(subscription, lambda t: t.status == "exited")
    assert exited.exit_code == 3 and exited.controller == "none"
    assert fx.notified == notified + 1
    assert process.closed  # 남은 프로세스 정리와 핸들 해제
    assert fx.service.get(terminal.id).status == "exited"
    assert fx.service.read_output(terminal.id) == "bye"
    for call in (
        fx.service.write_user_input(terminal.id, "x"),
        fx.service.run_command(terminal.id, "echo hi"),
        fx.service.send_agent_input(terminal.id, "y"),
    ):
        with pytest.raises(ConflictError) as raised:
            await call
        assert raised.value.code == "terminal_exited"
    await fx.service.close(terminal.id)
    assert fx.service.list() == []


# ---- 입력 중재 ----


async def test_run_command_returns_output_between_markers(fx: Fixture) -> None:
    terminal, process = await fx.open()
    process.reply = shell_reply("line1\r\nline2", code=4)
    result = await fx.service.run_command(terminal.id, "make test")
    assert result.output == "line1\nline2"
    assert result.exit_code == 4
    assert not (result.timed_out or result.interrupted or result.truncated)
    assert fx.service.get(terminal.id).controller == "none"


async def test_agent_controls_terminal_during_command(fx: Fixture) -> None:
    terminal, process = await fx.open()
    subscription = fx.service.subscribe(terminal.id)
    notified = fx.notified
    task = asyncio.create_task(fx.service.run_command(terminal.id, "sleep 100"))
    state = await next_state(subscription, lambda t: t.controller == "agent")
    assert state.agent_command == "sleep 100"
    assert fx.notified == notified + 1

    with pytest.raises(ConflictError) as raised:
        await fx.service.write_user_input(terminal.id, "ls\r")
    assert raised.value.code == "agent_in_control"
    with pytest.raises(ConflictError) as raised:
        await fx.service.run_command(terminal.id, "echo second")
    assert raised.value.code == "terminal_busy"
    with pytest.raises(ConflictError) as raised:
        await fx.service.send_agent_input(terminal.id, "y\n")
    assert raised.value.code == "terminal_busy"
    # 크기 변경과 터미널 자동 응답(포커스 이벤트)은 막지 않는다.
    fx.service.resize(terminal.id, 80, 24)
    await fx.service.write_user_input(terminal.id, "\x1b[I")

    written = await process.wait_written(SCRIPT)
    assert b"ls\r" not in written and written.endswith(b"\x1b[I")
    nonce = nonce_of(written)
    process.emit(f"__SDS_S_{nonce}__\r\ndone\r\n\r\n__SDS_E_{nonce}_0__\r\n")
    result = await asyncio.wait_for(task, 10)
    assert result.output == "done" and result.exit_code == 0
    released = await next_state(subscription, lambda t: t.controller == "none")
    assert released.agent_command is None


async def test_takeover_interrupts_running_command(fx: Fixture) -> None:
    terminal, process = await fx.open()
    task = asyncio.create_task(fx.service.run_command(terminal.id, "sleep 100"))
    nonce = nonce_of(await process.wait_written(SCRIPT))
    subscription = fx.service.subscribe(terminal.id)
    process.emit(f"__SDS_S_{nonce}__\r\npartial output\r\n")
    await next_output(subscription)

    after = await fx.service.takeover(terminal.id)
    assert after.controller == "user" and after.agent_command is None
    result = await asyncio.wait_for(task, 10)
    assert result.interrupted and not result.timed_out
    assert result.exit_code is None and result.output == "partial output"
    assert process.written[-1] == b"\x03"
    assert fx.service.get(terminal.id).controller == "user"
    # 사용자는 바로 입력할 수 있다.
    await fx.service.write_user_input(terminal.id, "ls\r")


async def test_takeover_without_interrupt_leaves_the_command_running(fx: Fixture) -> None:
    terminal, process = await fx.open()
    task = asyncio.create_task(fx.service.run_command(terminal.id, "sudo make install"))
    await process.wait_written(SCRIPT)
    await fx.service.takeover(terminal.id, interrupt=False)
    result = await asyncio.wait_for(task, 10)
    assert result.interrupted
    assert b"\x03" not in b"".join(process.written)


async def test_takeover_when_idle_only_changes_controller(fx: Fixture) -> None:
    terminal, process = await fx.open()
    assert (await fx.service.takeover(terminal.id)).controller == "user"
    assert process.written == []


# 제어권 회수 뒤에는 그 전에 시작한 에이전트 작업이 아무것도 입력하지 않는다(문서 5.1).
# 에이전트 작업이 기다릴 수 있는 세 곳(Ctrl-C 뒤의 대기, 쓰기 락, 사용자 입력 대기)을 각각 확인한다.


async def test_takeover_while_agent_waits_after_ctrl_c_cancels_the_command(
    fx: Fixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 가짜 셸은 Ctrl-C에 반응하지 않으므로 에이전트는 이 시간만큼 기다리게 된다.
    monkeypatch.setattr(session_module, "INTERRUPT_SETTLE_MAX", 60.0)
    terminal, process = await fx.open()
    subscription = fx.service.subscribe(terminal.id)
    await fx.service.write_user_input(terminal.id, "\x03")
    task = asyncio.create_task(fx.service.run_command(terminal.id, "rm -rf build"))
    await next_state(subscription, lambda t: t.controller == "agent")

    after = await fx.service.takeover(terminal.id)
    assert after.controller == "user"
    # 남은 대기 시간을 채우지 않고 바로 끝난다. 입력하지 않은 명령을 "실행 중 중단"으로
    # 보고하지 않는다(send_agent_input과 같은 오류).
    with pytest.raises(ConflictError) as raised:
        await asyncio.wait_for(task, 10)
    assert raised.value.code == "user_takeover"
    # 에이전트 명령은 입력되지 않았다. 입력한 적이 없으니 중단용 Ctrl-C도 보내지 않는다.
    assert process.written == [b"\x03"]
    assert fx.service.get(terminal.id).controller == "user"

    process.reply = shell_reply("ok")
    assert (await fx.service.run_command(terminal.id, "echo ok")).output == "ok"


async def test_takeover_while_agent_command_waits_for_the_write_lock(fx: Fixture) -> None:
    terminal, process = await fx.open()
    subscription = fx.service.subscribe(terminal.id)
    process.gate = threading.Event()
    # 다른 쓰기(xterm.js의 포커스 응답)가 PTY에서 막혀 쓰기 락을 쥐고 있다.
    blocked = asyncio.create_task(fx.service.write_user_input(terminal.id, "\x1b[I"))
    task = asyncio.create_task(fx.service.run_command(terminal.id, "rm -rf build"))
    await next_state(subscription, lambda t: t.controller == "agent")
    takeover = asyncio.create_task(fx.service.takeover(terminal.id))
    await next_state(subscription, lambda t: t.controller == "user")
    assert process.written == []

    process.gate.set()
    await asyncio.wait_for(asyncio.gather(blocked, takeover), 10)
    with pytest.raises(ConflictError) as raised:
        await asyncio.wait_for(task, 10)
    assert raised.value.code == "user_takeover"
    # 에이전트 명령 줄은 쓰이지 않았다. 쓰기 시작하지 않았으니 중단용 Ctrl-C도 없다.
    assert process.written == [b"\x1b[I"]
    assert fx.service.get(terminal.id).controller == "user"


async def test_shell_exit_before_the_agent_command_was_typed(
    fx: Fixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Ctrl-C 뒤의 대기 중에 셸이 끝났다. 입력하지 못한 명령은 결과가 아니라 오류로 알린다.
    monkeypatch.setattr(session_module, "INTERRUPT_SETTLE_MAX", 60.0)
    terminal, process = await fx.open()
    subscription = fx.service.subscribe(terminal.id)
    await fx.service.write_user_input(terminal.id, "\x03")
    task = asyncio.create_task(fx.service.run_command(terminal.id, "rm -rf build"))
    await next_state(subscription, lambda t: t.controller == "agent")
    process.finish(0)
    with pytest.raises(ConflictError) as raised:
        await asyncio.wait_for(task, 10)
    assert raised.value.code == "terminal_exited"
    assert process.written == [b"\x03"]
    assert fx.service.get(terminal.id).controller == "none"


async def test_takeover_revokes_agent_write_waiting_for_the_pty(fx: Fixture) -> None:
    terminal, process = await fx.open()
    process.gate = threading.Event()
    task = asyncio.create_task(fx.service.run_command(terminal.id, "make all"))
    await asyncio.sleep(0)  # The worker is waiting for the PTY before writing any bytes.
    await fx.service.takeover(terminal.id)
    user = asyncio.create_task(fx.service.write_user_input(terminal.id, "user\r"))
    process.gate.set()
    with pytest.raises(ConflictError, match="제어권"):
        await asyncio.wait_for(task, 10)
    await asyncio.wait_for(user, 10)
    assert process.written == [b"user\r"]


async def test_command_cancelled_before_it_was_typed_does_not_block_the_terminal(
    fx: Fixture,
) -> None:
    terminal, process = await fx.open()
    subscription = fx.service.subscribe(terminal.id)
    process.gate = threading.Event()
    blocked = asyncio.create_task(fx.service.write_user_input(terminal.id, "\x1b[I"))
    task = asyncio.create_task(fx.service.run_command(terminal.id, "make all"))
    await next_state(subscription, lambda t: t.controller == "agent")  # 쓰기 락을 기다린다
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    process.gate.set()
    await asyncio.wait_for(blocked, 10)
    assert process.written == [b"\x1b[I"]
    assert fx.service.get(terminal.id).controller == "none"

    # 입력하지 않은 명령은 "아직 실행 중"으로 남지 않는다.
    process.reply = shell_reply("ok")
    assert (await fx.service.run_command(terminal.id, "echo ok")).output == "ok"


async def test_takeover_while_agent_input_waits_for_the_write_lock(fx: Fixture) -> None:
    terminal, process = await fx.open()
    subscription = fx.service.subscribe(terminal.id)
    process.gate = threading.Event()
    blocked = asyncio.create_task(fx.service.write_user_input(terminal.id, "\x1b[I"))
    task = asyncio.create_task(fx.service.send_agent_input(terminal.id, "y\n"))
    await next_state(subscription, lambda t: t.controller == "agent")
    await fx.service.takeover(terminal.id)

    process.gate.set()
    await asyncio.wait_for(blocked, 10)
    with pytest.raises(ConflictError) as raised:
        await asyncio.wait_for(task, 10)
    assert raised.value.code == "user_takeover"
    assert process.written == [b"\x1b[I"]
    assert fx.service.get(terminal.id).controller == "user"


@pytest.mark.parametrize("operation", ["run_command", "send_agent_input"])
async def test_takeover_while_agent_waits_for_the_user_to_finish_typing(
    fx: Fixture, operation: str
) -> None:
    terminal, process = await fx.open()
    await fx.service.write_user_input(terminal.id, "git comm")
    task: asyncio.Task[Any]
    if operation == "run_command":
        task = asyncio.create_task(fx.service.run_command(terminal.id, "rm -rf build"))
    else:
        task = asyncio.create_task(fx.service.send_agent_input(terminal.id, "y\n"))
    await asyncio.sleep(0)  # 에이전트가 대기에 들어간다
    await fx.service.takeover(terminal.id)
    with pytest.raises(ConflictError) as raised:
        await asyncio.wait_for(task, 10)
    assert raised.value.code == "user_takeover"
    assert process.written == [b"git comm"]
    assert fx.service.get(terminal.id).controller == "user"


async def test_user_input_marks_user_as_controller(fx: Fixture) -> None:
    terminal, process = await fx.open()
    notified = fx.notified
    await fx.service.write_user_input(terminal.id, "l")
    await fx.service.write_user_input(terminal.id, "s\r")
    assert process.written == [b"l", b"s\r"]
    assert fx.service.get(terminal.id).controller == "user"
    assert fx.notified == notified + 1  # 글자마다 알리지 않는다


async def test_agent_fails_when_user_keeps_typing(
    fx: Fixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(session_module, "AGENT_WAIT_FOR_USER", 0.3)
    terminal, process = await fx.open()
    await fx.service.write_user_input(terminal.id, "git comm")
    with pytest.raises(ConflictError) as raised:
        await fx.service.run_command(terminal.id, "echo agent")
    assert raised.value.code == "user_typing"
    assert process.written == [b"git comm"]
    assert fx.service.get(terminal.id).controller == "user"
    with pytest.raises(ConflictError) as raised:
        await fx.service.send_agent_input(terminal.id, "y\n")
    assert raised.value.code == "user_typing"


async def test_agent_proceeds_once_user_finishes_the_line(fx: Fixture) -> None:
    terminal, process = await fx.open()
    process.reply = shell_reply("agent ran")
    await fx.service.write_user_input(terminal.id, "git status")
    task = asyncio.create_task(fx.service.run_command(terminal.id, "echo agent"))
    await asyncio.sleep(0)  # 에이전트가 대기에 들어간다
    assert fx.service.get(terminal.id).controller == "user"
    await fx.service.write_user_input(terminal.id, "\r")
    result = await asyncio.wait_for(task, 10)
    assert result.output == "agent ran"
    joined = b"".join(process.written)
    # 사용자가 끝낸 줄 뒤에 에이전트 명령이 온다. 줄 지우기 키는 보내지 않는다.
    assert joined.startswith(b"git status\r printf")


@pytest.mark.parametrize(
    ("family", "clear"),
    [("posix", b"\x05\x15"), ("powershell", b"\x1b[1;5F\x1b[1;5H"), ("cmd", b"\x1b[1;5F\x1b[1;5H")],
)
async def test_stale_partial_line_is_cleared_before_agent_command(
    fx: Fixture, monkeypatch: pytest.MonkeyPatch, family: ShellFamily, clear: bytes
) -> None:
    monkeypatch.setattr(session_module, "USER_TYPING_WINDOW", 0.05)
    terminal, process = await fx.open(family)
    process.reply = shell_reply()
    await fx.service.write_user_input(terminal.id, "rm -rf ")
    await asyncio.sleep(0.1)  # 입력 중으로 보는 시간이 지난다
    await fx.service.run_command(terminal.id, "echo agent")
    assert process.written[1].startswith(clear)
    # 다음 명령에는 지울 것이 없다.
    await fx.service.run_command(terminal.id, "echo again")
    assert not process.written[2].startswith(clear)


async def test_timeout_releases_control_but_blocks_next_command_until_done(fx: Fixture) -> None:
    terminal, process = await fx.open()
    subscription = fx.service.subscribe(terminal.id)
    task = asyncio.create_task(fx.service.run_command(terminal.id, "slow", timeout=0.3))
    nonce = nonce_of(await process.wait_written(SCRIPT))
    process.emit(f"__SDS_S_{nonce}__\r\nworking...\r\n")
    result = await asyncio.wait_for(task, 10)
    assert result.timed_out and not result.interrupted
    assert result.exit_code is None and result.output == "working..."
    assert fx.service.get(terminal.id).controller == "none"

    with pytest.raises(ConflictError) as raised:
        await fx.service.run_command(terminal.id, "echo next")
    assert raised.value.code == "terminal_busy"
    # 에이전트는 실행 중인 프로그램에 입력을 보낼 수 있다.
    await fx.service.send_agent_input(terminal.id, "y\n")
    assert process.written[-1] == b"y\r"

    # 이전 명령이 끝나면(END 표식) 다시 실행할 수 있다.
    process.emit(f"\r\n__SDS_E_{nonce}_0__\r\n$ ")
    async with asyncio.timeout(10):
        while f"__SDS_E_{nonce}_0__" not in fx.service.read_output(terminal.id):
            await subscription.get()
    process.reply = shell_reply("next ran")
    assert (await fx.service.run_command(terminal.id, "echo next")).output == "next ran"


@pytest.mark.parametrize("unblock", ["agent_ctrl_c", "user_input", "takeover"])
async def test_lingering_command_is_forgotten_when_someone_intervenes(
    fx: Fixture, unblock: str
) -> None:
    terminal, process = await fx.open()
    result = await fx.service.run_command(terminal.id, "slow", timeout=0.2)
    assert result.timed_out
    if unblock == "agent_ctrl_c":
        await fx.service.send_agent_input(terminal.id, "\x03")
    elif unblock == "user_input":
        await fx.service.write_user_input(terminal.id, "\x03")
    else:
        await fx.service.takeover(terminal.id)
        assert process.written[-1] == b"\x03"
    process.reply = shell_reply("ok")
    assert (await fx.service.run_command(terminal.id, "echo ok")).output == "ok"


async def test_agent_ctrl_c_that_was_not_sent_keeps_the_previous_command_guard(
    fx: Fixture,
) -> None:
    terminal, process = await fx.open()
    assert (await fx.service.run_command(terminal.id, "slow", timeout=0.2)).timed_out
    process.gate = threading.Event()
    answering = asyncio.create_task(fx.service.send_agent_input(terminal.id, "y\n"))
    await asyncio.sleep(0)  # 첫 입력이 PTY 쓰기에서 막힌다
    with pytest.raises(ConflictError) as raised:
        await fx.service.send_agent_input(terminal.id, "\x03")
    assert raised.value.code == "terminal_busy"
    process.gate.set()
    await asyncio.wait_for(answering, 10)

    # Ctrl-C는 가지 않았다. 이전 명령이 아직 도는 것으로 보고 새 명령을 막아야 한다.
    assert b"\x03" not in b"".join(process.written)
    with pytest.raises(ConflictError) as raised:
        await fx.service.run_command(terminal.id, "echo next")
    assert raised.value.code == "terminal_busy"

    await fx.service.send_agent_input(terminal.id, "\x03")
    process.reply = shell_reply("ok")
    assert (await fx.service.run_command(terminal.id, "echo ok")).output == "ok"


async def test_cancelled_command_is_treated_as_still_running(fx: Fixture) -> None:
    terminal, process = await fx.open()
    task = asyncio.create_task(fx.service.run_command(terminal.id, "slow"))
    await process.wait_written(SCRIPT)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert fx.service.get(terminal.id).controller == "none"
    with pytest.raises(ConflictError) as raised:
        await fx.service.run_command(terminal.id, "echo next")
    assert raised.value.code == "terminal_busy"


async def test_session_exit_during_command(fx: Fixture) -> None:
    terminal, process = await fx.open()
    task = asyncio.create_task(fx.service.run_command(terminal.id, "exit 5"))
    nonce = nonce_of(await process.wait_written(SCRIPT))
    process.emit(f"__SDS_S_{nonce}__\r\nlogout\r\n")
    process.finish(5)
    result = await asyncio.wait_for(task, 10)
    assert result.exit_code is None and result.output == "logout"
    assert not (result.timed_out or result.interrupted)
    after = fx.service.get(terminal.id)
    assert (after.status, after.exit_code, after.controller) == ("exited", 5, "none")


@pytest.mark.parametrize("exits", [True, False])
async def test_end_marker_without_exit_code(
    fx: Fixture, monkeypatch: pytest.MonkeyPatch, exits: bool
) -> None:
    # PowerShell의 `exit`는 END 표식(코드 자리에 x)을 찍은 뒤에 셸을 끝낸다.
    monkeypatch.setattr(session_module, "EXIT_AFTER_END_WAIT", 5.0 if exits else 0.2)
    terminal, process = await fx.open("powershell")
    task = asyncio.create_task(fx.service.run_command(terminal.id, "exit 5" if exits else "break"))
    nonce = nonce_of(await process.wait_written(SCRIPT))
    process.emit(f"__SDS_S_{nonce}__\r\n\r\n__SDS_E_{nonce}_x__\r\n")
    if exits:
        await asyncio.sleep(0.05)
        assert not task.done()  # 셸이 끝나는지 지켜보는 중
        process.finish(5)
    result = await asyncio.wait_for(task, 10)
    assert result.exit_code == (None if exits else 1)
    assert not (result.timed_out or result.interrupted)
    assert fx.service.get(terminal.id).status == ("exited" if exits else "running")


async def test_resize_during_command_does_not_leak_the_start_marker(fx: Fixture) -> None:
    terminal, process = await fx.open()
    task = asyncio.create_task(fx.service.run_command(terminal.id, "slow"))
    nonce = nonce_of(await process.wait_written(SCRIPT))
    subscription = fx.service.subscribe(terminal.id)
    # 120칸을 넘는 줄이 화면에 있으면 폭을 바꿀 때 줄이 다시 나뉘어 줄 번호가 달라진다.
    process.emit(f"$ {'x' * 150}\r\n__SDS_S_{nonce}__\r\npartial\r\n")
    await next_output(subscription)
    fx.service.resize(terminal.id, 200, 30)
    process.emit(f"rest\r\n\r\n__SDS_E_{nonce}_0__\r\n")
    result = await asyncio.wait_for(task, 10)
    assert (result.output, result.exit_code) == ("partial\nrest", 0)


async def test_markers_drawn_above_the_cursor_are_found(fx: Fixture) -> None:
    terminal, process = await fx.open()
    subscription = fx.service.subscribe(terminal.id)
    process.emit("a\r\nb\r\nc\r\nd\r\n$ ")
    await next_output(subscription)

    def reply(data: bytes) -> bytes | None:
        if _NONCE.search(data) is None:
            return None
        nonce = nonce_of(data)
        # ConPTY가 커서를 화면 위쪽으로 옮겨 그리는 경우(크기 변경 뒤 커서 위치가 어긋났을 때)
        return f"\x1b[2;1H\x1b[J__SDS_S_{nonce}__\r\nup\r\n\r\n__SDS_E_{nonce}_0__\r\n".encode()

    process.reply = reply
    result = await fx.service.run_command(terminal.id, "echo up")
    assert (result.output, result.exit_code) == ("up", 0)


async def test_closing_terminal_ends_running_command(fx: Fixture) -> None:
    terminal, process = await fx.open()
    task = asyncio.create_task(fx.service.run_command(terminal.id, "slow"))
    await process.wait_written(SCRIPT)
    await fx.service.close(terminal.id)
    result = await asyncio.wait_for(task, 10)
    assert result.exit_code is None


async def test_echoed_command_is_not_mistaken_for_markers(fx: Fixture) -> None:
    terminal, process = await fx.open()

    def reply(data: bytes) -> bytes | None:
        if _NONCE.search(data) is None:
            return None
        nonce = nonce_of(data)
        # 되울림을 두 번 보낸다(tty echo + readline 다시 그리기). 표식의 틀만 들어 있다.
        echoed = data.decode().replace("\r", "\r\n")
        return (
            f"$ {echoed}$ {echoed}__SDS_S_{nonce}__\r\nreal\r\n\r\n__SDS_E_{nonce}_7__\r\n".encode()
        )

    process.reply = reply
    result = await fx.service.run_command(terminal.id, "echo real")
    assert result.output == "real" and result.exit_code == 7


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        # 커서 홈 + 끝까지 지우기(tmux·screen의 clear) 뒤에 출력이 이어진다.
        ("old1\r\nold2\r\n\x1b[H\x1b[Jdone", "old1\nold2\ndone"),
        ("\x1b[H\x1b[2Jdone", "done"),
        # 지우지 않고 화면 위에서부터 다시 그린다. END가 START보다 위 줄에 찍힌다.
        ("old1\r\nold2\r\nold3\r\nold4\r\n\x1b[Hnew1\x1b[K\r\nnew2\x1b[K", "new1\nnew2"),
    ],
    ids=["home-erase-below", "erase-all", "home-redraw"],
)
async def test_command_that_clears_or_redraws_the_screen_still_ends(
    fx: Fixture, body: str, expected: str
) -> None:
    terminal, process = await fx.open()

    def reply(data: bytes) -> bytes | None:
        if _NONCE.search(data) is None:
            return None
        nonce = nonce_of(data)
        start, end = f"__SDS_S_{nonce}__", f"__SDS_E_{nonce}_0__"
        return f"$ typed\r\n{start}\r\n{body}\r\n\x1b[K\r\n{end}\r\n$ ".encode()

    process.reply = reply
    result = await fx.service.run_command(terminal.id, "clear; echo done", timeout=5)
    assert not result.timed_out and result.exit_code == 0
    assert result.output == expected


async def test_output_without_start_marker_is_returned_for_diagnosis(fx: Fixture) -> None:
    terminal, process = await fx.open()
    process.reply = lambda data: b"Password: " if _NONCE.search(data) else None
    result = await fx.service.run_command(terminal.id, "echo hi", timeout=0.3)
    assert result.timed_out and "Password:" in result.output


async def test_blank_lines_are_trimmed_only_at_command_output_edges(fx: Fixture) -> None:
    terminal, process = await fx.open()
    process.reply = shell_reply("\r\n" * 10_000 + "  first\r\n\r\n  last\r\n  \r\n")
    result = await fx.service.run_command(terminal.id, "echo")
    assert result.output == "  first\n\n  last"
    assert not result.truncated


async def test_long_output_keeps_head_and_tail(
    fx: Fixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(session_module, "MAX_OUTPUT_CHARS", 2000)
    terminal, process = await fx.open()
    body = "\r\n".join(f"row {index:04d}" for index in range(1000))
    process.reply = shell_reply(body)
    result = await fx.service.run_command(terminal.id, "seq")
    assert result.truncated and result.exit_code == 0
    assert result.output.startswith("row 0000\nrow 0001")
    assert result.output.endswith("row 0998\nrow 0999")
    assert "생략" in result.output
    assert len(result.output) < 2200


async def test_output_beyond_history_keeps_head_and_tail(fx: Fixture) -> None:
    terminal, process = await fx.open()
    body = "\r\n".join(f"row {index:05d}" for index in range(30_000))
    process.reply = shell_reply(body)
    result = await fx.service.run_command(terminal.id, "seq", timeout=60)
    assert result.truncated and result.exit_code == 0
    assert result.output.startswith("row 00000\nrow 00001")
    assert result.output.endswith("row 29998\nrow 29999")


async def test_enormous_single_line_output_does_not_stall_the_loop(fx: Fixture) -> None:
    terminal, process = await fx.open()
    process.reply = shell_reply("x" * 3_000_000)  # 줄바꿈 없는 3MB(화면 3만 행)
    started = time.perf_counter()
    result = await fx.service.run_command(terminal.id, "cat blob", timeout=60)
    assert time.perf_counter() - started < 20.0
    assert result.exit_code == 0 and result.truncated
    assert result.output.startswith("xxx") and result.output.endswith("xxx")


async def test_hostile_escape_sequences_do_not_break_the_session(fx: Fixture) -> None:
    terminal, process = await fx.open()
    subscription = fx.service.subscribe(terminal.id)
    huge = "9" * 5000
    process.emit(f"before\r\n\x1b[999999999L\x1b[999999999@\x1b[{huge}L\x1b[{huge};{huge}H")
    process.emit("\x1b[2J\x1b[1;1Hafter")
    async with asyncio.timeout(10):
        while "after" not in fx.service.read_output(terminal.id):
            await subscription.get()
    assert fx.service.read_output(terminal.id).splitlines()[0] == "before"
    # 클라이언트가 보낸 커서 위치 응답의 숫자도 그대로 믿지 않는다.
    process.emit("\x1b[6n")
    await next_output(subscription)
    await fx.service.write_user_input(terminal.id, f"\x1b[{huge};{huge}R")
    await fx.service.write_user_input(terminal.id, "\x1b[9999;9999R")
    process.emit("!")
    await next_output(subscription)
    assert "!" in fx.service.read_output(terminal.id)


async def test_invalid_commands_do_not_take_control(fx: Fixture) -> None:
    terminal, process = await fx.open("cmd")
    notified = fx.notified
    for command in ("", "echo a\necho b", "echo\tx"):
        with pytest.raises(InvalidRequestError):
            await fx.service.run_command(terminal.id, command)
    with pytest.raises(InvalidRequestError):
        await fx.service.run_command(terminal.id, "echo hi", timeout=0)
    with pytest.raises(InvalidRequestError):
        await fx.service.send_agent_input(terminal.id, "")
    assert process.written == [] and fx.notified == notified


async def test_errors_are_studio_errors(fx: Fixture) -> None:
    for call in (
        fx.service.run_command("nope", "echo"),
        fx.service.write_user_input("nope", "x"),
        fx.service.takeover("nope"),
        fx.service.send_agent_input("nope", "x"),
    ):
        with pytest.raises(StudioError) as raised:
            await call
        assert raised.value.status == 404
    with pytest.raises(NotFoundError):
        fx.service.subscribe("nope")


# ---- 쓰기 직전 확인 (테스트 SSD 지정) ----


async def _designated(fx: Fixture) -> tuple[Terminal, FakeProcess, int]:
    terminal, process = await fx.open()
    fx.service.set_test_devices(terminal.id, ["/dev/sdb"])
    return terminal, process, fx.service.agent_state(terminal.id).version


@pytest.mark.parametrize("kind", ["run", "input"])
async def test_designation_cleared_while_output_floods_stops_unwritten_input(
    fx: Fixture, kind: str
) -> None:
    """출력이 많아 PTY가 쓰기 가능해지기를 기다리는 사이에 지정이 지워지면 남은 조각을 쓰지 않는다.

    지정 변경과 조각 쓰기가 같은 lock 안에서 일어나므로, 지운 뒤에는 한 조각도 더 들어가지 않는다.
    이미 쓴 앞부분은 끝의 Enter 전이라 Ctrl-C로 버린다.
    """
    terminal, process, version = await _designated(fx)
    process.chunk = 8

    def guard(state: session_module.AgentState) -> bool:
        return state.version == version

    task: asyncio.Task[Any]
    if kind == "run":
        task = asyncio.create_task(fx.service.run_command(terminal.id, "make all", guard=guard))
    else:
        task = asyncio.create_task(
            fx.service.send_agent_input(terminal.id, "y and some more text\r", guard=guard)
        )
    await asyncio.to_thread(process.paused.wait, 10)  # 첫 조각을 쓰고 다음 쓰기를 기다린다
    process.emit("flood " * 20_000)  # 실기 프로그램이 출력을 쏟는 중
    assert fx.service.clear_test_devices(terminal.id, "container_hop")
    process.writable.set()

    with pytest.raises(ConflictError) as raised:
        await asyncio.wait_for(task, 10)
    assert raised.value.code == "approval_stale"
    assert len(process.pieces) == 2 and len(process.pieces[0]) == 8
    assert process.pieces[1] == b"\x03"  # 쓰다 멈춘 줄을 버린다
    assert process.written == [b"\x03"]  # 끝까지 써진 입력은 Ctrl-C뿐이다
    assert b"\r" not in process.pieces[0]
    after = fx.service.get(terminal.id)
    assert after.controller == "none" and after.agent_command is None
    assert fx.service.agent_state(terminal.id).prompt_unknown


async def test_guard_that_stays_true_writes_every_piece(fx: Fixture) -> None:
    terminal, process, version = await _designated(fx)
    process.chunk = 8
    process.reply = shell_reply("built")
    checks: list[int] = []

    def guard(state: session_module.AgentState) -> bool:
        checks.append(state.version)
        return state.version == version

    task = asyncio.create_task(
        fx.service.run_command(terminal.id, "make all", timeout=10, guard=guard)
    )
    while not task.done():
        await asyncio.to_thread(process.paused.wait, 0.05)
        process.paused.clear()
        process.writable.set()
    result = await task
    assert (result.output, result.exit_code) == ("built", 0)
    pieces = len(process.pieces)
    assert pieces > 2 and b"".join(process.pieces) == process.written[0]
    # 락 안에서 한 번, 조각마다 한 번씩 확인한다.
    assert len(checks) == pieces + 1
    assert not fx.service.agent_state(terminal.id).prompt_unknown


async def test_guard_false_before_writing_types_nothing(fx: Fixture) -> None:
    terminal, process, _ = await _designated(fx)
    with pytest.raises(ConflictError) as raised:
        await fx.service.run_command(terminal.id, "make all", guard=lambda state: False)
    assert raised.value.code == "approval_stale"
    assert process.pieces == [] and process.written == []
    assert not fx.service.agent_state(terminal.id).prompt_unknown


# ---- 산출물 터미널 (docs 9.3) ----


async def test_artifact_terminal_runs_one_command_and_reports_its_exit_code(fx: Fixture) -> None:
    terminal = await fx.service.create(
        ENVIRONMENT.id,
        workspace_id="ws1",
        cwd="/work",
        title="smoke",
        command="make test",
        artifact_id="a1",
    )
    process = fx.processes[-1]
    assert terminal.cwd == "/work"
    assert fx.specs[-1].argv == ["fake", "-c", "make test"]
    assert fx.specs[-1].cwd == str(await asyncio.to_thread(Path("/work").resolve))
    assert terminal.artifact_id == "a1" and terminal.command == "make test"
    assert terminal.title == "smoke" and terminal.status == "running"
    subscription = fx.service.subscribe(terminal.id)
    try:
        # 사용자 키 입력은 실행 중인 프로그램으로 간다.
        await fx.service.write_user_input(terminal.id, "y\r")
        await process.wait_written(b"y\r")
        process.emit("done\r\n")
        process.finish(3)
        exited = await next_state(subscription, lambda t: t.status == "exited")
    finally:
        subscription.close()
    assert exited.exit_code == 3 and exited.artifact_id == "a1"
    assert "done" in fx.service.read_output(terminal.id)


async def test_artifact_terminal_is_not_a_shell(fx: Fixture) -> None:
    terminal = await fx.service.create(
        ENVIRONMENT.id, command="tool", artifact_id="a1", title="tool"
    )
    process = fx.processes[-1]
    with pytest.raises(ConflictError) as raised:
        await fx.service.run_command(terminal.id, "echo hi", timeout=5)
    assert raised.value.code == "not_shell_terminal"
    with pytest.raises(ConflictError) as raised:
        fx.service.set_test_devices(terminal.id, ["/dev/sdb"], expected_version=0)
    assert raised.value.code == "not_shell_terminal"
    assert process.written == []
    # 셸 프롬프트를 확인할 길이 없으므로 테스트 SSD 지정 조건(프롬프트 확인)이 생기지 않는다.
    assert fx.service.agent_state(terminal.id).prompt_unknown
    # 실행 중인 프로그램의 프롬프트에 답하는 에이전트 입력은 된다.
    await fx.service.send_agent_input(terminal.id, "y\r")
    await process.wait_written(b"y\r")
    shell = await fx.service.create(ENVIRONMENT.id)
    assert shell.artifact_id is None and shell.command is None


async def test_scoped_osc_tracks_user_without_restoring_permission(fx: Fixture) -> None:
    fx.integrate = True
    terminal, process = await fx.open()
    scope = fx.specs[-1].argv[1]
    subscription = fx.service.subscribe(terminal.id)
    await fx.service.write_user_input(terminal.id, "false\r")
    process.emit(osc("D;5", scope, "p1"))  # D without C is ignored.
    process.emit(osc("C", scope, "p1", "\x1b"))
    await next_output(subscription)
    process.emit("\\")  # ST split after ESC.
    started = await next_state(subscription, lambda t: t.shell_command is not None)
    assert started.shell_command and started.shell_command.source == "user"
    assert started.shell_command.status == "running"
    process.emit(osc("D;12", "fedcba9876543210", "p1"))
    process.emit(osc("D;7", scope, "p1") + osc("A", scope, "p2"))
    done = await next_state(
        subscription, lambda t: bool(t.shell_command and t.shell_command.exit_code)
    )
    assert done.shell_command and done.shell_command.exit_code == 7
    assert fx.service.agent_state(terminal.id).environment_unknown
    assert fx.service.agent_state(terminal.id).prompt_unknown
    assert done.controller == "user"
    subscription.close()


async def test_persistent_artifact_requires_prompt_and_preserves_isolation(fx: Fixture) -> None:
    fx.integrate = True
    shell, _ = await fx.open()
    fx.service.set_test_devices(shell.id, ["/dev/sdb"])
    other = await fx.service.create(
        ENVIRONMENT.id, workspace_id="other", command="tool", artifact_id="a1"
    )
    terminal = await fx.service.create(
        ENVIRONMENT.id, workspace_id="first", command="tool", artifact_id="a1"
    )
    process = fx.processes[-1]
    scope = fx.specs[-1].argv[1]
    subscription = fx.service.subscribe(terminal.id)
    first = nonce_of(await process.wait_written(SCRIPT))
    process.emit(osc("D;42", scope, first) + osc("A", scope, "p1"))
    with pytest.raises(ConflictError) as busy:
        fx.service.rerun_artifact(terminal.id)
    assert busy.value.code == "terminal_busy"
    process.emit(osc("C", scope, first) + "first output\r\n" + osc("D;0", scope, first))
    done = await next_state(
        subscription, lambda t: bool(t.artifact_run and t.artifact_run.status == "completed")
    )
    assert done.artifact_run and done.artifact_run.exit_code == 0
    assert not done.artifact_ready
    with pytest.raises(ConflictError, match="아직"):
        fx.service.rerun_artifact(terminal.id)
    process.emit(osc("A", scope, "p2"))
    await next_state(subscription, lambda t: t.artifact_ready)

    rerun = fx.service.rerun_artifact(terminal.id)
    assert rerun.id == terminal.id and rerun.workspace_id == "first" and rerun.status == "running"
    assert rerun.artifact_run and rerun.artifact_run.id != first
    second = rerun.artifact_run.id
    with pytest.raises(ConflictError, match="아직"):
        fx.service.rerun_artifact(terminal.id)
    with pytest.raises(ConflictError) as agent_input:
        await fx.service.send_agent_input(terminal.id, "anything\r")
    assert agent_input.value.code == "not_shell_terminal"
    await process.wait_written(second.encode())
    # Old C/D events and a D with no C cannot take the place of the current sentinel.
    process.emit(osc("C", scope, first) + osc("D;99", scope, first) + osc("D;42", scope, second))
    process.emit(
        f"__SDS_S_{second}__\r\nsecond output\r\n__SDS_E_{second}_7__\r\n" + osc("A", scope, "p3")
    )
    done = await next_state(
        subscription,
        lambda t: t.artifact_ready and bool(t.artifact_run and t.artifact_run.id == second),
    )
    assert done.artifact_run and done.artifact_run.exit_code == 7
    assert "first output" in fx.service.read_output(terminal.id)
    assert "second output" in fx.service.read_output(terminal.id)
    assert len(fx.processes) == 3
    assert fx.service.get(other.id).artifact_run == other.artifact_run
    assert fx.service.get(other.id).workspace_id == "other"
    assert fx.service.get(shell.id).test_devices == ["/dev/sdb"]
    assert done.test_devices == []
    subscription.close()


async def test_artifact_timeout_late_markers_ctrl_c_and_shell_exit(
    fx: Fixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fx.integrate = True
    monkeypatch.setattr(session_module, "ARTIFACT_TIMEOUT", 0.15)
    terminal = await fx.service.create(ENVIRONMENT.id, command="tool", artifact_id="a1")
    process = fx.processes[-1]
    scope = fx.specs[-1].argv[1]
    subscription = fx.service.subscribe(terminal.id)
    nonce = nonce_of(await process.wait_written(SCRIPT))
    timeout = await next_state(
        subscription, lambda t: bool(t.artifact_run and t.artifact_run.status == "timed_out")
    )
    assert not timeout.artifact_ready
    process.emit(osc("C", scope, nonce) + osc("D;0", scope, nonce) + osc("A", scope, "p2"))
    late = await next_state(subscription, lambda t: t.artifact_ready)
    assert late.artifact_run == timeout.artifact_run

    monkeypatch.setattr(session_module, "ARTIFACT_TIMEOUT", 10)
    cancelled = fx.service.rerun_artifact(terminal.id)
    assert cancelled.artifact_run
    await process.wait_written(cancelled.artifact_run.id.encode())
    await fx.service.write_user_input(terminal.id, "\x03")
    await process.wait_written(b"\x03")
    with pytest.raises(ConflictError, match="아직"):
        fx.service.rerun_artifact(terminal.id)
    process.emit(osc("A", scope, "p3"))  # An interrupted shell can omit D altogether.
    ready = await next_state(subscription, lambda t: t.artifact_ready)
    assert ready.artifact_run and ready.artifact_run.status == "cancelled"

    last = fx.service.rerun_artifact(terminal.id)
    assert last.artifact_run
    await process.wait_written(last.artifact_run.id.encode())
    process.finish(5)
    exited = await next_state(
        subscription, lambda t: bool(t.artifact_run and t.artifact_run.status == "shell_exited")
    )
    assert (
        exited.status == "exited" and exited.exit_code == 5 and exited.artifact_rerun == "new_tab"
    )
    subscription.close()


async def test_failed_osc_initialization_falls_back_before_dispatch(
    fx: Fixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fx.integrate = True
    fx.prompt_on_launch = False
    monkeypatch.setattr(session_module, "INTEGRATION_WAIT", 0.05)
    terminal, process = await fx.open()
    assert fx.processes[0].closed and not fx.processes[0].written
    process.reply = shell_reply("fallback", code=8)
    result = await fx.service.run_command(terminal.id, "fallback")
    assert (result.output, result.exit_code) == ("fallback", 8)
    artifact = await fx.service.create(ENVIRONMENT.id, command="tool", artifact_id="a1")
    assert fx.processes[-2].closed and not fx.processes[-2].written
    assert fx.specs[-1].argv == ["fake", "-c", "tool"]
    assert artifact.artifact_rerun == "new_tab" and not artifact.artifact_ready


async def test_shared_late_osc_cannot_end_the_next_command(fx: Fixture) -> None:
    fx.integrate = True
    terminal, process = await fx.open()
    scope = fx.specs[-1].argv[1]
    previous = asyncio.create_task(fx.service.run_command(terminal.id, "first", timeout=0.1))
    first = nonce_of(await process.wait_written(SCRIPT))
    result = await asyncio.wait_for(previous, 2)
    assert result.timed_out and result.exit_code is None

    process.emit(osc("C", scope, first) + osc("D;9", scope, first))
    with pytest.raises(ConflictError) as busy:
        await fx.service.run_command(terminal.id, "second")
    assert busy.value.code == "terminal_busy"
    process.emit(osc("A", scope, "p2") + "returned\r\n")
    sub = fx.service.subscribe(terminal.id)
    try:
        while "returned" not in fx.service.read_output(terminal.id):
            await next_output(sub)
    finally:
        sub.close()
    assert fx.service.agent_state(terminal.id).prompt_unknown
    recorded = fx.service.get(terminal.id).shell_command
    assert recorded is not None and recorded.status == "timed_out" and recorded.exit_code is None

    def reply(data: bytes) -> bytes:
        second = nonce_of(data)
        return (
            osc("C", scope, first)
            + osc("D;9", scope, first)
            + osc("C", scope, second)
            + "current\r\n"
            + osc("D;3", scope, second)
            + osc("A", scope, "p3")
        ).encode()

    process.reply = reply
    second = await fx.service.run_command(terminal.id, "second", timeout=2)
    assert (second.output, second.exit_code, second.timed_out) == ("current", 3, False)
    with pytest.raises(InvalidRequestError):
        await fx.service.create(ENVIRONMENT.id, command="tool")  # artifact_id 없이


async def test_closing_a_running_artifact_terminal_ends_the_process(fx: Fixture) -> None:
    terminal = await fx.service.create(ENVIRONMENT.id, command="sleep 99", artifact_id="a1")
    process = fx.processes[-1]
    await fx.service.close(terminal.id)
    assert process.closed
    with pytest.raises(NotFoundError):
        fx.service.get(terminal.id)


@pytest.mark.parametrize(
    "prompt", ["[sudo] password for tester: ", "[sudo] tester의 암호: ", "Password: "]
)
async def test_sudo_yields_input_before_timeout_and_tracks_retries(
    fx: Fixture, prompt: str
) -> None:
    terminal, process = await fx.open()
    tid = terminal.id
    service = fx.service
    sub = service.subscribe(tid)
    task = asyncio.create_task(service.run_command(tid, "sudo apt install -y fio", timeout=600))
    nonce = nonce_of(await process.wait_written(SCRIPT))
    process.emit(f"__SDS_S_{nonce}__\r\n\x1b[33m" + prompt[:5])
    process.emit(prompt[5:] + "\x1b[0m")
    result = await asyncio.wait_for(task, 2)
    assert result.needs_user_input and not result.timed_out and not result.interrupted
    assert result.exit_code is None and not result.output
    assert service.get(tid).sudo_prompt and service.get(tid).controller == "user"
    assert b"\x03" not in b"".join(process.written)
    with pytest.raises(ConflictError) as err:
        await service.send_agent_input(tid, "answer\r")
    assert err.value.code == "sudo_user_control"
    await service.write_user_input(tid, "test-")
    await service.write_user_input(tid, "value\r")
    assert not service.get(tid).sudo_prompt
    with pytest.raises(ConflictError):
        await service.run_command(tid, "sudo apt install -y fio")
    with pytest.raises(ConflictError):
        await service.send_agent_input(tid, "another\r")
    await next_state(sub, lambda t: t.sudo_prompt)
    process.emit("\r\nSorry, try again.\r\n" + prompt)
    await next_state(sub, lambda t: t.sudo_prompt, 2)
    await service.write_user_input(tid, "second-value\r")
    assert "test-value" not in service.read_output(tid)
    process.emit(f"\r\ninstalled\r\n__SDS_E_{nonce}_0__\r\n$ ")
    state = await next_state(
        sub, lambda t: bool(t.shell_command and t.shell_command.status == "completed"), 2
    )
    assert not state.sudo_prompt and state.shell_command and state.shell_command.exit_code == 0
    assert service.agent_state(tid).prompt_unknown
    process.reply = shell_reply("fio-3")
    assert (await service.run_command(tid, "fio --version")).output == "fio-3"


@pytest.mark.parametrize(
    ("command", "message"),
    [
        ("echo test", "[sudo] password for tester: "),
        ("printf '[sudo] password for tester: '", "[sudo] password for tester: "),
        ("sudo -n true", "[sudo] password for tester: \r\n"),
        ("sudo command", "sudo: a password is required\r\n"),
        ("sudo apt install fio", "Do you want to continue? [Y/n] "),
    ],
)
async def test_sudo_does_not_unlock_for_other_output(
    fx: Fixture, command: str, message: str
) -> None:
    terminal, process = await fx.open()
    task = asyncio.create_task(fx.service.run_command(terminal.id, command))
    nonce = nonce_of(await process.wait_written(SCRIPT))
    process.emit(f"__SDS_S_{nonce}__\r\n" + message)
    await asyncio.sleep(session_module._SUDO_QUIET * 2)
    assert not task.done() and fx.service.get(terminal.id).controller == "agent"
    process.emit(f"\r\n__SDS_E_{nonce}_1__\r\n")
    assert (await asyncio.wait_for(task, 2)).exit_code == 1


async def test_late_sudo_prompt_and_user_cancel(fx: Fixture) -> None:
    terminal, process = await fx.open()
    tid = terminal.id
    service = fx.service
    assert (await service.run_command(tid, "sudo true", timeout=0.03)).timed_out
    nonce = nonce_of(await process.wait_written(SCRIPT))
    sub = service.subscribe(tid)
    process.emit(f"__SDS_S_{nonce}__\r\n[sudo] password for tester: ")
    await next_state(sub, lambda t: t.sudo_prompt, 2)
    await service.takeover(tid, interrupt=False)
    with pytest.raises(ConflictError):
        await service.send_agent_input(tid, "answer\r")
    await service.write_user_input(tid, "\x03")
    assert process.written[-1] == b"\x03"
    assert not service.get(tid).sudo_prompt
    process.reply = shell_reply("next")
    assert (await service.run_command(tid, "echo next")).output == "next"


async def test_sudo_handoff_with_shell_integration(fx: Fixture) -> None:
    fx.integrate = True
    terminal, process = await fx.open()
    scope = fx.specs[-1].argv[1]
    tid = terminal.id
    sub = fx.service.subscribe(tid)
    task = asyncio.create_task(fx.service.run_command(tid, "/usr/bin/sudo true"))
    nonce = nonce_of(await process.wait_written(SCRIPT))
    process.emit("\r\n" + osc("C", scope, nonce) + "[sudo] password for tester: ")
    assert (await asyncio.wait_for(task, 2)).needs_user_input
    await fx.service.write_user_input(tid, "test-only\r")
    process.emit("\r\n" + osc("D;0", scope, nonce) + osc("A", scope, "p2"))
    done = await next_state(
        sub, lambda t: bool(t.shell_command and t.shell_command.status == "completed")
    )
    assert not done.sudo_prompt and done.shell_command and done.shell_command.exit_code == 0


async def test_sudo_drops_queued_input_if_command_finishes_first(fx: Fixture) -> None:
    terminal, process = await fx.open()
    tid = terminal.id
    service = fx.service
    task = asyncio.create_task(service.run_command(tid, "sudo true"))
    nonce = nonce_of(await process.wait_written(SCRIPT))
    process.emit(f"__SDS_S_{nonce}__\r\n[sudo] password for tester: ")
    assert (await asyncio.wait_for(task, 2)).needs_user_input
    sub = service.subscribe(tid)
    process.gate = threading.Event()
    pending = asyncio.create_task(service.write_user_input(tid, "test-only\r"))
    try:
        await next_state(sub, lambda t: not t.sudo_prompt)
        process.emit(f"\r\n__SDS_E_{nonce}_1__\r\n$ ")
        await next_state(sub, lambda t: bool(t.shell_command and t.shell_command.exit_code == 1))
    finally:
        process.gate.set()
    with pytest.raises(ConflictError) as err:
        await pending
    assert err.value.code == "sudo_finished"
    assert b"test-only" not in b"".join(process.pieces)


async def test_sudo_late_end_clears_prompt_without_rewriting_timeout(fx: Fixture) -> None:
    terminal, process = await fx.open()
    tid = terminal.id
    service = fx.service
    assert (await service.run_command(tid, "sudo true", timeout=0.03)).timed_out
    nonce = nonce_of(await process.wait_written(SCRIPT))
    sub = service.subscribe(tid)
    process.emit(f"__SDS_S_{nonce}__\r\n[sudo] password for tester: ")
    await next_state(sub, lambda t: t.sudo_prompt, 2)
    process.emit(f"\r\n__SDS_E_{nonce}_1__\r\n$ ")
    done = await next_state(sub, lambda t: not t.sudo_prompt, 2)
    assert done.shell_command and done.shell_command.status == "timed_out"
