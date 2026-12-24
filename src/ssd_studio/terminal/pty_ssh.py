"""Bridge AsyncSSH shell and serial channels to the terminal reader thread."""

from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import Callable
from contextlib import nullcontext
from typing import TYPE_CHECKING

from ssd_studio.errors import ConflictError, UnavailableError
from ssd_studio.models import LaunchSpec, SshHost
from ssd_studio.services.shared_ssh import MAX_PASSWORD_ATTEMPTS
from ssd_studio.terminal.pty import WriteGate

if TYPE_CHECKING:
    import asyncssh

_LOG = logging.getLogger(__name__)


class SshPtyProcess:
    pid = None

    def __init__(
        self, spec: LaunchSpec, cols: int, rows: int, on_change: Callable[[], None]
    ) -> None:
        self._loop = asyncio.get_running_loop()
        self._shell = spec.ssh_command is None
        self._has_pty = self._shell or spec.ssh_pty
        self._size = (cols, rows)
        self._output: asyncio.Queue[bytes] = asyncio.Queue(8)
        self._done = threading.Event()
        self._login = asyncio.Event()
        self._code = 255
        self._process: asyncssh.SSHClientProcess[bytes] | None = None
        self.destination: str | None = None
        self.start_error: str | None = None
        self._answer: asyncio.Future[tuple[str, bool]] | None = None
        self._line: list[str] = []
        self.password_attempt: int | None = None
        self.password_can_save = False
        self.on_change = on_change
        self._task = self._loop.create_task(self._run(spec))
        self._task.add_done_callback(self._finish)

    def _finish(self, task: asyncio.Task[None]) -> None:
        self._login.set()
        self._done.set()
        if not self._output.full():
            self._output.put_nowait(b"")
        if not task.cancelled():
            task.result()

    def login_state(self) -> str:
        if self._process:
            return "authenticated, shell opened"
        return "failed or closed" if self._login.is_set() else "pending"

    def handle_login_input(self, data: str) -> bool:
        """Consume only user input on the event loop, outside the shell write queue."""
        if not self._shell or self._process:
            return False
        if "\x03" in data:
            self._task.cancel()
        elif self._answer and not self._answer.done():
            for char in data:
                if char in "\r\n":
                    self._answer.set_result(("".join(self._line), False))
                    break
                if char in "\b\x7f":
                    del self._line[-1:]
                elif char == "\x15":
                    self._line.clear()
                elif char >= " " and len(self._line) < 4096:
                    self._line.append(char)
        return True

    async def wait_for_login(self) -> str:
        try:
            async with asyncio.timeout(120):
                await self._login.wait()
        except TimeoutError:
            return "timed out"
        return self.login_state()

    def submit_password(self, attempt: int, data: str, remember: bool) -> None:
        if attempt != self.password_attempt or not self._answer or self._answer.done():
            raise ConflictError(
                "SSH 비밀번호 입력 요청이 만료되었습니다.", code="ssh_password_expired"
            )
        self._answer.set_result((data, remember and self.password_can_save))

    async def _password(self, attempt: int, can_save: bool) -> tuple[str, bool]:
        self._answer = self._loop.create_future()
        self.password_attempt = attempt
        self.password_can_save = can_save
        try:
            self.on_change()
            retry = (
                f"\r\nSSH 인증 실패. 다시 입력하세요 ({attempt}/{MAX_PASSWORD_ATTEMPTS}).\r\n"
                if attempt > 1
                else ""
            )
            await self._output.put(f"{retry}{self.destination} 비밀번호: ".encode())
            return await self._answer
        finally:
            self._line.clear()
            self._answer = None
            self.password_attempt = None
            self.password_can_save = False
            self.on_change()

    async def _run(self, spec: LaunchSpec) -> None:
        host = spec.shared_ssh
        assert host
        shell = spec.ssh_command is None
        initial_size = self._size

        def set_target(target: SshHost) -> None:
            self.destination = "".join(char for char in target.destination if char.isprintable())
            self.on_change()

        async def report_save_error(message: str) -> None:
            await self._output.put(f"\r\nSSH 비밀번호 저장 실패. {message}\r\n".encode())

        channel = (
            host.shell(
                self._password,
                self._size,
                on_target=set_target,
                credentials=spec.ssh_credentials,
                on_save_error=report_save_error,
            )
            if spec.ssh_command is None
            else host.channel(
                spec.ssh_command,
                discard_errors=True,
                pty_size=initial_size if spec.ssh_pty else None,
            )
        )
        try:
            async with channel as process:
                if self._has_pty and initial_size != self._size:
                    process.change_terminal_size(*self._size)
                if shell:
                    await self._output.put(f"\r\n{self.destination}에 연결했습니다.\r\n".encode())
                if spec.stdin_prefix:
                    async with asyncio.timeout(25):
                        process.stdin.write(spec.stdin_prefix)
                        await process.stdin.drain()
                self._process = process
                self._login.set()
                while data := await process.stdout.read(65536):
                    await self._output.put(data)
                await process.wait_closed()
                if process.returncode is not None:
                    self._code = process.returncode
        except UnavailableError as exc:
            if shell and not self._login.is_set():
                self.start_error = exc.message
            await self._output.put(f"\r\n{exc.message}\r\n".encode())
        except Exception:
            _LOG.exception("SSH 터미널 연결 처리 실패")
            message = "SSH 터미널을 열 수 없습니다. 기본 OpenSSH로 다시 연결해 보세요."
            if shell and not self._login.is_set():
                self.start_error = message
            await self._output.put(f"\r\n{message}\r\n".encode())
        finally:
            self._process = None

    async def _read(self) -> bytes:
        if self._task.done() and self._output.empty():
            return b""
        return await self._output.get()

    def read(self) -> bytes:
        return asyncio.run_coroutine_threadsafe(self._read(), self._loop).result()

    async def _write(self, data: bytes, gate: WriteGate | None) -> int:
        process = self._process
        if not process:
            return 0
        for offset in range(0, len(data), 16384):
            await process.stdin.drain()
            with gate() if gate else nullcontext(True) as allowed:
                if not allowed:
                    return offset
                process.stdin.write(data[offset : offset + 16384])
        return len(data)

    def write(self, data: bytes, gate: WriteGate | None = None) -> int:
        return asyncio.run_coroutine_threadsafe(self._write(data, gate), self._loop).result()

    def resize(self, cols: int, rows: int) -> None:
        self._size = (cols, rows)
        if self._has_pty and self._process:
            self._process.change_terminal_size(cols, rows)

    def wait(self, timeout: float | None = None) -> int | None:
        return self._code if self._done.wait(timeout) else None

    def close(self) -> None:
        if not self._done.is_set():
            self._loop.call_soon_threadsafe(self._task.cancel)
            self._done.wait(5)
