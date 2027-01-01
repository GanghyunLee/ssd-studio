"""One Studio workspace history across the existing provider SQLite files."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from pathlib import Path

from agent_core import Principal, Session, SessionSummary, SQLiteSessionStore

# A transcript is read through its original mount or from the parent chat after a switch.
transcript_parent: ContextVar[str | None] = ContextVar("transcript_parent", default=None)


class WorkspaceHistory:
    """Keep each session in its original file, including after a provider is removed."""

    def __init__(
        self, directory: Path, open_store: Callable[[Path], Awaitable[SQLiteSessionStore]]
    ) -> None:
        self._directory = directory
        self._open = open_store
        self._lock = asyncio.Lock()
        self._files: dict[Path, SQLiteSessionStore] = {}
        self._loaded = False

    async def for_provider(self, filename: str) -> ProviderSessions:
        async with self._lock:
            path = self._directory / filename
            if path not in self._files:
                self._files[path] = await self._open(path)
            return ProviderSessions(self, self._files[path])

    def _existing(self) -> list[Path]:
        return [
            path
            for path in self._directory.iterdir()
            if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,39}(?:\.codex)?\.sqlite3", path.name)
            and not path.is_symlink()
            and path.is_file()
        ]

    async def stores(self) -> tuple[SQLiteSessionStore, ...]:
        async with self._lock:
            if not self._loaded:
                for path in await asyncio.to_thread(self._existing):
                    if path not in self._files:
                        self._files[path] = await self._open(path)
                self._loaded = True
            return tuple(self._files.values())


class ProviderSessions:
    def __init__(self, history: WorkspaceHistory, home: SQLiteSessionStore) -> None:
        self._history = history
        self._home = home

    async def create(self, principal: Principal) -> Session:
        return await self._home.create(principal)

    async def get(self, session_id: str) -> Session | None:
        session = await self._home.get(session_id)
        if session is not None:
            return session
        for store in await self._history.stores():
            if store is not self._home and (session := await store.get(session_id)) is not None:
                if (
                    session.delegation
                    and session.delegation.parent_session_id != transcript_parent.get()
                ):
                    return None
                return session
        return None

    async def _owner(self, session_id: str) -> SQLiteSessionStore:
        if await self._home.get_access(session_id) is not None:
            return self._home
        for store in await self._history.stores():
            if store is not self._home and await store.get_access(session_id) is not None:
                return store
        # Worktree continuations and delegated transcripts start with save(), not create().
        return self._home

    async def save(self, session: Session) -> None:
        store = await self._owner(session.id)
        await store.save(session)

    async def consume_continuation(self, session: Session) -> None:
        store = await self._owner(session.id)
        await store.consume_continuation(session)

    async def checkpoint_cost(self, session: Session, total: float) -> None:
        store = await self._owner(session.id)
        await store.checkpoint_cost(session, total)

    async def delete(self, session_id: str) -> None:
        store = await self._owner(session_id)
        await store.delete(session_id)

    async def list(self, principal: Principal, *, limit: int) -> list[SessionSummary]:
        entries: list[SessionSummary] = []
        for store in await self._history.stores():
            entries.extend(await store.list(principal, limit=limit))
        entries.sort(key=lambda item: (item.updated_at, item.id), reverse=True)
        return entries[: max(0, limit)]
