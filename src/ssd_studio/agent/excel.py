"""Workbook-scoped plans with no shell, file, web or write tools."""

import json
from pathlib import Path
from typing import ClassVar

from agent_core import (
    Tool,
    ToolContext,
    ToolError,
)
from agent_server.auth import Authenticator
from fastapi import FastAPI

from ssd_studio.agent.hub import LocalTargets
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
from ssd_studio.services.excel import ExcelPlan, ExcelRun, ExcelService

PROMPT = load_prompt("excel")


class ExcelTool(Tool[ExcelPlan]):
    name = "excel_plan"
    description = (
        "Preview sheets, columns, query, filter, clear_filter or chart. Give exact sheet except "
        "for sheets. Set show_metadata only when the user asks to see the sheet list or "
        "column mapping. Conditions are AND, numeric for ordering, one per Excel filter column. "
        "Project range (A:Z or B,D) then columns. Strings are exact names, {address:'D'} "
        "is an absolute worksheet column. Conditions use column OR address. "
        "header_row: omit for auto, 0 for no header. For bar/line chart select two columns "
        "[category, number]. For aggregation omit columns and give aggregate, group_by "
        "(required for charts), and numeric measure (omit for count). Max 100 chart points. "
        "Set insert_chart only for an explicit request to insert a chart into Excel."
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
        if args.header_row and not header_id:
            raise ToolError(
                "특정 행은 '시트·헤더 확인'에서 열을 확인한 뒤 '이 헤더 사용'을 선택하세요."
            )
        run = ExcelRun(ctx.session_id, ctx.run_id) if self.supports_auto_apply else None
        try:
            result = await self.service.plan(
                book_id, args, source_id=source_id, header_id=header_id, run=run
            )
        except StudioError as exc:
            raise ToolError(exc.message) from None
        summary: dict[str, object] = {
            "result_id": result.id,
            "preview": args.action,
        }
        if args.requests_change:
            summary["change"] = True
        if args.action in ("sheets", "columns"):
            summary["show_metadata"] = args.show_metadata
            summary["source"] = "previous_table" if source_id is not None else "workbook"
            # Limit the tool summary only. Explicit previews fetch the full result separately.
            names: list[str] = []
            addresses: list[str | None] = []
            remaining = 12_000
            for row in result.rows:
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
            if len(names) < result.total:
                summary["truncated"] = True
        return json.dumps(summary, ensure_ascii=False)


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
    ) -> FastAPI:
        self.excel.check_policy()
        supports_auto_apply = isinstance(config, (ClaudeProvider, CodexProvider, LocalProvider))
        tool = ExcelTool(self.excel, supports_auto_apply=supports_auto_apply)
        return await self._planner_app(config, label, workspace.path, tool, PROMPT)
