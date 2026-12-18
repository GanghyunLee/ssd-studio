from __future__ import annotations

import asyncio
import threading

from ssd_studio.services.events import EventBus


async def test_publish_reaches_all_subscribers() -> None:
    bus = EventBus()
    with bus.subscribe() as first, bus.subscribe() as second:
        bus.publish({"type": "projects_changed"})
        assert await anext(first) == {"type": "projects_changed"}
        assert await anext(second) == {"type": "projects_changed"}
    assert bus.subscriber_count == 0


async def test_publish_from_another_thread() -> None:
    bus = EventBus()
    with bus.subscribe() as sub:
        thread = threading.Thread(target=bus.publish, args=({"type": "terminals_changed"},))
        thread.start()
        thread.join()
        event = await asyncio.wait_for(anext(sub), 5)
        assert event == {"type": "terminals_changed"}


async def test_slow_subscriber_is_dropped_without_blocking_publisher() -> None:
    bus = EventBus(queue_size=2)
    slow = bus.subscribe()
    fast = bus.subscribe()
    for index in range(5):
        bus.publish({"type": "x", "n": index})  # 블로킹되면 테스트가 멈춘다
        assert await anext(fast) == {"type": "x", "n": index}
    assert slow.dropped
    assert [event async for event in slow] == []
    assert bus.subscriber_count == 1
    fast.close()


async def test_close_ends_iteration() -> None:
    bus = EventBus()
    sub = bus.subscribe()
    bus.publish({"type": "a"})
    bus.close()
    assert [event async for event in sub] == []
    bus.publish({"type": "b"})  # 구독자가 없어도 오류가 없다


def test_publish_without_loop_or_subscribers() -> None:
    EventBus().publish({"type": "noop"})
