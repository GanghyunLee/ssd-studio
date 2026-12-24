"""SSH connections owned by live user-authenticated terminal sessions."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from pathlib import Path
from typing import TYPE_CHECKING

from pydantic import SecretStr

from ssd_studio.errors import InvalidRequestError, UnavailableError
from ssd_studio.models import SshHost

if TYPE_CHECKING:
    import asyncssh

    from ssd_studio.services.credentials import SshCredentials

MAX_PASSWORD_ATTEMPTS = 5


class SharedSshHost:
    def __init__(
        self,
        host: SshHost,
        known_hosts: list[Path],
        connected: Callable[[str], None] | None,
        *,
        resolve_target: Callable[[], Awaitable[tuple[SshHost, list[Path]]]] | None = None,
    ) -> None:
        self.host = host
        self.known_hosts = known_hosts
        self._connected = connected
        self._resolve_target = resolve_target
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
        self,
        password: Callable[[int, bool], Awaitable[tuple[str, bool]]],
        size: tuple[int, int],
        *,
        on_target: Callable[[SshHost], None],
        credentials: SshCredentials | None = None,
        on_save_error: Callable[[str], Awaitable[None]],
    ) -> AsyncIterator[asyncssh.SSHClientProcess[bytes]]:
        import asyncssh

        class LoginClient(asyncssh.SSHClient):
            attempts = 0
            # Stop if the server rejects keyboard-interactive without asking for a password.
            keyboard_started_at = -1

            saved_tried = False
            to_save: tuple[SecretStr, int] | None = None

            async def answer(self, *, reusable: bool) -> str | None:
                self.to_save = None
                if self.attempts >= MAX_PASSWORD_ATTEMPTS:
                    return None
                can_save = reusable and credentials is not None and credentials.available
                if can_save and credentials is not None and not self.saved_tried:
                    self.saved_tried = True
                    try:
                        saved = credentials.read(target)
                    except UnavailableError:
                        saved = None
                    if saved is not None:
                        self.attempts += 1
                        return saved.get_secret_value()
                self.attempts += 1
                version = credentials.version(target.id) if credentials is not None else 0
                answer, remember = await password(self.attempts, can_save)
                if remember and can_save:
                    self.to_save = (SecretStr(answer), version)
                return answer

            async def password_auth_requested(self) -> str | None:
                return await self.answer(reusable=True)

            def kbdint_auth_requested(self) -> str | None:
                if (
                    self.attempts >= MAX_PASSWORD_ATTEMPTS
                    or self.keyboard_started_at == self.attempts
                ):
                    return None
                self.to_save = None
                self.keyboard_started_at = self.attempts
                return ""

            async def kbdint_challenge_received(
                self, name: str, instructions: str, lang: str, prompts: Sequence[tuple[str, bool]]
            ) -> list[str] | None:
                if not prompts:
                    return []
                if len(prompts) != 1 or prompts[0][1]:
                    self.to_save = None
                    return None
                prompt = prompts[0][0].lower()
                if "password" not in prompt and "passcode" not in prompt:
                    self.to_save = None
                    return None
                answer = await self.answer(reusable=prompt.strip().rstrip(":") == "password")
                return [answer] if answer is not None else None

        client = LoginClient()
        owner = asyncio.current_task()
        assert owner is not None and self.host.user
        if self._closed:
            raise UnavailableError("SSH 접속 설정이 바뀌었습니다. 터미널을 다시 여세요.")
        self._owners.add(owner)
        try:
            target, known_hosts = (
                await self._resolve_target()
                if self._resolve_target
                else (self.host, self.known_hosts)
            )
            on_target(target)
            async with (
                asyncssh.connect(
                    target.host,
                    target.port,
                    username=target.user,
                    config=None,
                    known_hosts=[str(path) for path in known_hosts],
                    client_keys=[target.identity_file] if target.identity_file else (),
                    agent_forwarding=False,
                    client_factory=lambda: client,
                    preferred_auth="publickey,keyboard-interactive,password",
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
                if credentials is not None and client.to_save is not None:
                    secret, version = client.to_save
                    client.to_save = None
                    try:
                        credentials.save(target, secret, version)
                    except (UnavailableError, InvalidRequestError) as exc:
                        await on_save_error(exc.message)
                    finally:
                        del secret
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
            if client.attempts >= MAX_PASSWORD_ATTEMPTS:
                raise UnavailableError(
                    f"SSH 인증에 {MAX_PASSWORD_ATTEMPTS}회 실패했습니다. "
                    "사용자와 인증 방식을 확인하세요."
                ) from exc
            raise UnavailableError(
                "SSH 인증에 실패했습니다. 사용자와 인증 방식을 확인하세요."
            ) from exc
        except (OSError, asyncssh.Error, ValueError) as exc:
            raise UnavailableError("SSH 연결에 실패했거나 연결이 종료되었습니다.") from exc
        finally:
            client.to_save = None
            self._owners.discard(owner)

    @asynccontextmanager
    async def channel(
        self, command: str, *, discard_errors: bool = False, pty_size: tuple[int, int] | None = None
    ) -> AsyncIterator[asyncssh.SSHClientProcess[bytes]]:
        import asyncssh

        if self._closed or not self._sessions or self._sessions[-1].is_closed():
            raise UnavailableError(
                "이 호스트의 SSH 터미널에서 로그인을 완료한 뒤 새로고침하세요.",
                code="ssh_login_required",
            )
        try:
            async with asyncio.timeout(15):
                process = await self._sessions[-1].create_process(
                    command,
                    encoding=None,
                    term_type="xterm-256color" if pty_size else None,
                    term_size=pty_size,
                    stderr=asyncssh.STDOUT
                    if pty_size
                    else (asyncssh.DEVNULL if discard_errors else asyncssh.PIPE),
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
