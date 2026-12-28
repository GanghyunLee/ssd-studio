"""Excel 결과는 대화나 모델 응답과 별도로 전송한다."""

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, ConfigDict, Field, model_validator

from ssd_studio.services.excel import (
    MAX_ROWS,
    ExcelPlan,
    ExcelResult,
    ExcelRun,
    ExcelService,
    HeaderRow,
    UndoInfo,
)
from ssd_studio.services.excel_scope import SheetPick


class _Selection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    book_id: str = Field(min_length=1, max_length=128)


class Inspect(_Selection):
    sheet: str | None = Field(default=None, min_length=1, max_length=255)
    header_row: HeaderRow | None = None
    header_index: HeaderRow | None = None
    selection_id: str | None = Field(default=None, min_length=1, max_length=128)

    @model_validator(mode="after")
    def check_sheet(self) -> "Inspect":
        if self.selection_id and self.header_index is None:
            raise ValueError("Specify a relative header for an imported selection")
        if self.header_index is not None and (self.header_row is not None or not self.sheet):
            raise ValueError("Specify one header mode and a worksheet")
        if self.header_row is not None and self.sheet is None:
            raise ValueError("Specify a sheet when selecting a header row")
        return self


class ApplyScope(_Selection):
    sheets: list[SheetPick] = Field(min_length=1)


class InspectSelection(_Selection):
    header_index: HeaderRow = 1


class ApplyResult(_Selection):
    result_id: str = Field(min_length=1, max_length=128)


class AutoApplyResult(ApplyResult):
    session_id: str = Field(min_length=1, max_length=128)
    run_id: str = Field(min_length=1, max_length=128)


class UndoRequest(_Selection):
    undo_id: str = Field(min_length=1, max_length=128)


def excel_router(service: ExcelService) -> APIRouter:
    router = APIRouter(prefix="/api/studio/excel")

    @router.get("/books")
    async def books() -> list[dict[str, str]]:
        return await service.books()

    @router.post("/inspect")
    async def inspect(body: Inspect) -> ExcelResult:
        if body.sheet and body.header_index is not None:
            return await service.inspect_header(
                body.book_id, body.sheet, body.header_index, body.selection_id
            )
        plan = ExcelPlan(
            action="sheets" if body.sheet is None else "columns",
            sheet=body.sheet,
            header_row=body.header_row,
        )
        return await service.plan(body.book_id, plan)

    @router.post("/scopes")
    async def apply_scope(body: ApplyScope, request: Request) -> dict[str, str]:
        scope_id = await service.create_scope(
            body.book_id, body.sheets, disconnected=request.is_disconnected
        )
        return {"scope_id": scope_id, "book_id": body.book_id}

    @router.post("/selection")
    async def selection(body: InspectSelection) -> ExcelResult:
        return await service.selection(body.book_id, body.header_index)

    @router.get("/results/{result_id}")
    async def result(
        result_id: str,
        offset: int = Query(0, ge=0),
        limit: int | None = Query(None, ge=1, le=MAX_ROWS),
    ) -> ExcelResult:
        return await service.result(result_id, offset=offset, limit=limit)

    @router.post("/insert")
    async def insert(body: ApplyResult) -> dict[str, bool | UndoInfo]:
        info = await service.apply(body.book_id, body.result_id, insert=True)
        return {"inserted": True, "undo": info}

    @router.post("/filter")
    async def apply_filter(body: ApplyResult) -> dict[str, bool | UndoInfo]:
        info = await service.apply(body.book_id, body.result_id, insert=False)
        return {"applied": True, "undo": info}

    @router.post("/auto-apply")
    async def auto_apply(body: AutoApplyResult) -> dict[str, UndoInfo]:
        run = ExcelRun(body.session_id, body.run_id)
        return {"undo": await service.auto_apply(body.book_id, body.result_id, run)}

    @router.get("/undo")
    async def latest_undo(
        book_id: str = Query(min_length=1, max_length=128),
    ) -> dict[str, UndoInfo | None]:
        return {"undo": await service.latest_undo(book_id)}

    @router.post("/undo")
    async def undo(body: UndoRequest) -> dict[str, UndoInfo | None]:
        return {"undo": await service.undo(body.book_id, body.undo_id)}

    return router
