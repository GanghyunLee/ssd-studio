"""프로세스 내부 상태 변경 알림.

이벤트는 "목록을 다시 조회하라"는 힌트일 뿐이므로 유실을 허용한다. 느린 구독자의 큐가 차면 그
구독을 끊고(반복이 끝난다) 발행자는 절대 기다리지 않는다. 구독자는 다시 구독하고 목록을 새로
조회하면 된다.

스레드 안전성: 구독은 이벤트 루프 안에서 만들고, 각 구독은 자기 루프를 기억한다. `publish()`는
어느 스레드에서 불러도 된다. 같은 루프 스레드에서 부르면 즉시 큐에 넣고, 다른 스레드(터미널 PTY
리더 등)에서 부르면 `loop.call_soon_threadsafe`로 그 루프에 전달을 맡긴다.
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import AsyncIterator
from types import TracebackType
from typing import Any

Event = dict[str, Any]


class Subscription:
    def __init__(self, bus: EventBus, loop: asyncio.AbstractEventLoop, maxsize: int) -> None:
        self._bus = bus
        self._loop = loop
        self._queue: asyncio.Queue[Event | None] = asyncio.Queue(maxsize)
        self._closed = False
        self.dropped = False  # 큐가 넘쳐 끊겼는지

    def __aiter__(self) -> AsyncIterator[Event]:
        return self

    async def __anext__(self) -> Event:
        if self._closed and self._queue.empty():
            raise StopAsyncIteration
        item = await self._queue.get()
        if item is None:
            raise StopAsyncIteration
        return item

    def close(self) -> None:
        """구독을 해제한다. 루프 스레드에서 호출한다."""
        self._bus._remove(self)
        self._finish()

    def __enter__(self) -> Subscription:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    def _offer(self, event: Event) -> None:
        if self._closed:
            return
        try:
            self._queue.put_nowait(event)
        except asyncio.QueueFull:
            self.dropped = True
            self._bus._remove(self)
            self._finish()

    def _finish(self) -> None:
        if self._closed:
            return
        self._closed = True
        # 대기 중인 소비자를 깨우려면 종료 표시가 들어갈 자리가 있어야 한다.
        while not self._queue.empty():
            self._queue.get_nowait()
        self._queue.put_nowait(None)


class EventBus:
    def __init__(self, *, queue_size: int = 256) -> None:
        self._queue_size = queue_size
        self._lock = threading.Lock()
        self._subscriptions: list[Subscription] = []

    def subscribe(self) -> Subscription:
        """실행 중인 이벤트 루프 안에서 호출한다."""
        sub = Subscription(self, asyncio.get_running_loop(), self._queue_size)
        with self._lock:
            self._subscriptions.append(sub)
        return sub

    def publish(self, event: Event) -> None:
        """`{"type": ...}` 이벤트를 모든 구독자에게 보낸다. 어느 스레드에서든 호출할 수 있다."""
        with self._lock:
            subscriptions = list(self._subscriptions)
        try:
            running: asyncio.AbstractEventLoop | None = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        for sub in subscriptions:
            payload = dict(event)
            if sub._loop is running:
                sub._offer(payload)
                continue
            try:
                sub._loop.call_soon_threadsafe(sub._offer, payload)
            except RuntimeError:
                # 루프가 이미 닫혔다. 그 구독자는 더 받을 수 없다.
                self._remove(sub)

    def close(self) -> None:
        """모든 구독을 끝낸다. 서버 종료 시 루프 스레드에서 호출한다."""
        with self._lock:
            subscriptions, self._subscriptions = self._subscriptions, []
        for sub in subscriptions:
            if sub._loop.is_closed():
                continue
            try:
                running = asyncio.get_running_loop()
            except RuntimeError:
                running = None
            if sub._loop is running:
                sub._finish()
            else:
                sub._loop.call_soon_threadsafe(sub._finish)

    @property
    def subscriber_count(self) -> int:
        with self._lock:
            return len(self._subscriptions)

    def _remove(self, sub: Subscription) -> None:
        with self._lock:
            if sub in self._subscriptions:
                self._subscriptions.remove(sub)
