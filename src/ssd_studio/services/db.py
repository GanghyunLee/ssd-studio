"""Registered data sources and one-use SELECT drafts."""

import asyncio
from collections.abc import Callable
from functools import partial
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, SecretStr

from ssd_studio.errors import (
    ConflictError,
    InvalidRequestError,
    NotFoundError,
    StudioError,
    UnavailableError,
)
from ssd_studio.services import db_driver
from ssd_studio.services.credentials import DbCredentials
from ssd_studio.services.db_export import ExportApp, ExportFormat, ExportJob, ExportStatus
from ssd_studio.services.db_models import (
    DbCatalog,
    DbColumns,
    DbEngine,
    DbFavorite,
    DbFavoriteInput,
    DbIndexes,
    DbNetwork,
    DbParameter,
    DbRelations,
    DbResult,
    DbSchema,
    DbSourceEdit,
    DbSourceInput,
    DbSourceSettings,
    DbTabSnapshot,
    StoredDbFavorite,
    StoredDbSource,
    StoredDbTabs,
)
from ssd_studio.services.db_query import DbQuery, query_template
from ssd_studio.services.state import StateStore, StudioState

_TEST_TIMEOUT = 15


class DbSource(BaseModel):
    model_config = ConfigDict(frozen=True)
    id: str
    name: str
    engine: DbEngine
    tls: bool
    credential_status: Literal["saved", "session", "missing"]
    tabs: DbTabSnapshot | None = Field(
        default=None, repr=False, exclude_if=lambda value: value is None
    )
    tab_generation: int | None = Field(default=None, exclude_if=lambda value: value is None)
    oracle_scoped: bool = Field(default=False, exclude_if=lambda value: not value)


class DbDraft(BaseModel):
    model_config = ConfigDict(frozen=True)
    cancelled: bool = Field(default=False, exclude=True)
    id: str
    source_id: str
    sql: str
    input_sql: str | None = Field(default=None, exclude_if=lambda value: value is None)
    parameters: dict[str, DbParameter] | None = Field(
        default=None, repr=False, exclude_if=lambda value: value is None
    )
    export_format: ExportFormat | None = Field(default=None, exclude_if=lambda value: value is None)


class DbService:
    """Registry mutations stay on the event loop. Workers only see immutable snapshots."""

    def __init__(self, network: Callable[[DbSourceInput], DbNetwork], state: StateStore):
        self._network = network
        self._state = state
        self._credentials = DbCredentials(state.path)
        self._sources: dict[str, DbSourceInput] = {}
        self._session_passwords: set[str] = set()
        self._drafts: dict[str, DbDraft] = {}
        self._export_drafts: dict[str, DbDraft] = {}
        self._exports: dict[str, ExportJob] = {}
        self._export_tasks: set[asyncio.Task[None]] = set()
        self._queries: dict[tuple[str, str], db_driver.QueryCancellation] = {}
        self._waiting: dict[db_driver.QueryCancellation, asyncio.Task[Any]] = {}
        self._slots = asyncio.Semaphore(4)
        self._pending: dict[asyncio.Task[Any], DbSourceInput] = {}

    @property
    def has_active_work(self) -> bool:
        return bool(self._pending or self._export_tasks)

    @staticmethod
    def _source_id(source: StoredDbSource) -> str:
        return f"{source.id}-{source.revision}"

    def _view(self, source: StoredDbSource, saved_tabs: StoredDbTabs | None = None) -> DbSource:
        key = self._source_id(source)
        status: Literal["saved", "session", "missing"] = "missing"
        if key in self._session_passwords:
            status = "session"
        elif key in self._sources:
            status = "saved"
        else:
            try:
                if self._credentials.read(source) is not None:
                    status = "saved"
            except UnavailableError:
                pass
        return DbSource(
            id=key,
            name=source.name,
            engine=source.engine,
            tls=source.tls,
            credential_status=status,
            tabs=saved_tabs.tabs if saved_tabs else None,
            tab_generation=saved_tabs.generation if saved_tabs else None,
            oracle_scoped=source.oracle_scope is not None,
        )

    def list_sources(self) -> list[DbSource]:
        state = self._state.snapshot()
        tabs = {entry.source_id: entry for entry in state.db_tabs}
        return [
            self._view(source, tabs.get(self._source_id(source))) for source in state.db_sources
        ]

    def save_tabs(self, key: str, tabs: DbTabSnapshot | None, generation: int | None) -> int:
        self._stored(key)

        def mutate(state: StudioState) -> int:
            current = next((item for item in state.db_tabs if item.source_id == key), None)
            if generation != (current.generation if current else None):
                raise ConflictError("탭 복원 설정이 바뀌었습니다. 새로고침하세요.")
            if current:
                state.db_tabs.remove(current)
            # Retain the counter on disable so a delayed first enable cannot restore SQL.
            revision = (generation or 0) + 1
            state.db_tabs.append(StoredDbTabs(source_id=key, tabs=tabs, generation=revision))
            return revision

        return self._state.update(mutate)

    def _stored(self, key: str) -> StoredDbSource:
        for source in self._state.snapshot().db_sources:
            if self._source_id(source) == key:
                return source
        raise NotFoundError("DB 소스를 다시 선택하세요.")

    @staticmethod
    def _settings(source: DbSourceSettings) -> DbSourceSettings:
        return DbSourceSettings(**source.model_dump(include=set(DbSourceSettings.model_fields)))

    def source_settings(self, key: str) -> DbSourceSettings:
        return self._settings(self._stored(key))

    def register(self, source: DbSourceInput) -> DbSource:
        settings = self._settings(source)
        stored = StoredDbSource(id=uuid4().hex, revision=1, **settings.model_dump())
        self._persist(None, stored, source)
        return self._view(stored)

    def _edited_source(self, previous: StoredDbSource, edit: DbSourceEdit) -> DbSourceInput:
        if "tls" not in edit.model_fields_set:
            edit = edit.model_copy(update={"tls": previous.tls})
        password = edit.password
        if password is None:
            local = {"name", "oracle_scope"}
            if self._settings(previous).model_dump(exclude=local) != self._settings(
                edit
            ).model_dump(exclude=local):
                raise InvalidRequestError("접속 정보를 변경하면 비밀번호를 다시 입력하세요.")
            password = self._source(self._source_id(previous)).password
        return DbSourceInput(**self._settings(edit).model_dump(), password=password)

    async def test_edit(self, key: str, edit: DbSourceEdit) -> None:
        await self.test(self._edited_source(self._stored(key), edit))
        self._stored(key)

    def update_source(self, key: str, edit: DbSourceEdit) -> DbSource:
        previous = self._stored(key)
        source = self._edited_source(previous, edit)
        # Selection order is immaterial. Keep the stored order for the credential key.
        if (
            source.oracle_scope != previous.oracle_scope
            and source.scope_members() == previous.scope_members()
        ):
            source = source.model_copy(update={"oracle_scope": previous.oracle_scope})
        if self._settings(previous) == self._settings(source):
            try:
                unchanged = self._source(key) == source
            except (InvalidRequestError, UnavailableError):
                unchanged = False
            if unchanged and (edit.password is None or key not in self._session_passwords):
                saved = self._state.snapshot().db_tabs
                return self._view(previous, next((t for t in saved if t.source_id == key), None))
        stored = StoredDbSource(
            id=previous.id,
            revision=previous.revision + 1,
            **self._settings(source).model_dump(),
        )
        self._persist(previous, stored, source)
        return self._view(stored)

    def remove(self, key: str) -> None:
        self._persist(self._stored(key), None, None)

    def favorites(self, key: str) -> list[DbFavorite]:
        source = self._stored(key)
        return [
            item.favorite
            for item in self._state.snapshot().db_favorites
            if item.source_id == source.id
        ]

    def save_favorite(
        self, key: str, body: DbFavoriteInput, favorite_id: str | None = None
    ) -> DbFavorite:
        source = self._stored(key)
        favorite = DbFavorite(id=favorite_id or uuid4().hex, **body.model_dump())

        def mutate(state: StudioState) -> None:
            count = 0
            index = None
            for i, item in enumerate(state.db_favorites):
                if item.source_id != source.id:
                    continue
                count += 1
                current = item.favorite
                if current.id == favorite_id:
                    index = i
                elif (
                    current.name.casefold() == body.name.casefold()
                    and current.folder.casefold() == body.folder.casefold()
                ):
                    raise ConflictError("이 폴더에 같은 이름의 즐겨찾기가 있습니다.")
            record = StoredDbFavorite(source_id=source.id, favorite=favorite)
            if index is not None:
                state.db_favorites[index] = record
            elif favorite_id is not None:
                raise NotFoundError("즐겨찾기를 찾을 수 없습니다.")
            elif count >= 200:
                raise ConflictError("소스별로 즐겨찾기를 최대 200개까지 저장할 수 있습니다.")
            else:
                state.db_favorites.append(record)

        self._state.update(mutate)
        return favorite

    def remove_favorite(self, key: str, favorite_id: str) -> None:
        source = self._stored(key)

        def mutate(state: StudioState) -> None:
            for index, item in enumerate(state.db_favorites):
                if item.source_id == source.id and item.favorite.id == favorite_id:
                    state.db_favorites.pop(index)
                    return
            raise NotFoundError("즐겨찾기를 찾을 수 없습니다.")

        self._state.update(mutate)

    def _persist(
        self,
        previous: StoredDbSource | None,
        stored: StoredDbSource | None,
        source: DbSourceInput | None,
    ) -> None:
        previous_key = self._source_id(previous) if previous else None
        job = self._exports.get(previous_key) if previous_key else None
        if job and job.active:
            raise ConflictError("내보내기가 끝난 뒤 다시 시도하세요.")
        active = self._sources.get(previous_key) if previous_key else None
        if active is not None and any(current is active for current in self._pending.values()):
            raise ConflictError("사용 중인 DB 소스입니다. 작업이 끝난 뒤 다시 시도하세요.")

        removed: SecretStr | None = None
        saved = False

        def mutate(state: StudioState) -> None:
            nonlocal removed, saved
            sources = state.db_sources
            if stored and any(
                item.id != stored.id and item.name.casefold() == stored.name.casefold()
                for item in sources
            ):
                raise ConflictError("이미 등록된 소스 이름입니다.")
            index = sources.index(previous) if previous else len(sources)
            old_password = (
                self._credentials.read(previous)
                if previous and previous_key not in self._session_passwords
                else None
            )
            if stored and source:
                try:
                    self._credentials.save(stored, source.password)
                    saved = True
                except UnavailableError:
                    if old_password is not None:
                        raise
            if previous:
                if old_password is not None:
                    self._credentials.delete(previous)
                    removed = old_password
                sources.pop(index)
                state.db_tabs = [item for item in state.db_tabs if item.source_id != previous_key]
                if stored is None:
                    state.db_favorites = [
                        item for item in state.db_favorites if item.source_id != previous.id
                    ]
            if stored:
                sources.insert(index, stored)

        try:
            self._state.update(mutate)
        except Exception as exc:
            if previous and removed is not None:
                self._credentials.save(previous, removed)
            if stored and saved:
                self._credentials.delete(stored)
            if isinstance(exc, StudioError):
                raise
            raise UnavailableError("데이터 소스를 저장할 수 없습니다.") from None

        if previous_key is not None:
            self._sources.pop(previous_key, None)
            self._session_passwords.discard(previous_key)
            self._drafts = {k: v for k, v in self._drafts.items() if v.source_id != previous_key}
            self._export_drafts = {
                k: v for k, v in self._export_drafts.items() if v.source_id != previous_key
            }
            self._exports.pop(previous_key, None)
        if stored and source:
            key = self._source_id(stored)
            self._sources[key] = source
            if not saved:
                self._session_passwords.add(key)

    def _source(self, key: str) -> DbSourceInput:
        if key not in self._sources:
            stored = self._stored(key)
            password = self._credentials.read(stored)
            if password is None:
                raise InvalidRequestError("데이터 소스 편집에서 비밀번호를 입력하세요.")
            self._sources[key] = DbSourceInput(
                **self._settings(stored).model_dump(), password=password
            )
        return self._sources[key]

    async def _call[T](
        self,
        source: DbSourceInput,
        operation: Callable[[DbSourceInput, DbNetwork], T],
        *,
        export: ExportJob | None = None,
        query_key: tuple[str, str] | None = None,
    ) -> T:
        query = self._queries[query_key] if query_key else None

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
                if query:
                    self._waiting.pop(query, None)
                    query.check()
                if export is not None:
                    export.waiter = None
                return await asyncio.to_thread(run)

        def finished(task: asyncio.Task[T]) -> None:
            self._pending.pop(task, None)
            if query and query_key:
                self._waiting.pop(query, None)
                self._queries.pop(query_key, None)
            if not task.cancelled():
                task.exception()  # A disconnected client may no longer be awaiting it.

        task = asyncio.create_task(dispatch())
        if export is not None and not started:
            export.waiter = task
        if query and not started:
            self._waiting[query] = task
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
        try:
            async with asyncio.timeout(_TEST_TIMEOUT):
                await self._call(source, db_driver.test_connection)
        except TimeoutError:
            raise UnavailableError(
                "DB 연결 테스트가 제한 시간을 초과했습니다. 네트워크 설정과 포트를 확인하세요.",
                code="db_test_timeout",
            ) from None

    async def catalog(
        self, source_id: str, owner: str | None, search: str, offset: int, table_search: str
    ) -> DbCatalog:
        source = self._source(source_id)
        if source.engine != "oracle":
            raise InvalidRequestError("Oracle 소스에서만 스키마를 선택할 수 있습니다.")
        return await self._call(
            source,
            partial(
                db_driver.inspect_catalog,
                owner=owner,
                search=search,
                offset=offset,
                table_search=table_search,
            ),
        )

    async def schema(
        self, source_id: str, table: str | None, search: str | None = None
    ) -> DbSchema:
        if table is not None and search is not None:
            raise InvalidRequestError("테이블 목록을 조회할 때만 검색어를 입력하세요.")
        return await self._call(
            self._source(source_id), partial(db_driver.inspect_schema, table=table, search=search)
        )

    async def columns(self, source_id: str, search: str) -> DbColumns:
        if not search.strip() or len(search) > 256:
            raise InvalidRequestError("열 이름 검색어를 1~256자로 입력하세요.")
        return await self._call(
            self._source(source_id), partial(db_driver.inspect_columns, search=search)
        )

    async def column_names(
        self, source_id: str, terms: list[str], offset: int
    ) -> list[tuple[str, str]]:
        if not 1 <= len(terms) <= 12 or any(not t.strip() or len(t) > 128 for t in terms):
            raise InvalidRequestError("1~128자의 열 이름 검색어를 1~12개 입력하세요.")
        if offset < 0:
            raise InvalidRequestError("검색 시작 위치를 확인하세요.")
        return await self._call(
            self._source(source_id),
            partial(db_driver.inspect_column_names, terms=terms, offset=offset),
        )

    async def indexes(self, source_id: str, table: str) -> DbIndexes:
        if not table.strip() or len(table) > 257:
            raise InvalidRequestError("정확한 테이블 이름을 1~257자로 입력하세요.")
        return await self._call(
            self._source(source_id), partial(db_driver.inspect_indexes, table=table)
        )

    async def preview(self, source_id: str, table: str) -> DbDraft:
        sql = await self._call(self._source(source_id), partial(db_driver.preview_sql, table=table))
        try:
            return await self.draft(source_id, sql)
        except InvalidRequestError:
            raise InvalidRequestError(
                "이 테이블 이름은 읽기 전용 SQL 검증 규칙에서 허용하지 않아 미리볼 수 없습니다."
            ) from None

    async def relations(self, source_id: str, table: str | None = None) -> DbRelations:
        return await self._call(
            self._source(source_id), partial(db_driver.inspect_relations, table=table)
        )

    async def query(
        self,
        source_id: str,
        plan: DbQuery,
        *,
        export_format: ExportFormat | None = None,
    ) -> DbDraft:
        # The catalog query binds the table name and compares it exactly within the
        # source's current scope. Empty results reveal nothing about other tables.
        source = self._source(source_id)
        members = source.scope_members()
        if members is not None:
            owner, _, table = plan.table.partition(".")
            allowed = members.get(owner)
            if owner not in members or not table or (allowed is not None and table not in allowed):
                raise InvalidRequestError(
                    "선택한 스키마.테이블 이름을 확인하세요.", code="unknown_table"
                )
        schema = await self.schema(source_id, plan.table)
        sql, parameters = query_template(plan, schema, qualified=members is not None)
        return await self.draft(
            source_id,
            sql,
            export_format=export_format,
            parameters=parameters or None,
            structured=True,
        )

    async def draft(
        self,
        source_id: str,
        sql: str,
        *,
        export: bool = False,
        export_format: ExportFormat | None = None,
        parameters: dict[str, DbParameter] | None = None,
        structured: bool = False,
    ) -> DbDraft:
        source = self._source(source_id)
        if not sql.strip() or len(sql) > 16000:
            raise InvalidRequestError("SQL은 1~16,000자로 입력하세요.")
        try:
            validate = db_driver.validate_sql
            if parameters:
                validate = partial(validate, parameters=parameters)
            if source.oracle_scope is not None:
                validate = partial(validate, oracle_scope=source.oracle_scope)
            # Give the agent export-specific feedback before offering the grid draft.
            if export_format and not export:
                await asyncio.to_thread(validate, source.engine, sql, export=True)
            if export:
                validate = partial(validate, export=True)
            checked = await asyncio.to_thread(validate, source.engine, sql)
        except StudioError:
            raise
        except Exception:
            raise InvalidRequestError("SQL을 확인할 수 없습니다.") from None
        self._source(source_id)
        draft = DbDraft(
            id=uuid4().hex,
            source_id=source_id,
            sql=checked,
            input_sql=sql if structured or parameters or (not export and checked != sql) else None,
            parameters=parameters if structured else None,
            export_format=export_format,
        )
        drafts = self._export_drafts if export else self._drafts
        if len(drafts) >= 64:
            del drafts[next(iter(drafts))]
        drafts[draft.id] = draft
        return draft

    def get_draft(self, draft_id: str) -> DbDraft:
        if draft_id not in self._drafts:
            raise NotFoundError("초안이 만료되었거나 이미 실행되었습니다.")
        if self._drafts[draft_id].cancelled:
            raise ConflictError("조회를 취소했습니다.", code="db_query_cancelled")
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
        key = (source_id, draft_id)
        query = self._queries[key] = db_driver.QueryCancellation()
        try:
            result = await self._call(
                source,
                partial(
                    db_driver.execute_query, sql=draft.sql, include_plan=include_plan, cancel=query
                ),
                query_key=key,
            )
            query.check()
            return result
        except (StudioError, asyncio.CancelledError):
            query.check()
            raise

    async def cancel_query(self, source_id: str, draft_id: str) -> None:
        query = self._queries.get((source_id, draft_id))
        if not query:
            # The two HTTP requests may arrive out of order. Keep the marker in
            # the bounded draft registry until expiry, without retaining SQL.
            draft = self._drafts.get(draft_id)
            if draft and draft.source_id == source_id:
                self._drafts[draft_id] = DbDraft(
                    id=draft_id, source_id=source_id, sql="", cancelled=True
                )
                return
            raise NotFoundError("실행 중인 조회를 찾을 수 없습니다.")
        if query.requested.is_set():
            return
        query.requested.set()
        if waiter := self._waiting.get(query):
            waiter.cancel()
        else:
            await asyncio.to_thread(query.interrupt)

    def start_export(
        self, source_id: str, draft_id: str, *, confirmed: bool, format: ExportFormat, folder: str
    ) -> ExportStatus:
        if confirmed is not True:
            raise InvalidRequestError("데이터 소스와 내보내기 SQL을 확인하세요.")
        source = self._source(source_id)
        draft = self._export_drafts.get(draft_id)
        if draft is None or draft.source_id != source_id:
            raise ConflictError("선택한 소스의 내보내기 SQL을 다시 검토하세요.")
        current = self._exports.get(source_id)
        if current and current.active:
            raise ConflictError("이 소스에서 이미 내보내기가 진행 중입니다.")
        job = ExportJob(source_id, format, folder)
        del self._export_drafts[draft_id]
        self._exports[source_id] = job

        async def run() -> None:
            if job.stop.is_set():
                job.state = "cancelled"
                return
            try:
                job.path = await self._call(source, partial(job.run, sql=draft.sql), export=job)
                job.state = "completed"
            except asyncio.CancelledError:
                if not job.stop.is_set():
                    raise
                job.state = "cancelled"
            except StudioError as exc:
                if exc.code == "export_cancelled":
                    job.state = "cancelled"
                else:
                    job.state = "failed"
                    job.error = exc.message
            finally:
                job.waiter = None

        task = asyncio.create_task(run())
        self._export_tasks.add(task)
        task.add_done_callback(self._export_tasks.discard)
        return job.status()

    def export_status(self, source_id: str) -> ExportStatus | None:
        self._stored(source_id)
        job = self._exports.get(source_id)
        return job.status() if job else None

    def _export_job(self, job_id: str) -> ExportJob:
        for job in self._exports.values():
            if job.id == job_id:
                return job
        raise NotFoundError("내보내기 작업을 찾을 수 없습니다.")

    def cancel_export(self, job_id: str) -> ExportStatus:
        job = self._export_job(job_id)
        job.cancel()
        return job.status()

    async def open_export(self, job_id: str, app: ExportApp) -> None:
        await asyncio.to_thread(self._export_job(job_id).open_file, app)

    async def aclose(self) -> None:
        for job in self._exports.values():
            job.cancel()
        await asyncio.gather(*self._export_tasks, return_exceptions=True)
        await asyncio.gather(*self._pending, return_exceptions=True)
        self._sources.clear()
        self._session_passwords.clear()
        self._drafts.clear()
        self._export_drafts.clear()
        self._exports.clear()
