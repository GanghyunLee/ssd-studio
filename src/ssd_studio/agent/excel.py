"""Workbook-scoped plans with no shell, file, web or write tools."""

import asyncio
import json
from pathlib import Path
from typing import ClassVar

from agent_codex import CodexRuntime, find_isolated_system_cli
from agent_core import (
    AgentService,
    InMemorySessionStore,
    Tool,
    ToolContext,
    ToolError,
    ToolRegistry,
)
from agent_openai import LocalLLMRuntime, load_local_llm_config
from agent_server.app import create_app
from agent_server.auth import Authenticator
from agent_server.composition import ComposedService, WebToolProfile, build_agent_service
from fastapi import FastAPI

from ssd_studio.agent.hub import AgentHub, LocalTargets, provider_settings
from ssd_studio.agent.prompt import load_prompt
from ssd_studio.agent.providers import (
    ClaudeProvider,
    CodexProvider,
    LocalProvider,
    ProviderCatalog,
    ProviderConfig,
    ProviderEntry,
)
from ssd_studio.agent.tools import policy_for
from ssd_studio.errors import StudioError, UnavailableError
from ssd_studio.models import Project, Workspace
from ssd_studio.services import StudioServices
from ssd_studio.services.excel import ExcelPlan, ExcelRun, ExcelService

PROMPT = load_prompt("excel")


class ExcelTool(Tool[ExcelPlan]):
    name = "excel_plan"
    description = (
        "Preview sheets, columns, query, filter, clear_filter or chart. Give exact sheet except "
        "for sheets. Conditions are AND, numeric for ordering, one per column for Excel filters. "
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
                "특정 행은 '모델 없이 확인'에서 열을 확인한 뒤 '이 헤더 사용'을 선택하세요."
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
            summary["source"] = "previous_table" if source_id is not None else "workbook"
            # Keep JSON parseable under the agent tool output cap. The Studio table
            # still gets the separate, unabridged metadata response.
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


class ExcelHub(AgentHub):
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

    def _delegation_targets(self, parent: ProviderConfig | None) -> tuple[ProviderEntry, ...]:
        return ()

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
        tools = [ExcelTool(self.excel, supports_auto_apply=supports_auto_apply)]
        registry = ToolRegistry(tools)
        policy = policy_for(tools)
        settings = provider_settings(config, label, workspace.path, self.providers.path).model_copy(
            update={
                "system_prompt": PROMPT,
                "interactive_tools": ["none"],
                "tool_permission_modes": ["default"],
            }
        )
        limits = settings.run_limits()
        required_model = None
        if isinstance(config, ClaudeProvider):
            from ssd_studio.agent.excel_claude import EXCEL_CLAUDE_MODEL, excel_claude_runtime

            required_model = EXCEL_CLAUDE_MODEL
            settings = settings.model_copy(
                update={
                    "claude_model": required_model,
                    "claude_permission_mode": "default",
                    "claude_permission_modes": ["default"],
                    "claude_setting_sources": [],
                }
            )
            runtime = excel_claude_runtime(settings, registry, policy, PROMPT)
        elif isinstance(config, CodexProvider):
            required_model = settings.codex_model
            cli = await asyncio.to_thread(find_isolated_system_cli)
            if cli is None:
                raise UnavailableError("도구 격리를 지원하는 Codex CLI가 필요합니다.")
            runtime = CodexRuntime(
                cwd=Path(workspace.path),
                cli_path=cli,
                system_cli_only=True,
                isolated_read_only=True,
                model=settings.codex_model,
                tools=registry,
                tool_policy=policy,
                context_providers=(),
                system_prompt=PROMPT,
                limits=limits,
            )
        elif isinstance(config, LocalProvider):
            self.providers.protect_local_keys(config.config)
            runtime = LocalLLMRuntime(
                load_local_llm_config(config.config),
                tools=registry,
                tool_policy=policy,
                system_prompt=PROMPT,
                limits=limits,
                network=settings.network,
                enable_interactive=False,
                permission_modes=["default"],
            )
        else:
            runtime = None
        # Each provider with automatic approval needs an isolated tool registry.
        if runtime is not None:
            service = AgentService(
                runtime=runtime,
                sessions=InMemorySessionStore(),
                limits=limits,
                required_request_model=required_model,
            )
            composed = ComposedService(service, limits, runtime.aclose)
        else:
            profile = WebToolProfile(tools=registry, tool_policy=policy, context_providers=())
            composed = build_agent_service(settings, profile=profile)
        app = create_app(composed, self._authenticator, settings)
        app.state.has_active_runs = composed.service.has_active_runs
        return app
