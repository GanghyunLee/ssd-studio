"""Persistent connection profiles, session sources and one-use SELECT drafts."""

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, SecretStr

from ssd_studio.errors import (
    ConflictError,
    InvalidRequestError,
    NotFoundError,
    StudioError,
    UnavailableError,
)
from ssd_studio.services import db_driver
from ssd_studio.services.db_credentials import CredentialStatus, DbCredentials
from ssd_studio.services.db_models import (
    DbColumns,
    DbEngine,
    DbIndexes,
    DbNetwork,
    DbProfile,
    DbProfileInput,
    DbRelations,
    DbResult,
    DbSchema,
    DbSourceEdit,
    DbSourceInput,
)
from ssd_studio.services.state import StateStore, StudioState

_TEST_TIMEOUT = 15


class DbProfileView(DbProfile):
    credential_status: CredentialStatus


class DbSource(BaseModel):
    model_config = ConfigDict(frozen=True)
    id: str
    name: str
    engine: DbEngine
    tls: bool
    profile_id: str | None


@dataclass(frozen=True, slots=True)
class _ActiveSource:
    public: DbSource
    settings: DbSourceInput


class DbDraft(BaseModel):
    model_config = ConfigDict(frozen=True)
    id: str
    source_id: str
    sql: str


class DbService:
    """Registry mutations stay on the event loop. Workers only see immutable snapshots."""

    def __init__(self, network: Callable[[DbSourceInput], DbNetwork], state: StateStore):
        self._network = network
        self._state = state
        self._credentials = DbCredentials(state.path)
        self._connecting: set[str] = set()
        self._sources: dict[str, _ActiveSource] = {}
        self._drafts: dict[str, DbDraft] = {}
        self._slots = asyncio.Semaphore(4)
        self._pending: dict[asyncio.Task[Any], DbSourceInput] = {}

    @property
    def has_active_work(self) -> bool:
        return bool(self._pending)

    def _view(self, profile: DbProfile) -> DbProfileView:
        return DbProfileView(
            **profile.model_dump(), credential_status=self._credentials.status(profile)
        )

    def list_profiles(self) -> list[DbProfileView]:
        return [self._view(p) for p in self._state.snapshot().db_profiles]

    def _profile(self, key: str, revision: int) -> DbProfile:
        for profile in self._state.snapshot().db_profiles:
            if profile.id == key:
                if profile.revision != revision:
                    raise ConflictError("연결 프로필이 변경되었습니다. 목록을 새로 고치세요.")
                return profile
        raise NotFoundError("연결 프로필을 찾을 수 없습니다.")

    def create_profile(self, spec: DbProfileInput) -> DbProfileView:
        profile = DbProfile(id=uuid4().hex, revision=1, **spec.model_dump())
        self._persist(None, profile)
        return self._view(profile)

    def update_profile(self, key: str, revision: int, spec: DbProfileInput) -> DbProfileView:
        previous = self._profile(key, revision)
        if previous.model_dump(exclude={"id", "revision"}) == spec.model_dump():
            return self._view(previous)
        profile = DbProfile(id=key, revision=revision + 1, **spec.model_dump())
        self._persist(previous, profile)
        return self._view(profile)

    def delete_profile(self, key: str, revision: int) -> None:
        self._persist(self._profile(key, revision), None)

    def _active_id(self, profile_id: str) -> str | None:
        return next(
            (k for k, s in self._sources.items() if s.public.profile_id == profile_id), None
        )

    def _persist(self, previous: DbProfile | None, profile: DbProfile | None) -> None:
        active = self._active_id(previous.id) if previous else None
        if active:
            self._check_idle(active)

        # Keep the source and drafts intact until both stores have committed.
        removed: SecretStr | None = None

        def mutate(state: StudioState) -> None:
            nonlocal removed
            profiles = state.db_profiles
            if profile and any(
                p.id != profile.id and p.name.casefold() == profile.name.casefold()
                for p in profiles
            ):
                raise ConflictError("이미 저장된 프로필 이름입니다.")
            if previous:
                index = profiles.index(previous)
                profiles.pop(index)
                password = self._credentials.read(previous)
                if password is not None:
                    self._credentials.delete(previous)
                    removed = password
            else:
                index = len(profiles)
            if profile:
                profiles.insert(index, profile)

        try:
            self._state.update(mutate)
        except Exception as exc:
            if previous and removed is not None:
                self._credentials.save(previous, removed)
            if isinstance(exc, StudioError):
                raise
            raise UnavailableError("연결 프로필을 저장할 수 없습니다.") from None
        if active:
            self.remove(active)

    def forget_password(self, key: str, revision: int) -> None:
        profile = self._profile(key, revision)
        self._check_connecting(key)
        self._credentials.delete(profile)

    def _check_connecting(self, key: str) -> None:
        if key in self._connecting:
            raise ConflictError("연결 중입니다. 작업이 끝난 뒤 다시 시도하세요.")

    async def connect_profile(
        self, key: str, revision: int, password: SecretStr | None, *, save_password: bool
    ) -> DbSource:
        profile = self._profile(key, revision)
        self._check_connecting(key)
        active = self._active_id(key)
        self._check_source_name(profile.name, active)
        if active:
            self._check_idle(active)
        if password is None:
            if save_password:
                raise InvalidRequestError("저장할 비밀번호를 입력하세요.")
            password = self._credentials.read(profile)
            if password is None:
                raise InvalidRequestError("저장된 비밀번호가 없습니다. 비밀번호를 입력하세요.")
        source = DbSourceInput(**profile.model_dump(exclude={"id", "revision"}), password=password)
        self._connecting.add(key)
        try:
            await self.test(source)
        finally:
            self._connecting.remove(key)

        # Other windows can edit/delete a profile or use its old source during the test.
        self._profile(key, revision)
        if self._active_id(key) != active:
            raise ConflictError("활성 소스가 변경되었습니다. 목록을 새로 고치세요.")
        self._check_source_name(source.name, active)
        if active:
            self._check_idle(active)
        if save_password:
            self._credentials.save(profile, password)
        if active:
            self.remove(active)
        return self._activate(source, key)

    def list_sources(self) -> list[DbSource]:
        return [s.public for s in self._sources.values()]

    def _check_source_name(self, name: str, replacing: str | None = None) -> None:
        if any(
            k != replacing and s.public.name.casefold() == name.casefold()
            for k, s in self._sources.items()
        ):
            raise ConflictError("이미 등록된 소스 이름입니다.")

    def register(self, source: DbSourceInput) -> DbSource:
        self._check_source_name(source.name)
        return self._activate(source, None)

    def _session_source(self, key: str) -> DbSourceInput:
        source = self._source(key)
        if self._sources[key].public.profile_id is not None:
            raise ConflictError("연결 프로필에서 접속 정보를 편집하세요.")
        return source

    def source_settings(self, key: str) -> DbProfileInput:
        source = self._session_source(key)
        return DbProfileInput(**source.model_dump(include=set(DbProfileInput.model_fields)))

    def _edited_source(self, key: str, edit: DbSourceEdit) -> DbSourceInput:
        current = self._session_source(key)
        if edit.password is not None:
            return DbSourceInput(**edit.model_dump())
        # Never forward a session password to a changed destination or TLS mode.
        exclude = {"name", "password"}
        if current.password and current.model_dump(exclude=exclude) != edit.model_dump(
            exclude=exclude
        ):
            raise InvalidRequestError("접속 정보를 변경하면 비밀번호를 다시 입력하세요.")
        return DbSourceInput(**edit.model_dump(exclude={"password"}), password=current.password)

    async def test_edit(self, key: str, edit: DbSourceEdit) -> None:
        await self.test(self._edited_source(key, edit))

    def update_source(self, key: str, edit: DbSourceEdit) -> DbSource:
        source = self._edited_source(key, edit)
        if source == self._source(key):
            return self._sources[key].public
        self._check_source_name(source.name, key)
        self.remove(key)
        return self._activate(source, None)

    def _activate(self, source: DbSourceInput, profile_id: str | None) -> DbSource:
        public = DbSource(
            id=uuid4().hex,
            name=source.name,
            engine=source.engine,
            tls=source.tls,
            profile_id=profile_id,
        )
        self._sources[public.id] = _ActiveSource(public, source)
        return public

    def _source(self, key: str) -> DbSourceInput:
        if key not in self._sources:
            raise NotFoundError("DB 소스를 다시 선택하세요.")
        return self._sources[key].settings

    def _check_idle(self, key: str) -> None:
        source = self._source(key)
        if any(active is source for active in self._pending.values()):
            raise ConflictError("사용 중인 DB 소스입니다. 작업이 끝난 뒤 다시 시도하세요.")

    def remove(self, key: str) -> None:
        self._check_idle(key)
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
        try:
            async with asyncio.timeout(_TEST_TIMEOUT):
                await self._call(source, db_driver.test_connection)
        except TimeoutError:
            raise UnavailableError(
                "DB 연결 테스트가 제한 시간을 초과했습니다. 네트워크 설정과 포트를 확인하세요.",
                code="db_test_timeout",
            ) from None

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

    async def indexes(self, source_id: str, table: str) -> DbIndexes:
        if not table.strip() or len(table) > 256:
            raise InvalidRequestError("정확한 테이블 이름을 1~256자로 입력하세요.")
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
