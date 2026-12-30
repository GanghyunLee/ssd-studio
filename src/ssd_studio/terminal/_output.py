"""PTY 출력 수집과 구독자별 이벤트 전달 (docs 5)."""

from __future__ import annotations

import asyncio
import logging
import threading
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from ssd_studio.models import Terminal
from ssd_studio.terminal.pty import PtyProcess

if TYPE_CHECKING:
    from ssd_studio.terminal.session import TerminalSession

logger = logging.getLogger(__name__)

_OUTPUT_MERGE_CHARS = 65_536
_PUMP_HIGH_WATER = 1 << 20  # 루프가 처리하지 못한 출력이 이만큼 쌓이면 reader를 멈춘다
_PUMP_SLICE = 16 * 1024  # 짧은 줄이 쏟아질 때도 입력과 WebSocket 처리가 끼어들 수 있게 한다.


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


class OutputPump:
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
