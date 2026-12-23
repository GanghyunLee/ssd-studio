"""Authenticated DB Studio controls. Execution is only available here."""

from fastapi import APIRouter, Response
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from ssd_studio.services.db import DbDraft, DbService, DbSource
from ssd_studio.services.db_models import DbRelations, DbResult, DbSchema, DbSourceInput


class _Target(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_id: str


class _Schema(_Target):
    table: str | None = Field(default=None, min_length=1, max_length=256)


class _Draft(_Target):
    sql: str = Field(min_length=1, max_length=16000)


class _Execution(_Target):
    draft_id: str
    confirmed: StrictBool
    include_plan: StrictBool = False


def db_router(db: DbService) -> APIRouter:
    router = APIRouter(prefix="/api/studio/db")

    @router.get("/sources")
    async def sources() -> list[DbSource]:
        return db.list_sources()

    @router.post("/sources")
    async def register(body: DbSourceInput) -> DbSource:
        return db.register(body)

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
        return await db.schema(body.source_id, body.table)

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
