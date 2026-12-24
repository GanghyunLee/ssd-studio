"""Authenticated DB Studio controls. Execution is only available here."""

from fastapi import APIRouter, Query, Response
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from ssd_studio.services.db import DbDraft, DbProfileView, DbService, DbSource
from ssd_studio.services.db_models import (
    DbColumns,
    DbIndexes,
    DbPassword,
    DbProfileInput,
    DbRelations,
    DbResult,
    DbSchema,
    DbSourceEdit,
    DbSourceInput,
)


class _Connect(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    revision: int = Field(ge=1, strict=True)
    password: DbPassword | None = Field(default=None, repr=False)
    save_password: StrictBool = False


class _Target(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_id: str


class _Schema(_Target):
    table: str | None = Field(default=None, min_length=1, max_length=256)
    search: str | None = Field(default=None, max_length=256)


class _Columns(_Target):
    search: str = Field(min_length=1, max_length=256)


class _Table(_Target):
    table: str = Field(min_length=1, max_length=256)


class _Draft(_Target):
    sql: str = Field(min_length=1, max_length=16000)


class _Execution(_Target):
    draft_id: str
    confirmed: StrictBool
    include_plan: StrictBool = False


def db_router(db: DbService) -> APIRouter:
    router = APIRouter(prefix="/api/studio/db")

    @router.get("/profiles")
    async def profiles(response: Response) -> list[DbProfileView]:
        response.headers["Cache-Control"] = "no-store"
        return db.list_profiles()

    @router.post("/profiles")
    async def create_profile(body: DbProfileInput) -> DbProfileView:
        return db.create_profile(body)

    @router.put("/profiles/{profile_id}")
    async def update_profile(
        profile_id: str, body: DbProfileInput, revision: int = Query(ge=1)
    ) -> DbProfileView:
        return db.update_profile(profile_id, revision, body)

    @router.delete("/profiles/{profile_id}", status_code=204)
    async def delete_profile(profile_id: str, revision: int = Query(ge=1)) -> Response:
        db.delete_profile(profile_id, revision)
        return Response(status_code=204)

    @router.post("/profiles/{profile_id}/connect")
    async def connect_profile(profile_id: str, body: _Connect) -> DbSource:
        return await db.connect_profile(
            profile_id, body.revision, body.password, save_password=body.save_password
        )

    @router.delete("/profiles/{profile_id}/credential", status_code=204)
    async def forget_password(profile_id: str, revision: int = Query(ge=1)) -> Response:
        db.forget_password(profile_id, revision)
        return Response(status_code=204)

    @router.get("/sources")
    async def sources() -> list[DbSource]:
        return db.list_sources()

    @router.post("/sources")
    async def register(body: DbSourceInput) -> DbSource:
        return db.register(body)

    @router.get("/sources/{source_id}")
    async def source_settings(source_id: str, response: Response) -> DbProfileInput:
        response.headers["Cache-Control"] = "no-store"
        return db.source_settings(source_id)

    @router.post("/sources/{source_id}/test")
    async def test_edit(source_id: str, body: DbSourceEdit) -> dict[str, bool]:
        await db.test_edit(source_id, body)
        return {"ok": True}

    @router.put("/sources/{source_id}")
    async def update_source(source_id: str, body: DbSourceEdit) -> DbSource:
        return db.update_source(source_id, body)

    @router.delete("/sources/{source_id}", status_code=204)
    async def remove(source_id: str) -> Response:
        db.remove(source_id)
        return Response(status_code=204)

    @router.post("/test")
    async def test(body: DbSourceInput) -> dict[str, bool]:
        await db.test(body)
        return {"ok": True}

    @router.post("/schema")
    async def schema(body: _Schema) -> DbSchema:
        return await db.schema(body.source_id, body.table, body.search)

    @router.post("/columns")
    async def columns(body: _Columns) -> DbColumns:
        return await db.columns(body.source_id, body.search)

    @router.post("/indexes")
    async def indexes(body: _Table) -> DbIndexes:
        return await db.indexes(body.source_id, body.table)

    @router.post("/preview")
    async def preview(body: _Table) -> DbDraft:
        return await db.preview(body.source_id, body.table)

    @router.post("/relations")
    async def relations(body: _Target) -> DbRelations:
        return await db.relations(body.source_id)

    @router.post("/drafts")
    async def draft(body: _Draft) -> DbDraft:
        return await db.draft(body.source_id, body.sql)

    @router.get("/drafts/{draft_id}")
    async def get_draft(draft_id: str) -> DbDraft:
        return db.get_draft(draft_id)

    @router.post("/execute")
    async def execute(body: _Execution) -> DbResult:
        return await db.execute(
            body.source_id, body.draft_id, confirmed=body.confirmed, include_plan=body.include_plan
        )

    return router
