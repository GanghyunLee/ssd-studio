"""Excel 계획 검증, 조회와 명시적 문서 변경. COM과 결과 캐시는 한 STA에서만 쓴다."""

from __future__ import annotations

import asyncio
import os
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from threading import Event
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

from ssd_studio.errors import (
    ConflictError,
    InvalidRequestError,
    NotFoundError,
    StudioError,
    UnavailableError,
)
from ssd_studio.services.excel_columns import MAX_RESULT_COLUMNS
from ssd_studio.services.excel_com import ExcelCom
from ssd_studio.services.excel_port import ExcelPort
from ssd_studio.services.excel_preview import MAX_POINTS as MAX_POINTS
from ssd_studio.services.excel_preview import ExcelResult as ExcelResult
from ssd_studio.services.excel_preview import ExcelRun as ExcelRun
from ssd_studio.services.excel_preview import (
    Preview,
    header_preview,
    scoped_preview,
    search_metadata,
    sheet_preview,
)
from ssd_studio.services.excel_query import Condition as Condition
from ssd_studio.services.excel_query import ExcelPlan as ExcelPlan
from ssd_studio.services.excel_query import HeaderRow as HeaderRow
from ssd_studio.services.excel_query import number
from ssd_studio.services.excel_rows import MAX_ROWS as MAX_ROWS
from ssd_studio.services.excel_scope import Binding, ExcelScopes, Scope, SheetPick, scope_indices

MAX_RESULTS = 16
MAX_CHANGES = 16


class UndoInfo(BaseModel):
    model_config = ConfigDict(frozen=True)
    undo_id: str = Field(default_factory=lambda: uuid4().hex)
    book_id: str
    sheet: str
    action: Literal["filter", "clear_filter", "chart"]
    result_id: str


@dataclass(eq=False)
class _Change:
    info: UndoInfo
    sheet_identity: object
    change: object


def _pin_header(
    book_id: str, plan: ExcelPlan, header: Preview, column_scope: list[str] | None
) -> tuple[str, ExcelPlan, list[int] | None]:
    pin = header.result.sheet
    if (
        not header.is_sheet_header
        or not pin
        or not header.layout
        or header.result.book_id != book_id
    ):
        raise ConflictError("선택한 통합 문서의 원본 헤더를 다시 확인하세요.")
    if column_scope is not None and not 1 <= len(column_scope) <= MAX_RESULT_COLUMNS:
        raise InvalidRequestError(f"조회할 열을 1~{MAX_RESULT_COLUMNS}개 선택하세요.")
    scope = scope_indices(header.layout, column_scope) if column_scope is not None else None
    if plan.sheet is not None and plan.sheet != pin:
        raise InvalidRequestError("선택한 헤더의 시트만 지정할 수 있습니다.")
    row = header.layout.header_row
    if plan.header_row is not None and plan.header_row != row:
        raise InvalidRequestError("선택한 헤더의 행 번호와 다릅니다.")
    if plan.action in ("filter", "clear_filter"):
        if not row:
            raise InvalidRequestError("헤더가 없는 표에는 Excel 필터를 적용할 수 없습니다.")
        if header.layout.selection and row == header.layout.bottom:
            raise InvalidRequestError("필터를 적용하려면 헤더 아래 데이터 행을 선택하세요.")
    if plan.action != "sheets":
        plan = plan.model_copy(update={"sheet": pin, "header_row": row})
    return pin, plan, scope


class ExcelService:
    def __init__(self, factory: Callable[[], ExcelPort] = ExcelCom):
        self._automation = os.getenv("SSD_STUDIO_EXCEL_AUTOMATION", "1") == "1"
        self._export = os.getenv("SSD_STUDIO_EXCEL_EXPORT", "1") == "1"
        self._factory = factory
        self._worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="excel-sta")
        self._port: ExcelPort | None = None
        self._results: OrderedDict[str, Preview] = OrderedDict()
        # Intermediate sheets/columns probes should not displace data tabs.
        self._metadata: OrderedDict[str, Preview] = OrderedDict()
        self._changes: list[_Change] = []
        self._scopes = ExcelScopes()

    def check_policy(self) -> None:
        if not self._automation:
            raise UnavailableError(
                "서버 시작 설정에서 Excel 자동화가 차단되어 있습니다 (SSD_STUDIO_EXCEL_AUTOMATION)."
            )
        if not self._export:
            raise UnavailableError(
                "서버 시작 설정에서 Studio로 Excel 데이터를 가져오는 기능이 차단되어 있습니다 "
                "(SSD_STUDIO_EXCEL_EXPORT)."
            )

    async def _call[T](self, operation: Callable[[ExcelPort], T]) -> T:
        self.check_policy()

        def execute() -> T:
            try:
                if self._port is None:
                    self._port = self._factory()
                return operation(self._port)
            except StudioError as error:
                # Keep worker frames containing COM references on their owning STA.
                failure = error.with_traceback(None)
            except RuntimeError as error:
                failure = UnavailableError(str(error))
            raise failure

        return await asyncio.get_running_loop().run_in_executor(self._worker, execute)

    async def books(self) -> list[dict[str, str]]:
        return await self._call(lambda port: port.books())

    async def selection(self, book_id: str, header_index: int = 1) -> ExcelResult:
        def inspect(port: ExcelPort) -> ExcelResult:
            sheet, identity, layout = port.selection(book_id, header_index)
            if not layout.selection or port.sheet_identity(book_id, sheet) != identity:
                raise ConflictError("선택한 시트가 변경됐습니다. 범위를 다시 가져오세요.")
            return self._cache(header_preview(book_id, sheet, layout, identity))

        return await self._call(inspect)

    async def inspect_header(
        self, book_id: str, sheet: str, header_index: int, selection_id: str | None
    ) -> ExcelResult:
        def inspect(port: ExcelPort) -> ExcelResult:
            selection = None
            if selection_id is not None:
                header = self._scopes.header(book_id, sheet, selection_id)
                header.verify(port)
                selection = header.layout.selection
                if not selection:
                    raise ConflictError("가져온 Excel 선택 범위를 확인하세요.")
            identity = port.sheet_identity(book_id, sheet)
            layout = port.headers(book_id, sheet, header_index=header_index, selection=selection)
            if identity != port.sheet_identity(book_id, sheet) or layout.selection != selection:
                raise ConflictError("선택한 시트나 범위가 변경됐습니다.")
            return self._cache(header_preview(book_id, sheet, layout, identity))

        return await self._call(inspect)

    async def create_scope(
        self,
        book_id: str,
        picks: list[SheetPick],
        *,
        disconnected: Callable[[], Awaitable[bool]] | None = None,
    ) -> str:
        if len({pick.sheet for pick in picks}) != len(picks):
            raise InvalidRequestError("시트를 중복 선택할 수 없습니다.")
        resolved: Scope = {}

        # Yield between sheets so a large selection does not monopolise the STA.
        # Keep the COM references on the worker, including on cancellation.
        def bind(port: ExcelPort, pick: SheetPick) -> None:
            try:
                resolved[pick.sheet] = self._scopes.bind(port, book_id, pick)
            except (StudioError, RuntimeError) as exc:
                raise ConflictError(f"{pick.sheet} · {exc}") from None

        try:
            for pick in picks:
                if disconnected and await disconnected():
                    raise UnavailableError("조회 범위 적용을 취소했습니다.")
                await self._call(lambda port, pick=pick: bind(port, pick))
            return await self._call(lambda _: self._scopes.save(resolved.copy()))
        finally:
            await self._call(lambda _: resolved.clear())

    def _invalidate_auto(self, session_id: str) -> None:
        for cached in self._results.values():
            if cached.auto_run and cached.auto_run.session_id == session_id:
                cached.auto_run = None

    async def invalidate_auto(self, session_id: str) -> None:
        await self._call(lambda _: self._invalidate_auto(session_id))

    async def plan(
        self,
        book_id: str,
        plan: ExcelPlan,
        *,
        scope_id: str | None = None,
        source_id: str | None = None,
        header_id: str | None = None,
        column_scope: list[str] | None = None,
        run: ExcelRun | None = None,
    ) -> ExcelResult:
        cancelled = Event()

        def prepare(port: ExcelPort) -> ExcelResult:
            if run is not None:
                # A newer plan (even a metadata probe or a failed plan) supersedes
                # any pending automatic change in the same conversation.
                self._invalidate_auto(run.session_id)
            if scope_id is not None:
                if header_id is not None or column_scope is not None:
                    raise InvalidRequestError("조회 범위와 이전 헤더를 함께 지정할 수 없습니다.")
                applied = self._scopes.get(book_id, scope_id)
                source = self._get(source_id) if source_id is not None else None
                if source and source.scope_id != scope_id:
                    raise ConflictError("현재 적용 범위의 결과만 참조할 수 있습니다.")
                preview = scoped_preview(port, book_id, applied, plan, source, cancelled)
                search_metadata(preview.result, plan.terms)
                preview.scope_id = scope_id
            else:
                preview = self._unscoped_preview(
                    port, book_id, plan, source_id, header_id, column_scope, cancelled
                )
            if cancelled.is_set():
                raise UnavailableError("Excel 조회를 취소했습니다.")
            if plan.requests_change:
                preview.auto_run = run
            return self._cache(preview)

        try:
            return await self._call(prepare)
        except asyncio.CancelledError:
            cancelled.set()
            raise

    def _unscoped_preview(
        self,
        port: ExcelPort,
        book_id: str,
        plan: ExcelPlan,
        source_id: str | None,
        header_id: str | None,
        column_scope: list[str] | None,
        cancelled: Event,
    ) -> Preview:
        if plan.sheets or plan.target_sheet:
            raise InvalidRequestError("먼저 조회 범위를 적용하세요.")
        if header_id is not None and source_id is not None:
            raise InvalidRequestError("이전 표와 원본 헤더를 동시에 선택할 수 없습니다.")
        previous = self._get(source_id) if source_id is not None else None
        if previous and previous.scope_id:
            raise ConflictError("현재 적용 범위의 결과만 참조할 수 있습니다.")
        header = self._get(header_id) if header_id is not None else None
        scope = None
        if column_scope is not None and header is None:
            raise InvalidRequestError("열을 제한하려면 먼저 시트와 헤더를 선택하세요.")
        pin = plan.sheet
        effective = plan
        if header:
            pin, effective, scope = _pin_header(book_id, plan, header, column_scope)
        if previous:
            if plan.header_row is not None:
                raise InvalidRequestError("이전 표의 헤더 행을 변경할 수 없습니다.")
            if previous.result.book_id != book_id:
                raise ConflictError("다른 통합 문서의 결과입니다.")
            if not previous.result.can_reference or plan.action in ("filter", "clear_filter"):
                raise InvalidRequestError("이전 표에서는 조회와 차트만 지원합니다.")
            pin = previous.result.sheet
            if plan.sheet and plan.sheet != pin:
                raise InvalidRequestError("참조 중인 표의 시트만 지정할 수 있습니다.")
            if plan.action != "sheets":
                effective = plan.model_copy(update={"sheet": pin})
        if plan.action != "sheets" and not pin:
            raise InvalidRequestError("조회할 시트를 지정하세요.")
        identity = port.sheet_identity(book_id, pin) if pin else None
        origin = previous or header
        if origin and identity != origin.sheet_identity:
            raise ConflictError("참조한 시트가 교체됐습니다.")
        if (
            header
            and header.layout
            and pin
            and plan.action != "columns"
            and port.headers(
                book_id,
                pin,
                header_row=header.layout.header_row,
                selection=header.layout.selection,
            )
            != header.layout
        ):
            raise ConflictError("선택한 헤더나 범위가 변경됐습니다. 헤더를 다시 확인하세요.")
        # For a sheet listing both kinds of source pin the list to one sheet.
        preview = sheet_preview(
            port,
            book_id,
            effective,
            origin if plan.action == "sheets" else previous,
            cancelled,
            scope,
            header.layout if header else None,
        )
        if cancelled.is_set():
            raise UnavailableError("Excel 조회를 취소했습니다.")
        search_metadata(preview.result, plan.terms)
        if plan.action == "sheets" and origin is None and not plan.terms:
            names = [str(row[0]) for row in preview.result.rows]
            identities = port.sheet_identities(book_id, names, cancelled)
            self._scopes.remember_catalog(
                preview.result.id, book_id, dict(zip(names, identities, strict=True))
            )
        preview.is_sheet_header = (
            plan.action == "columns" and origin is None and not plan.terms and not plan.range
        )
        if pin:
            if identity != port.sheet_identity(book_id, pin):
                raise ConflictError("조회 도중 시트가 교체됐습니다. 다시 요청하세요.")
            preview.sheet_identity = identity
        return preview

    def _cache(self, preview: Preview) -> ExcelResult:
        if preview.is_sheet_header and preview.layout and preview.result.sheet:
            self._scopes.remember(
                preview.result.id,
                Binding(
                    preview.result.book_id,
                    preview.result.sheet,
                    preview.sheet_identity,
                    preview.layout,
                ),
            )
        cache = self._results if preview.result.can_reference else self._metadata
        cache[preview.result.id] = preview
        if len(cache) > MAX_RESULTS:
            cache.popitem(last=False)
        return preview.page()

    def _get(self, result_id: str) -> Preview:
        cache = self._metadata if result_id in self._metadata else self._results
        preview = cache.get(result_id)
        if preview is None:
            raise NotFoundError("결과가 만료됐습니다. 다시 요청하세요.", code="expired_result")
        cache.move_to_end(result_id)
        return preview

    async def result(
        self, result_id: str, *, offset: int = 0, limit: int | None = None
    ) -> ExcelResult:
        return await self._call(lambda _: self._get(result_id).page(offset, limit))

    async def apply(self, book_id: str, result_id: str, *, insert: bool) -> UndoInfo:
        return await self._apply(book_id, result_id, insert=insert, run=None)

    async def auto_apply(self, book_id: str, result_id: str, run: ExcelRun) -> UndoInfo:
        return await self._apply(book_id, result_id, insert=None, run=run)

    async def _apply(
        self, book_id: str, result_id: str, *, insert: bool | None, run: ExcelRun | None
    ) -> UndoInfo:
        def commit(port: ExcelPort) -> UndoInfo:
            preview = self._get(result_id)
            result = preview.result
            sheet = result.target_sheet or result.sheet
            if result.source_sheets and not result.target_sheet:
                raise InvalidRequestError("차트를 삽입할 원본 시트를 지정하세요.")
            if not sheet or result.book_id != book_id:
                raise ConflictError("선택한 통합 문서의 결과가 아닙니다.")
            if insert is None and (run is None or preview.auto_run != run):
                raise ConflictError("현재 실행의 자동 적용 대상이 아닙니다.")
            is_chart = result.chart is not None
            action = "chart" if is_chart else result.filter_action
            if action is None or (insert is not None and insert != is_chart):
                raise InvalidRequestError("요청한 작업을 지원하지 않는 결과입니다.")
            if preview.consumed:
                raise ConflictError("이미 실행을 요청한 결과입니다. Excel에서 확인하세요.")
            layout = preview.layout
            identity = preview.sheet_identity
            if preview.origins:
                for name, binding in preview.origins.items():
                    binding.verify(port, headers=name != sheet)
                target = preview.origins[sheet]
                layout, identity = target.layout, target.identity
            if (
                layout is None
                or port.headers(
                    book_id, sheet, header_row=layout.header_row, selection=layout.selection
                )
                != layout
            ):
                raise ConflictError("범위 또는 열이 변경됐습니다. 다시 요청하세요.")
            # COM 실패는 일부 변경이 이미 반영됐을 수도 있어 재전송하지 않는다.
            preview.consumed = True
            if result.chart:
                change = port.insert(
                    book_id,
                    sheet,
                    result.chart,
                    [str(r[0]) for r in result.rows],
                    [number(r[1]) for r in result.rows],
                    expected_sheet=identity,
                    expected_layout=layout,
                )
            elif preview.criteria is not None:
                change = port.filter(
                    book_id,
                    sheet,
                    preview.criteria,
                    expected_sheet=identity,
                    expected_layout=layout,
                )
            else:
                raise InvalidRequestError("필터 조건이 없는 결과입니다.")
            info = UndoInfo(book_id=book_id, sheet=sheet, action=action, result_id=result_id)
            self._changes.append(_Change(info, identity, change))
            if len(self._changes) > MAX_CHANGES:
                self._changes.pop(0)
            return info

        return await self._call(commit)

    def _latest_change(self, book_id: str) -> _Change | None:
        return next((c for c in reversed(self._changes) if c.info.book_id == book_id), None)

    async def latest_undo(self, book_id: str) -> UndoInfo | None:
        def latest(_: ExcelPort) -> UndoInfo | None:
            entry = self._latest_change(book_id)
            return entry.info if entry else None

        return await self._call(latest)

    async def undo(self, book_id: str, undo_id: str) -> UndoInfo | None:
        def restore(port: ExcelPort) -> UndoInfo | None:
            entry = self._latest_change(book_id)
            if entry is None or entry.info.undo_id != undo_id:
                raise ConflictError("이 통합 문서의 마지막 변경을 다시 확인하세요.")
            port.undo(book_id, entry.info.sheet, entry.change, expected_sheet=entry.sheet_identity)
            self._changes.remove(entry)
            previous = self._latest_change(book_id)
            return previous.info if previous else None

        return await self._call(restore)

    async def aclose(self) -> None:
        def release() -> None:
            self._results.clear()
            self._metadata.clear()
            self._changes.clear()
            self._scopes = ExcelScopes()
            if self._port is not None:
                self._port.close()
                self._port = None

        try:
            await asyncio.get_running_loop().run_in_executor(self._worker, release)
        finally:
            self._worker.shutdown(wait=False)
