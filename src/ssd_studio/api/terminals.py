"""터미널 REST/WebSocket 라우터 (docs/architecture.md 4.2, 4.3).

얇은 어댑터다. 인증은 이 라우터를 포함하는 쪽이 router 의존성으로 건다(WebSocket에도 적용).
오류는 `StudioError`로 올려 앱의 핸들러가 `{error: {code, message}}`로 바꾼다.

WebSocket 종료 코드:
- 4404: 없는 터미널.  4400: 형식이 잘못된 메시지.  1009: 너무 큰 메시지.
- 1013: 클라이언트가 출력을 따라오지 못해 끊음(다시 접속하면 스크롤백부터 재생).
- 1000: 터미널이 닫힘.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from contextlib import suppress
from functools import partial
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query, Request, Response, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, ConfigDict, Field, SecretStr, TypeAdapter, ValidationError

from ssd_studio.errors import ConflictError, NotFoundError, StudioError
from ssd_studio.models import Terminal
from ssd_studio.services.disks import SSH_QUERY_COLS, SSH_QUERY_TIMEOUT, DiskService
from ssd_studio.terminal.service import (
    MAX_COLS,
    MAX_READ_LINES,
    MAX_ROWS,
    MAX_TITLE_CHARS,
    TerminalService,
)
from ssd_studio.terminal.session import OutputEvent, Subscription

logger = logging.getLogger(__name__)

# 입력 프레임 한도. 큰 붙여넣기는 허용하되 터미널로 임의 크기의 데이터를 밀어 넣지 못하게 한다.
MAX_WS_MESSAGE_CHARS = 262_144

WS_CLOSE_NOT_FOUND = 4404
WS_CLOSE_INVALID_MESSAGE = 4400
WS_CLOSE_TOO_BIG = 1009
WS_CLOSE_OVERLOADED = 1013

Cols = Annotated[int, Field(ge=2, le=MAX_COLS)]
Rows = Annotated[int, Field(ge=1, le=MAX_ROWS)]
Title = Annotated[str, Field(min_length=1, max_length=MAX_TITLE_CHARS)]


class _Request(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CreateTerminalRequest(_Request):
    environment_id: Annotated[str, Field(min_length=1)]
    connection_version: str | None = None
    workspace_id: str | None = None
    cwd: str | None = None
    title: Title | None = None
    cols: Cols = 120
    rows: Rows = 30
    openssh: bool = False


class RenameTerminalRequest(_Request):
    title: Title


class TakeoverRequest(_Request):
    interrupt: bool = True


class TestDevicesUpdate(_Request):
    devices: list[str]
    version: int
    """화면이 본 `Terminal.test_devices_version`. 다르면 409 `test_devices_changed`."""
    disks_version: int | None = None
    """화면이 보던 디스크 목록의 `version`(목록에서 골랐을 때). 다르면 409 `disks_changed`."""
    disk_allowlist_enabled: bool = True
    require_disk_inventory: bool | None = None


class TerminalOutput(_Request):
    text: str


class _InputMessage(_Request):
    type: Literal["input"]
    data: str


class _PasswordMessage(_Request):
    type: Literal["ssh_password"]
    attempt: int = Field(strict=True, ge=1)
    data: SecretStr = Field(max_length=4096)
    remember: bool = Field(default=False, strict=True)


class _ResizeMessage(_Request):
    type: Literal["resize"]
    cols: Cols
    rows: Rows


_ClientMessage = _InputMessage | _PasswordMessage | _ResizeMessage
_client_message = TypeAdapter[_ClientMessage](
    Annotated[_ClientMessage, Field(discriminator="type")]
)


def create_terminal_router(
    terminals: TerminalService,
    disks: DiskService,
    check_host_disks: Callable[[str, bool], Awaitable[None]] | None = None,
) -> APIRouter:
    router = APIRouter()

    @router.get("/terminals")
    async def list_terminals(request: Request, workspace_id: str | None = None) -> list[Terminal]:
        sessions = terminals.list(workspace_id)
        if "authorization" in request.headers:
            return [session for session in sessions if session.vm_id is None]
        return sessions

    @router.post("/terminals")
    async def create_terminal(body: CreateTerminalRequest) -> Terminal:
        return await terminals.create(
            body.environment_id,
            connection_version=body.connection_version,
            workspace_id=body.workspace_id,
            cwd=body.cwd,
            title=body.title,
            cols=body.cols,
            rows=body.rows,
            user_launch=True,
            allow_saved_ssh_password=True,
            openssh=body.openssh,
        )

    @router.patch("/terminals/{terminal_id}")
    async def rename_terminal(terminal_id: str, body: RenameTerminalRequest) -> Terminal:
        return terminals.rename(terminal_id, body.title)

    @router.delete("/terminals/{terminal_id}", status_code=204)
    async def close_terminal(terminal_id: str) -> Response:
        await terminals.close(terminal_id)
        return Response(status_code=204)

    @router.post("/terminals/{terminal_id}/rerun")
    async def rerun_artifact(terminal_id: str) -> Terminal:
        return terminals.rerun_artifact(terminal_id)

    @router.post("/terminals/{terminal_id}/takeover")
    async def takeover_terminal(terminal_id: str, body: TakeoverRequest | None = None) -> Terminal:
        interrupt = body.interrupt if body is not None else True
        return await terminals.takeover(terminal_id, interrupt=interrupt)

    @router.put("/terminals/{terminal_id}/test-devices")
    async def set_test_devices(terminal_id: str, body: TestDevicesUpdate) -> Terminal:
        # 사용자만 지정한다: 이 경로는 세션 쿠키와 Host·Origin 검사(라우터 의존성)를 거친다.
        # 에이전트 Tool에는 지정 API가 없다.
        if check_host_disks and body.devices:
            terminal = terminals.get(terminal_id)
            if not terminal.host_changed and set(body.devices) - set(terminal.test_devices):
                await check_host_disks(terminal.environment.id, body.disks_version is None)
        return disks.set_test_devices(
            terminal_id,
            body.devices,
            version=body.version,
            disks_version=body.disks_version,
            disk_allowlist_enabled=body.disk_allowlist_enabled,
            require_disk_inventory=body.require_disk_inventory,
        )

    @router.get("/terminals/{terminal_id}/output")
    async def read_terminal_output(
        terminal_id: str, lines: Annotated[int, Query(ge=1, le=MAX_READ_LINES)] = 200
    ) -> TerminalOutput:
        return TerminalOutput(text=terminals.read_output(terminal_id, lines=lines))

    @router.websocket("/terminals/{terminal_id}/ws")
    async def terminal_socket(websocket: WebSocket, terminal_id: str) -> None:
        # accept 전에 닫으면 핸드셰이크가 HTTP 403으로 끝나 클라이언트가 종료 코드를 볼 수 없다.
        await websocket.accept()
        try:
            subscription = terminals.subscribe(terminal_id)
        except NotFoundError:
            await websocket.close(code=WS_CLOSE_NOT_FOUND, reason="terminal not found")
            return
        connection = _Connection(
            websocket,
            subscription,
            partial(terminals.write_user_input, terminal_id),
            partial(terminals.resize, terminal_id),
            submit_password=partial(terminals.submit_ssh_password, terminal_id),
        )
        await connection.run()

    @router.websocket("/environments/{environment_id}/disks/ssh/ws")
    async def ssh_disk_query_socket(
        websocket: WebSocket, environment_id: str, connection_version: str | None = None
    ) -> None:
        await websocket.accept()
        try:
            async with asyncio.timeout(SSH_QUERY_TIMEOUT):
                async with disks.ssh_query_terminal(
                    environment_id, connection_version=connection_version
                ) as (terminal, finish):
                    connection = _Connection(
                        websocket,
                        terminal.subscribe(),
                        terminal.write_user_input,
                        lambda cols, rows: terminal.resize(max(SSH_QUERY_COLS, cols), rows),
                        finish,
                    )
                    await connection.run()
        except (StudioError, TimeoutError):
            with suppress(RuntimeError, WebSocketDisconnect, OSError):
                await websocket.close(code=1000, reason="SSH disk query unavailable")

    return router


class _Connection:
    """WebSocket 하나. 송신 루프와 수신 루프를 함께 돌리고 한쪽이 끝나면 둘 다 정리한다."""

    def __init__(
        self,
        websocket: WebSocket,
        subscription: Subscription,
        write_input: Callable[[str], Awaitable[None]],
        resize: Callable[[int, int], None],
        finish: Callable[[], bool] | None = None,
        *,
        submit_password: Callable[[int, str, bool], None] | None = None,
    ) -> None:
        self._websocket = websocket
        self._subscription = subscription
        self._write_input = write_input
        self._resize = resize
        self._finish = finish
        self._submit_password = submit_password
        # 두 루프가 모두 보낸다(출력/상태, input_rejected). 프레임이 섞이지 않게 직렬화한다.
        self._send_lock = asyncio.Lock()

    async def run(self) -> None:
        receiver = asyncio.create_task(self._receive_loop())
        sender = asyncio.create_task(self._send_loop())
        tasks = (receiver, sender)
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            self._subscription.close()
            for task in tasks:
                task.cancel()
        # 남은 쪽이 멈춘 뒤에 닫는다. gather가 아니라 wait를 쓴다: 이 핸들러가 취소될 때 gather는
        # 자식의 CancelledError를 대신 올려 취소 사유(anyio 취소 범위가 확인하는 메시지)를 잃는다.
        await asyncio.wait(tasks)
        close: tuple[int, str] | None = None
        for task in tasks:
            if task.cancelled():
                continue
            error = task.exception()
            if error is not None:
                logger.error("터미널 WebSocket 처리 오류", exc_info=error)
                close = (1011, "internal error")
                break
            if close is None:
                close = task.result()
        if close is not None:
            with suppress(RuntimeError, WebSocketDisconnect, OSError):
                await self._websocket.close(code=close[0], reason=close[1])

    async def _send(self, message: dict[str, Any]) -> None:
        async with self._send_lock:
            await self._websocket.send_json(message)

    async def _send_loop(self) -> tuple[int, str] | None:
        """구독 이벤트를 보낸다. 서버가 닫아야 하면 (코드, 사유)를 돌려준다."""
        subscription = self._subscription
        try:
            async for event in subscription:
                if isinstance(event, OutputEvent):
                    await self._send({"type": "output", "data": event.data})
                else:
                    terminal = event.terminal
                    finish = self._finish if terminal.status == "exited" else None
                    if finish is not None and not finish():
                        terminal = terminal.model_copy(update={"exit_code": 1})
                    await self._send(
                        {"type": "state", "terminal": terminal.model_dump(mode="json")}
                    )
                    if finish is not None:
                        return 1000, "SSH disk query finished"
        except (WebSocketDisconnect, RuntimeError, OSError):
            return None  # 클라이언트가 먼저 끊었다
        if subscription.overflowed:
            return WS_CLOSE_OVERLOADED, "client too slow"
        return 1000, "terminal closed"

    async def _receive_loop(self) -> tuple[int, str] | None:
        websocket = self._websocket
        while True:
            message = await websocket.receive()
            if message["type"] == "websocket.disconnect":
                return None
            text = message.get("text")
            if text is None:
                return WS_CLOSE_INVALID_MESSAGE, "text frames only"
            if len(text) > MAX_WS_MESSAGE_CHARS:
                return WS_CLOSE_TOO_BIG, "message too big"
            try:
                parsed = _client_message.validate_json(text)
            except ValidationError:
                return WS_CLOSE_INVALID_MESSAGE, "invalid message"
            try:
                if isinstance(parsed, _InputMessage):
                    await self._write_input(parsed.data)
                elif isinstance(parsed, _PasswordMessage):
                    if self._submit_password is None:
                        return WS_CLOSE_INVALID_MESSAGE, "invalid message"
                    self._submit_password(
                        parsed.attempt, parsed.data.get_secret_value(), parsed.remember
                    )
                else:
                    self._resize(parsed.cols, parsed.rows)
            except ConflictError as exc:
                # agent_in_control 또는 terminal_exited
                with suppress(WebSocketDisconnect, RuntimeError, OSError):
                    await self._send({"type": "input_rejected", "reason": exc.code})
            except NotFoundError:
                return 1000, "terminal closed"  # 터미널이 방금 닫혔다
            finally:
                del parsed, text, message
