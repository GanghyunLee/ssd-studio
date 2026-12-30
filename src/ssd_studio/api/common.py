"""Shared request validation and cancellation for Studio routes."""

import asyncio

from fastapi import Request
from pydantic import BaseModel, ConfigDict


class StudioRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")


async def first_finished(first: asyncio.Task[object], second: asyncio.Task[object]) -> bool:
    """Prefer the first task on ties. Join both even if the request itself is cancelled."""
    try:
        done, _ = await asyncio.wait((first, second), return_when=asyncio.FIRST_COMPLETED)
        return first in done
    finally:
        first.cancel()
        second.cancel()
        await asyncio.gather(first, second, return_exceptions=True)


async def disconnected(request: Request, body_finished: asyncio.Event | None = None) -> None:
    # Never compete with a streaming upload for request.receive().
    if body_finished is not None:
        await body_finished.wait()
    while (await request.receive())["type"] != "http.disconnect":
        pass
