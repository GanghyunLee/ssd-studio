"""SSH connections owned by live user-authenticated terminal sessions."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import TYPE_CHECKING

from ssd_studio.errors import UnavailableError
from ssd_studio.models import SshHost

if TYPE_CHECKING:
    import asyncssh


class SharedSshHost:
    def __init__(
        self,
        host: SshHost,
        known_hosts: list[Path],
        connected: Callable[[str], None] | None,
        *,
        password_only: bool = True,
    ) -> None:
        self.host = host
        self.known_hosts = known_hosts
        self._connected = connected
        self._password_only = password_only
        self._sessions: list[asyncssh.SSHClientConnection] = []
        self._owners: set[asyncio.Task[object]] = set()
        self._closed = False

    @property
    def has_shell(self) -> bool:
        return bool(self._owners) and not self._closed

    def close(self) -> None:
        self._closed = True
        for owner in self._owners:
            owner.cancel()
        for session in self._sessions:
            session.abort()

    @asynccontextmanager
    async def shell(
        self, password: Callable[[], Awaitable[str]], size: tuple[int, int]
    ) -> AsyncIterator[asyncssh.SSHClientProcess[bytes]]:
        import asyncssh

        owner = asyncio.current_task()
        assert owner is not None and self.host.user
        if self._closed:
            raise UnavailableError("SSH 접속 설정이 바뀌었습니다. 터미널을 다시 여세요.")
        self._owners.add(owner)
        try:
            async with (
                asyncssh.connect(
                    self.host.host,
                    self.host.port,
                    username=self.host.user,
                    config=None,
                    known_hosts=[str(path) for path in self.known_hosts],
                    client_keys=None if self._password_only else (),
                    agent_path=None if self._password_only else (),
                    agent_forwarding=False,
                    password=password,
                    preferred_auth="password"
                    if self._password_only
                    else "publickey,keyboard-interactive,password",
                    login_timeout=120,
                    keepalive_interval=15,
                    encoding=None,
                ) as connection,
                connection.create_process(
                    term_type="xterm-256color",
                    term_size=size,
                    stderr=asyncssh.STDOUT,
                    encoding=None,
                ) as process,
            ):
                self._sessions.append(connection)
                try:
                    if self._connected:
                        self._connected(f"ssh:{self.host.id}")
                    yield process
                finally:
                    self._sessions.remove(connection)
                    connection.abort()
        except (asyncssh.HostKeyNotVerifiable, FileNotFoundError) as exc:
            raise UnavailableError(
                "SSH 호스트 키를 확인할 수 없습니다. 기본 SSH 모드에서 서버 지문과 "
                "~/.ssh/known_hosts를 확인하세요."
            ) from exc
        except asyncssh.PermissionDenied as exc:
            message = (
                "SSH 비밀번호 인증에 실패했습니다. 사용자와 인증 방식을 확인하세요."
                if self._password_only
                else "SSH 인증에 실패했습니다. 호스트 설정에서 기본 OpenSSH를 선택할 수 있습니다."
            )
            raise UnavailableError(message) from exc
        except (OSError, asyncssh.Error, ValueError) as exc:
            raise UnavailableError("SSH 연결에 실패했거나 연결이 종료되었습니다.") from exc
        finally:
            self._owners.discard(owner)

    @asynccontextmanager
    async def channel(
        self, command: str, *, discard_errors: bool = False
    ) -> AsyncIterator[asyncssh.SSHClientProcess[bytes]]:
        import asyncssh

        if self._closed or not self._sessions or self._sessions[-1].is_closed():
            raise UnavailableError(
                "이 호스트의 SSH 터미널에서 공유 로그인을 완료한 뒤 새로고침하세요.",
                code="ssh_login_required",
            )
        try:
            async with asyncio.timeout(15):
                process = await self._sessions[-1].create_process(
                    command,
                    encoding=None,
                    stderr=asyncssh.DEVNULL if discard_errors else asyncssh.PIPE,
                )
            try:
                try:
                    yield process
                except* (asyncssh.Error, OSError) as group:
                    raise UnavailableError(
                        "SSH 채널에서 데이터를 전송하지 못했습니다.", code="ssh_channel"
                    ) from group
            finally:
                process.close()
        except (asyncssh.Error, OSError) as exc:
            raise UnavailableError(
                "SSH 공유 채널을 사용할 수 없습니다. 연결과 서버 세션 한도를 확인하세요.",
                code="ssh_channel",
            ) from exc
