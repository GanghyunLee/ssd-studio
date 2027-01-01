"""Workbook-scoped plans with no shell, file, web or write tools."""

import asyncio
import json
import logging
import time
from pathlib import Path
from typing import Annotated, ClassVar

from agent_core import (
    ToolContext,
    ToolError,
)
from agent_server.auth import Authenticator
from fastapi import FastAPI
from pydantic import Field, RootModel

from ssd_studio.agent.hub import LocalTargets
from ssd_studio.agent.plan_tools import (
    LocalPlanTool,
    MetadataTool,
    PlanTool,
    Review,
    ScopedReview,
    plan_error,
)
from ssd_studio.agent.planner import PlannerHub
from ssd_studio.agent.prompt import load_prompt
from ssd_studio.agent.providers import (
    ClaudeProvider,
    CodexProvider,
    LocalProvider,
    ProviderCatalog,
    ProviderConfig,
)
from ssd_studio.errors import StudioError
from ssd_studio.models import Project, Workspace
from ssd_studio.services import StudioServices
from ssd_studio.services.excel import ExcelPlan, ExcelResult, ExcelRun, ExcelService

PROMPT = load_prompt("excel")
_LOG = logging.getLogger(__name__)


def _data_summary(result: ExcelResult, *, share_values: bool) -> dict[str, object]:
    remaining = 12_000
    columns: list[str] = []
    for name, address in zip(result.columns, result.column_addresses, strict=True):
        remaining -= len(json.dumps([name, address], ensure_ascii=False))
        if remaining < 0:
            break
        columns.append(name)
    summary: dict[str, object] = {
        "total": result.total,
        "column_count": len(result.columns),
        "columns": columns,
        "addresses": result.column_addresses[: len(columns)],
        "document": result.document_title is not None,
        "values_shared": share_values,
    }
    if len(columns) < len(result.columns):
        summary["columns_truncated"] = True
    if share_values:
        rows = []
        for row in result.rows[:20]:
            remaining -= len(json.dumps(row, ensure_ascii=False)) + 2
            if remaining < 0:
                break
            rows.append(row)
        summary["rows"] = rows
        summary["rows_truncated"] = len(rows) < result.total
    return summary


class ExcelTool(PlanTool[ExcelPlan]):
    name = "excel_plan"
    timeout: ClassVar[float | None] = 300.0
    description = (
        "Preview selected data. sheets/columns: terms ranks names, offset continues. "
        "columns+sheets finds common fields. query/chart: conditions AND, any_of OR of AND "
        "arrays. Numeric comparisons. Raw rows: order_by output field. Aggregate: omit "
        "columns/range, measure except count, order sorts value. limit after sorting. "
        "filter/clear_filter/insert_chart require explicit user request and target."
    )
    capabilities: ClassVar = frozenset({"studio.excel.preview"})
    input_model = ExcelPlan
    read_only = True

    def __init__(self, service: ExcelService, *, supports_auto_apply: bool = False):
        self.service = service
        self.supports_auto_apply = supports_auto_apply

    async def run(self, args: ExcelPlan, ctx: ToolContext) -> str:
        book_id = ctx.run_client_context.get("excel_book_id")
        if not isinstance(book_id, str) or not book_id:
            raise ToolError("열린 통합 문서를 먼저 선택하세요.")
        source_id = ctx.run_client_context.get("excel_source_id")
        if source_id is not None and not isinstance(source_id, str):
            raise ToolError("참조할 결과를 다시 선택하세요.")
        header_id = ctx.run_client_context.get("excel_header_id")
        if header_id is not None and (not isinstance(header_id, str) or not header_id):
            raise ToolError("참조할 헤더를 다시 선택하세요.")
        scope = ctx.run_client_context.get("excel_column_scope")
        if scope is not None and (
            not isinstance(scope, list) or not all(isinstance(item, str) for item in scope)
        ):
            raise ToolError("조회할 열을 다시 선택하세요.")
        scope_id = ctx.run_client_context.get("excel_scope_id")
        if scope_id is None and "excel_scope_id" in ctx.run_client_context:
            raise ToolError("조회 범위를 다시 적용하세요.")
        if scope_id is not None and (not isinstance(scope_id, str) or not scope_id):
            raise ToolError("조회 범위를 다시 적용하세요.")
        if not scope_id and not header_id and not source_id:
            raise ToolError("Excel 탐색기에서 조회 범위를 적용하세요.")
        if args.header_row and not header_id and not scope_id:
            raise ToolError("Excel 탐색기에서 헤더를 확인한 뒤 범위를 적용하세요.")
        run = ExcelRun(ctx.session_id, ctx.run_id) if self.supports_auto_apply else None
        started = time.monotonic()
        try:
            result = await self.service.plan(
                book_id,
                args,
                scope_id=scope_id,
                source_id=source_id,
                header_id=header_id,
                column_scope=scope,
                run=run,
            )
        except asyncio.CancelledError:
            _LOG.info(
                "excel_plan %s cancelled after %.1fs", args.action, time.monotonic() - started
            )
            raise
        except StudioError as exc:
            raise plan_error(exc) from None
        elapsed = time.monotonic() - started
        if elapsed >= 10:
            _LOG.info("excel_plan %s completed after %.1fs", args.action, elapsed)
        summary: dict[str, object] = {
            "result_id": result.id,
            "preview": args.action,
        }
        if result.target_sheet:
            summary["target_sheet"] = result.target_sheet
        if args.requests_change:
            summary["change"] = True
        if result.restricted_columns is not None:
            summary["restricted_columns"] = result.restricted_columns
        elif scope is not None:
            summary["restricted_columns"] = len(scope)
        if args.action in ("sheets", "columns"):
            if result.selection:
                summary["selection"] = result.selection
            summary["show_metadata"] = args.show_metadata
            summary["source"] = "previous_table" if source_id is not None else "workbook"
            # Limit the tool summary only. Explicit previews fetch the full result separately.
            names: list[str] = []
            addresses: list[str | None] = []
            remaining = 12_000
            for row in result.rows[args.offset : args.offset + 100]:
                name = str(row[0])
                remaining -= len(json.dumps(name, ensure_ascii=False)) + 2
                if args.action == "columns":
                    address = str(row[1]) if row[1] is not None else None
                    remaining -= len(json.dumps(address)) + 2
                    if remaining >= 0:
                        addresses.append(address)
                if remaining < 0:
                    break
                names.append(name)
            summary["names"] = names
            if args.action == "columns":
                summary["addresses"] = addresses
                summary["header_row"] = result.header_row
            if args.offset + len(names) < result.total:
                summary["truncated"] = True
                summary["next_offset"] = args.offset + len(names)
        else:
            summary.update(
                _data_summary(
                    result, share_values=ctx.run_client_context.get("excel_share_values") is True
                )
            )
        return json.dumps(summary, ensure_ascii=False, separators=(",", ":"))


class ExcelReview(ScopedReview):
    tool_name: ClassVar[str] = "excel_plan"


class ExcelMetadata(MetadataTool):
    name = ExcelTool.name
    description = "List sheets or columns. terms ranks names. sheets finds common columns."
    input_model = ExcelPlan
    capabilities = ExcelTool.capabilities
    timeout = ExcelTool.timeout
    read_only = True
    actions = ("sheets", "columns")
    fields: ClassVar[set[str]] = {"action", "sheet", "sheets", "terms", "offset", "range"}


class LocalExcelTool(LocalPlanTool):
    name = ExcelTool.name
    description = ExcelTool.description
    input_model = RootModel[Annotated[ExcelPlan | Review, Field(discriminator="action")]]
    capabilities = ExcelTool.capabilities
    timeout = ExcelTool.timeout
    read_only = True
    metadata = ExcelMetadata
    request = ExcelReview

    async def run(self, args: RootModel, ctx: ToolContext):
        if isinstance(args.root, Review):
            assert isinstance(self.planner, ExcelTool)
            await self.planner.service.invalidate_auto(ctx.session_id)
        return await super().run(args, ctx)

    scope_keys = (
        "excel_book_id",
        "excel_scope_id",
        "excel_source_id",
        "excel_header_id",
        "excel_column_scope",
    )


class ExcelHub(PlannerHub):
    """Separate app cache and volatile sessions, sharing provider configuration."""

    def __init__(
        self,
        services: StudioServices,
        *,
        data_dir: Path,
        authenticator: Authenticator,
        providers: ProviderCatalog,
        excel: ExcelService,
    ):
        super().__init__(
            services, data_dir=data_dir, authenticator=authenticator, providers=providers
        )
        self.excel = excel

    async def _build(
        self,
        config: ProviderConfig,
        label: str,
        project: Project,
        workspace: Workspace,
        local_targets: LocalTargets,
        *,
        auto_delegate: bool,
    ) -> FastAPI:
        self.excel.check_policy()
        supports_auto_apply = isinstance(config, (ClaudeProvider, CodexProvider, LocalProvider))
        tool = ExcelTool(self.excel, supports_auto_apply=supports_auto_apply)
        return await self._planner_app(
            config,
            label,
            workspace.path,
            LocalExcelTool(tool) if isinstance(config, LocalProvider) else tool,
            PROMPT,
            (project.id, workspace.id),
        )
