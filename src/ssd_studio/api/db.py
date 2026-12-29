"""Authenticated DB Studio controls. Execution is only available here."""

from fastapi import APIRouter, Response
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from ssd_studio.services.db import DbDraft, DbService, DbSource
from ssd_studio.services.db_export import ExportApp, ExportFormat, ExportStatus
from ssd_studio.services.db_models import (
    DbCatalog,
    DbColumns,
    DbFavorite,
    DbFavoriteInput,
    DbIndexes,
    DbParameter,
    DbRelations,
    DbResult,
    DbSchema,
    DbSourceEdit,
    DbSourceInput,
    DbSourceSettings,
    DbTabSnapshot,
    OracleName,
)


class _Target(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_id: str


class _Tabs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tabs: DbTabSnapshot | None
    generation: int | None = Field(ge=1, strict=True)


class _Catalog(_Target):
    owner: OracleName | None = None
    search: str = Field(default="", max_length=128)
    table_search: str = Field(default="", max_length=128)
    offset: int = Field(default=0, ge=0, le=2_147_483_647, strict=True)


class _Schema(_Target):
    table: str | None = Field(default=None, min_length=1, max_length=257)
    search: str | None = Field(default=None, max_length=256)


class _Columns(_Target):
    search: str = Field(min_length=1, max_length=256)


class _Table(_Target):
    table: str = Field(min_length=1, max_length=257)


class _Draft(_Target):
    sql: str = Field(min_length=1, max_length=16000)
    parameters: dict[str, DbParameter] | None = Field(default=None, max_length=32)


class _Approval(_Target):
    draft_id: str
    confirmed: StrictBool


class _Execution(_Approval):
    include_plan: StrictBool = False


class _OpenExport(BaseModel):
    model_config = ConfigDict(extra="forbid")
    app: ExportApp


class _Export(_Approval):
    format: ExportFormat
    folder: str = Field(min_length=1, max_length=32767)


def db_router(db: DbService) -> APIRouter:
    router = APIRouter(prefix="/api/studio/db")

    @router.get("/sources")
    async def sources(response: Response) -> list[DbSource]:
        response.headers["Cache-Control"] = "no-store"
        return db.list_sources()

    @router.post("/sources")
    async def register(body: DbSourceInput) -> DbSource:
        return db.register(body)

    @router.get("/sources/{source_id}")
    async def source_settings(source_id: str, response: Response) -> DbSourceSettings:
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

    @router.put("/sources/{source_id}/tabs")
    async def save_tabs(source_id: str, body: _Tabs) -> dict[str, int]:
        return {"generation": db.save_tabs(source_id, body.tabs, body.generation)}

    @router.get("/sources/{source_id}/favorites")
    async def favorites(source_id: str, response: Response) -> list[DbFavorite]:
        response.headers["Cache-Control"] = "no-store"
        return db.favorites(source_id)

    @router.post("/sources/{source_id}/favorites")
    async def add_favorite(source_id: str, body: DbFavoriteInput) -> DbFavorite:
        return db.save_favorite(source_id, body)

    @router.put("/sources/{source_id}/favorites/{favorite_id}")
    async def edit_favorite(source_id: str, favorite_id: str, body: DbFavoriteInput) -> DbFavorite:
        return db.save_favorite(source_id, body, favorite_id)

    @router.delete("/sources/{source_id}/favorites/{favorite_id}", status_code=204)
    async def delete_favorite(source_id: str, favorite_id: str) -> Response:
        db.remove_favorite(source_id, favorite_id)
        return Response(status_code=204)

    @router.post("/test")
    async def test(body: DbSourceInput) -> dict[str, bool]:
        await db.test(body)
        return {"ok": True}

    @router.post("/catalog")
    async def catalog(body: _Catalog, response: Response) -> DbCatalog:
        response.headers["Cache-Control"] = "no-store"
        return await db.catalog(
            body.source_id, body.owner, body.search, body.offset, body.table_search
        )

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
        return await db.draft(body.source_id, body.sql, parameters=body.parameters)

    @router.get("/drafts/{draft_id}")
    async def get_draft(draft_id: str, response: Response) -> DbDraft:
        response.headers["Cache-Control"] = "no-store"
        return db.get_draft(draft_id)

    @router.post("/execute")
    async def execute(body: _Execution) -> DbResult:
        return await db.execute(
            body.source_id, body.draft_id, confirmed=body.confirmed, include_plan=body.include_plan
        )

    @router.post("/execute/{draft_id}/cancel", status_code=204)
    async def cancel_query(draft_id: str, body: _Target) -> Response:
        await db.cancel_query(body.source_id, draft_id)
        return Response(status_code=204)

    @router.post("/export-drafts")
    async def export_draft(body: _Draft) -> DbDraft:
        return await db.draft(body.source_id, body.sql, export=True, parameters=body.parameters)

    @router.post("/exports", status_code=202)
    async def start_export(body: _Export) -> ExportStatus:
        return db.start_export(
            body.source_id,
            body.draft_id,
            confirmed=body.confirmed,
            format=body.format,
            folder=body.folder,
        )

    @router.get("/sources/{source_id}/export")
    async def export_status(source_id: str, response: Response) -> ExportStatus | None:
        response.headers["Cache-Control"] = "no-store"
        return db.export_status(source_id)

    @router.post("/exports/{job_id}/cancel")
    async def cancel_export(job_id: str) -> ExportStatus:
        return db.cancel_export(job_id)

    @router.post("/exports/{job_id}/open", status_code=204)
    async def open_export(job_id: str, body: _OpenExport) -> None:
        await db.open_export(job_id, body.app)

    return router
