"""Session-local data sources and one-use, source-bound SELECT drafts."""

import asyncio
from collections.abc import Callable
from functools import partial
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, ConfigDict

from ssd_studio.errors import (
    ConflictError,
    InvalidRequestError,
    NotFoundError,
    StudioError,
    UnavailableError,
)
from ssd_studio.services import db_driver
from ssd_studio.services.db_models import (
    DbEngine,
    DbNetwork,
    DbRelations,
    DbResult,
    DbSchema,
    DbSourceInput,
)


class DbSource(BaseModel):
    id: str
    name: str
    engine: DbEngine
    tls: bool


class DbDraft(BaseModel):
    model_config = ConfigDict(frozen=True)
    id: str
    source_id: str
    sql: str


class DbService:
    """Registry mutations stay on the event loop. Workers only see immutable snapshots."""

    def __init__(self, network: Callable[[DbSourceInput], DbNetwork]):
        self._network = network
        self._sources: dict[str, DbSourceInput] = {}
        self._drafts: dict[str, DbDraft] = {}
        self._slots = asyncio.Semaphore(4)
        self._pending: dict[asyncio.Task[Any], DbSourceInput] = {}

    @property
    def has_active_work(self) -> bool:
        return bool(self._pending)

    def list_sources(self) -> list[DbSource]:
        return [self._public(key, value) for key, value in self._sources.items()]

    @staticmethod
    def _public(key: str, value: DbSourceInput) -> DbSource:
        return DbSource(id=key, name=value.name, engine=value.engine, tls=value.tls)

    def register(self, source: DbSourceInput) -> DbSource:
        if any(row.name.casefold() == source.name.casefold() for row in self._sources.values()):
            raise ConflictError("이미 등록된 소스 이름입니다.")
        key = uuid4().hex
        self._sources[key] = source
        return self._public(key, source)

    def _source(self, key: str) -> DbSourceInput:
        if key not in self._sources:
            raise NotFoundError("DB 소스를 다시 선택하세요.")
        return self._sources[key]

    def remove(self, key: str) -> None:
        source = self._source(key)
        if any(active is source for active in self._pending.values()):
            raise ConflictError("사용 중인 DB 소스입니다. 작업이 끝난 뒤 제거하세요.")
        del self._sources[key]
        self._drafts = {k: v for k, v in self._drafts.items() if v.source_id != key}

    async def _call[T](
        self, source: DbSourceInput, operation: Callable[[DbSourceInput, DbNetwork], T]
    ) -> T:
        def run() -> T:
            try:
                network = self._network(source)
            except Exception:
                raise UnavailableError("프록시 또는 인증서 설정을 확인하세요.") from None
            try:
                return operation(source, network)
            except StudioError:
                raise
            except Exception:
                raise UnavailableError("DB 연결 또는 조회에 실패했습니다.") from None

        started = False

        async def dispatch() -> T:
            nonlocal started
            async with self._slots:
                started = True
                return await asyncio.to_thread(run)

        def finished(task: asyncio.Task[T]) -> None:
            self._pending.pop(task, None)
            if not task.cancelled():
                task.exception()  # A disconnected client may no longer be awaiting it.

        task = asyncio.create_task(dispatch())
        self._pending[task] = source
        task.add_done_callback(finished)
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            # The worker owns the connection until rollback and close.
            if not started:
                task.cancel()
            raise

    async def test(self, source: DbSourceInput) -> None:
        await self._call(source, db_driver.test_connection)

    async def schema(self, source_id: str, table: str | None) -> DbSchema:
        return await self._call(
            self._source(source_id), partial(db_driver.inspect_schema, table=table)
        )

    async def relations(self, source_id: str) -> DbRelations:
        return await self._call(self._source(source_id), db_driver.inspect_relations)

    async def draft(self, source_id: str, sql: str) -> DbDraft:
        source = self._source(source_id)
        if not sql.strip() or len(sql) > 16000:
            raise InvalidRequestError("SQL은 1~16,000자로 입력하세요.")
        try:
            checked = await asyncio.to_thread(db_driver.validate_sql, source.engine, sql)
        except StudioError:
            raise
        except Exception:
            raise InvalidRequestError("SQL을 확인할 수 없습니다.") from None
        self._source(source_id)
        draft = DbDraft(id=uuid4().hex, source_id=source_id, sql=checked)
        if len(self._drafts) >= 64:
            del self._drafts[next(iter(self._drafts))]
        self._drafts[draft.id] = draft
        return draft

    def get_draft(self, draft_id: str) -> DbDraft:
        if draft_id not in self._drafts:
            raise NotFoundError("초안이 만료되었거나 이미 실행되었습니다.")
        return self._drafts[draft_id]

    async def execute(
        self, source_id: str, draft_id: str, *, confirmed: bool, include_plan: bool = False
    ) -> DbResult:
        if confirmed is not True:
            raise InvalidRequestError("소스와 SQL을 확인하세요.")
        source = self._source(source_id)
        draft = self.get_draft(draft_id)
        if draft.source_id != source_id:
            raise ConflictError("초안과 선택한 DB 소스가 다릅니다.")
        del self._drafts[draft_id]
        return await self._call(
            source, partial(db_driver.execute_query, sql=draft.sql, include_plan=include_plan)
        )

    async def aclose(self) -> None:
        await asyncio.gather(*self._pending, return_exceptions=True)
        self._sources.clear()
        self._drafts.clear()
