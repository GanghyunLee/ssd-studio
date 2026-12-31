"""비대화형 명령 실행. stdout/stderr/exit code를 분리해 수집한다 (docs 5.3).

명령이 끝나면 남은 자손 프로세스도 정리한다. 오래 도는 백그라운드 작업은 터미널을 쓴다.
SSH는 해당 채널이나 로컬 ssh 클라이언트만 종료하므로 원격 쪽 프로세스는 남을 수 있다.
"""

from __future__ import annotations

import asyncio
import contextlib
import subprocess
import sys
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path, PureWindowsPath
from typing import TYPE_CHECKING, Any, BinaryIO

if TYPE_CHECKING:
    import asyncssh

from ssd_studio.errors import InvalidRequestError, UnavailableError
from ssd_studio.models import ExecResult, LaunchSpec
from ssd_studio.services._proc import TREE_SPAWN_FLAGS, ProcessTree, child_env, decode_output
from ssd_studio.services.environments import EnvironmentService
from ssd_studio.services.shell import quote_posix_path, to_wsl_path
from ssd_studio.services.workspace_files import open_workspace_binary

DEFAULT_TIMEOUT = 120.0
MAX_TIMEOUT = 3600.0
# 주 프로세스가 끝난 뒤 파이프를 물고 있는 손자를 기다리는 시간.
_DRAIN_GRACE = 2.0
_KILL_GRACE = 10.0
_PREFIX_TIMEOUT = 25.0
_POLL = 0.2
_CHUNK = 65536


class _Capture:
    def __init__(self, limit: int) -> None:
        self._limit = limit
        self._chunks: list[bytes] = []
        self._size = 0
        self.truncated = False

    async def pump(self, stream: asyncio.StreamReader | asyncssh.SSHReader[bytes]) -> None:
        # 상한을 넘어도 끝까지 읽어 버린다. 읽지 않으면 파이프가 차서 자식이 멈춘다.
        while chunk := await stream.read(_CHUNK):
            room = self._limit - self._size
            if room <= 0:
                self.truncated = True
                continue
            if len(chunk) > room:
                chunk = chunk[:room]
                self.truncated = True
            self._chunks.append(chunk)
            self._size += len(chunk)

    def text(self) -> str:
        return decode_output(b"".join(self._chunks), partial_tail=self.truncated)


class ExecPipe:
    def __init__(self, proc: asyncio.subprocess.Process | asyncssh.SSHClientProcess[bytes]) -> None:
        assert proc.stdin is not None and proc.stdout is not None
        self._proc = proc
        self.stdin = proc.stdin
        self.stdout = proc.stdout

    async def read(self) -> bytes:
        return await self.stdout.read(_CHUNK)

    async def write(self, data: bytes) -> None:
        for offset in range(0, len(data), _CHUNK):
            self.stdin.write(data[offset : offset + _CHUNK])
            await self.stdin.drain()

    def finish_input(self) -> None:
        if isinstance(self._proc, asyncio.subprocess.Process):
            self.stdin.close()
        else:
            self._proc.stdin.write_eof()

    async def wait(self) -> int:
        if isinstance(self._proc, asyncio.subprocess.Process):
            return await self._proc.wait()
        await self._proc.wait_closed()
        return self._proc.returncode if self._proc.returncode is not None else 255


class ExecService:
    def __init__(
        self, environments: EnvironmentService, *, max_output_bytes: int = 1_000_000
    ) -> None:
        self._environments = environments
        self._max_output = max_output_bytes
        self._running: set[ProcessTree] = set()

    async def run(
        self,
        environment_id: str,
        command: str,
        *,
        cwd: str | None = None,
        stdin_file: tuple[str, str] | None = None,
        timeout: float = DEFAULT_TIMEOUT,  # noqa: ASYNC109 - 하위 프로세스 수명 한도
    ) -> ExecResult:
        spec = self._environments.exec_launch(environment_id, command, cwd)
        if stdin_file is None:
            return await self.run_spec(spec, timeout=timeout)
        workspace, relative_path = stdin_file
        with open_workspace_binary(Path(workspace), relative_path) as source:
            return await self.run_spec(spec, timeout=timeout, stdin=source)

    async def resolve_wsl_cwd(self, environment_id: str, cwd: str) -> tuple[str, str]:
        if cwd.startswith(("\\\\", "//")):
            # Match the terminal launcher, which uses the selected distro.
            cwd = to_wsl_path(cwd)
        if not environment_id.startswith("wsl:") or not (cwd == "~" or cwd.startswith(("/", "~/"))):
            raise InvalidRequestError("WSL 작업 디렉터리는 절대 경로여야 한다.")
        _, probe = self._environments.deployment_launch(
            environment_id,
            f'cd -P -- {quote_posix_path(cwd)} && pwd -P && wslpath -a -w "$(pwd -P)"',
        )
        result = await self.run_spec(probe, timeout=15)
        paths = result.stdout.splitlines()
        if (
            result.exit_code != 0
            or result.truncated
            or len(paths) != 2
            or not paths[0].startswith("/")
            or not PureWindowsPath(paths[1]).is_absolute()
            or "\x00" in result.stdout
        ):
            raise InvalidRequestError("선택한 WSL 배포판에서 작업 디렉터리를 확인하지 못했습니다.")
        return paths[0], paths[1]

    async def run_spec(
        self,
        spec: LaunchSpec,
        *,
        timeout: float = DEFAULT_TIMEOUT,  # noqa: ASYNC109 - 하위 프로세스 수명 한도
        stdin: BinaryIO | None = None,
    ) -> ExecResult:
        if not 0 < timeout <= MAX_TIMEOUT:
            raise InvalidRequestError(f"timeout은 0초 초과 {MAX_TIMEOUT:.0f}초 이하여야 한다.")
        started = time.monotonic()
        if spec.shared_ssh:
            assert spec.ssh_command
            out, err = _Capture(self._max_output), _Capture(self._max_output)
            code = None
            with contextlib.suppress(TimeoutError):
                async with (
                    asyncio.timeout(timeout),
                    spec.shared_ssh.channel(spec.ssh_command) as remote,
                ):
                    pipe = ExecPipe(remote)
                    async with asyncio.TaskGroup() as group:
                        group.create_task(out.pump(remote.stdout))
                        group.create_task(err.pump(remote.stderr))
                        try:
                            await _write_stdin(pipe, spec.stdin_prefix, stdin)
                            pipe.finish_input()
                        except OSError:
                            # A missing interpreter can exit before the SSH stdin write.
                            # Preserve a known failure code, never accept a short successful write.
                            if not remote.returncode:
                                raise
                        code = await pipe.wait()
            return ExecResult(
                exit_code=code,
                stdout=out.text(),
                stderr=err.text(),
                duration_ms=int((time.monotonic() - started) * 1000),
                timed_out=code is None,
                truncated=out.truncated or err.truncated,
            )
        source = stdin if stdin is not None else subprocess.DEVNULL
        proc, tree = await self._spawn(spec, subprocess.PIPE if spec.stdin_prefix else source)
        assert proc.stdout is not None and proc.stderr is not None
        out, err = _Capture(self._max_output), _Capture(self._max_output)
        pumps = asyncio.gather(out.pump(proc.stdout), err.pump(proc.stderr))
        sender = (
            asyncio.create_task(_send_stdin(ExecPipe(proc), spec.stdin_prefix, stdin))
            if spec.stdin_prefix
            else None
        )
        timed_out = False
        try:
            timed_out = not await _wait_for_exit(proc, pumps, started + timeout)
            if timed_out or not pumps.done():
                # 시한 초과, 또는 주 프로세스는 끝났는데 자손이 파이프를 쥐고 있다.
                await asyncio.to_thread(tree.kill)
            try:
                await asyncio.wait_for(asyncio.shield(pumps), _KILL_GRACE)
            except TimeoutError:
                pumps.cancel()
            exit_code = None if timed_out else proc.returncode
            if pumps.done() and not pumps.cancelled():
                # 파이프가 모두 닫혀야 wait()가 끝난다(asyncio 동작). 프로세스를 거둔다.
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(proc.wait(), _KILL_GRACE)
        except asyncio.CancelledError:
            await asyncio.shield(asyncio.to_thread(tree.kill))
            raise
        finally:
            tree.close()
            self._running.discard(tree)
            if not pumps.done():
                pumps.cancel()
            await asyncio.gather(pumps, return_exceptions=True)
            if sender is not None:
                sender.cancel()
                await asyncio.gather(sender, return_exceptions=True)
        return ExecResult(
            exit_code=exit_code,
            stdout=out.text(),
            stderr=err.text(),
            duration_ms=int((time.monotonic() - started) * 1000),
            timed_out=timed_out,
            truncated=out.truncated or err.truncated,
        )

    @asynccontextmanager
    async def open_pipe(self, spec: LaunchSpec) -> AsyncIterator[ExecPipe]:
        """제한된 버퍼로 바이너리를 전송한다. stderr는 stdout과 별도로 비운다."""
        if spec.shared_ssh:
            assert spec.ssh_command
            async with spec.shared_ssh.channel(spec.ssh_command, discard_errors=True) as remote:
                pipe = ExecPipe(remote)
                async with asyncio.timeout(_PREFIX_TIMEOUT):
                    await pipe.write(spec.stdin_prefix)
                yield pipe
            return
        proc, tree = await self._spawn(spec, subprocess.PIPE)
        assert proc.stderr is not None
        pipe = ExecPipe(proc)
        errors = asyncio.create_task(_discard(proc.stderr))
        try:
            if spec.stdin_prefix:
                try:
                    async with asyncio.timeout(_PREFIX_TIMEOUT):
                        await pipe.write(spec.stdin_prefix)
                except (OSError, TimeoutError) as exc:
                    raise UnavailableError(
                        "가상 머신 시작 요청을 대상에 보낼 수 없습니다."
                    ) from exc
            yield pipe
        finally:
            # 먼저 EOF를 보내 호스트가 중단된 전송 파일을 정리하도록 한다.
            assert proc.stdin and proc.stdout
            proc.stdin.close()
            output = asyncio.create_task(_discard(proc.stdout))
            try:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(pipe.wait(), _DRAIN_GRACE)
            finally:
                try:
                    if proc.returncode is None:
                        with contextlib.suppress(ProcessLookupError):
                            proc.kill()
                    tree.close()
                    with contextlib.suppress(TimeoutError):
                        await asyncio.wait_for(pipe.wait(), _KILL_GRACE)
                    with contextlib.suppress(OSError, TimeoutError):
                        await asyncio.wait_for(pipe.stdin.wait_closed(), _KILL_GRACE)
                finally:
                    self._running.discard(tree)
                    output.cancel()
                    errors.cancel()
                    await asyncio.gather(output, errors, return_exceptions=True)

    async def _spawn(
        self, spec: LaunchSpec, stdin: BinaryIO | int
    ) -> tuple[asyncio.subprocess.Process, ProcessTree]:
        try:
            proc = await asyncio.create_subprocess_exec(
                *spec.argv,
                stdin=stdin,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                cwd=spec.cwd,
                env=child_env(spec.env, spec.unset_env),
                creationflags=TREE_SPAWN_FLAGS,
                # POSIX: 새 세션(프로세스 그룹)으로 띄워 자손까지 한 번에 종료할 수 있게 한다.
                start_new_session=sys.platform != "win32",
            )
        except OSError as exc:
            raise UnavailableError(f"실행하지 못했다: {spec.argv[0]} ({exc})") from exc
        try:
            tree = ProcessTree(proc.pid)
        except OSError as exc:
            proc.kill()
            await proc.wait()
            raise UnavailableError(f"프로세스를 시작하지 못했다: {exc}") from exc
        self._running.add(tree)
        return proc, tree

    async def aclose(self) -> None:
        """실행 중인 모든 프로세스 트리를 종료한다."""
        trees = list(self._running)
        await asyncio.gather(*(asyncio.to_thread(tree.kill) for tree in trees))


async def _discard(stream: asyncio.StreamReader) -> None:
    while await stream.read(_CHUNK):
        pass


async def _write_stdin(pipe: ExecPipe, prefix: bytes, source: BinaryIO | None) -> None:
    await pipe.write(prefix)
    if source is not None:
        while chunk := await asyncio.to_thread(source.read, _CHUNK):
            await pipe.write(chunk)


async def _send_stdin(pipe: ExecPipe, prefix: bytes, source: BinaryIO | None) -> None:
    try:
        await _write_stdin(pipe, prefix, source)
    except (BrokenPipeError, ConnectionResetError):
        # The child may reject the request before reading the rest of stdin.
        pass
    finally:
        pipe.stdin.close()


async def _wait_for_exit(
    proc: asyncio.subprocess.Process, pumps: asyncio.Future[Any], deadline: float
) -> bool:
    """프로세스가 끝나면 True, 시한 초과면 False.

    asyncio의 `proc.wait()`는 출력 파이프가 모두 닫혀야 끝난다. 백그라운드 자손이 파이프를 쥐고
    있으면 영원히 기다리므로, 파이프가 열려 있는 동안은 `returncode`로 종료를 확인하고 유예 시간
    뒤에 True를 돌려준다(호출자가 자손을 정리한다).
    """
    exited_at: float | None = None
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        if pumps.done():
            try:
                await asyncio.wait_for(proc.wait(), remaining)
            except TimeoutError:
                return False
            return True
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(asyncio.shield(pumps), min(remaining, _POLL))
        if proc.returncode is not None and not pumps.done():
            exited_at = exited_at or time.monotonic()
            if time.monotonic() - exited_at >= _DRAIN_GRACE:
                return True
