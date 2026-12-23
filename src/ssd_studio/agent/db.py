"""Only metadata and draft creation are available to DB Studio conversations."""

import asyncio
import json
from pathlib import Path
from typing import ClassVar, Literal

from agent_core import Tool, ToolContext, ToolError
from agent_server.auth import Authenticator
from fastapi import FastAPI
from pydantic import BaseModel, ConfigDict, Field

from ssd_studio.agent import db_network
from ssd_studio.agent.hub import LocalTargets
from ssd_studio.agent.planner import PlannerHub
from ssd_studio.agent.prompt import db_system_prompt
from ssd_studio.agent.providers import ProviderCatalog, ProviderConfig
from ssd_studio.errors import StudioError
from ssd_studio.models import Project, Workspace
from ssd_studio.services import StudioServices
from ssd_studio.services.db import DbService
from ssd_studio.services.paths import make_private_dir
from ssd_studio.services.workspace_files import WorkspaceFilesService

STANDALONE = "_standalone"


class DbPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["schema", "draft"]
    table: str | None = Field(default=None, min_length=1, max_length=256)
    sql: str | None = Field(default=None, min_length=1, max_length=16000)


class DbTool(Tool[DbPlan]):
    name = "db_plan"
    description = (
        "schema: omit table to list tables and linked notes, or give an exact table for columns. "
        "draft: supply a single read-only SELECT in sql for user review. Never executes SQL."
    )
    capabilities: ClassVar = frozenset({"studio.db.plan"})
    input_model = DbPlan
    read_only = True

    def __init__(self, db: DbService, files: WorkspaceFilesService, workspace: Workspace):
        self._db = db
        self._files = files
        self._workspace = workspace

    async def _notes(self, paths: object) -> list[str]:
        if not paths:
            return []
        if self._workspace.id == STANDALONE or not isinstance(paths, list) or len(paths) > 4:
            raise ToolError("프로젝트에서 Markdown 문서를 최대 4개 연결하세요.")
        notes = []
        remaining = 8000
        for path in paths:
            if not isinstance(path, str) or not path.lower().endswith(".md"):
                raise ToolError("연결한 Markdown 문서를 확인하세요.")
            try:
                file = await self._files.read_file(
                    self._workspace.project_id, self._workspace.id, path
                )
            except (StudioError, OSError):
                raise ToolError("연결한 Markdown 문서를 읽을 수 없습니다.") from None
            remaining -= len(file.text)
            if remaining < 0:
                raise ToolError("연결한 Markdown 문서의 총 길이는 8,000자 이하여야 합니다.")
            notes.append(file.text)
        return notes

    async def run(self, args: DbPlan, ctx: ToolContext) -> str:
        source_id = ctx.run_client_context.get("db_source_id")
        if not isinstance(source_id, str) or not source_id:
            raise ToolError("DB 소스를 선택하세요.")
        try:
            if args.action == "draft" and args.sql and args.table is None:
                draft = await self._db.draft(source_id, args.sql)
                return json.dumps({"draft_id": draft.id})
            if args.action != "schema" or args.sql is not None:
                raise ToolError("스키마 탐색 또는 SQL 초안 중 하나만 요청하세요.")
            schema = await self._db.schema(source_id, args.table)
            payload = schema.model_dump()
            if args.table is None:
                payload["markdown"] = await self._notes(ctx.run_client_context.get("db_markdown"))
            # Keep the metadata response valid JSON within the planner tool budget.
            items = payload["columns" if args.table else "tables"]
            while len(encoded := json.dumps(payload, ensure_ascii=False)) > 15000:
                if not items:
                    raise ToolError("연결한 Markdown 문서의 크기를 줄여 주세요.")
                del items[len(items) // 2 :]
                payload["truncated"] = True
            return encoded
        except StudioError as exc:
            raise ToolError(exc.message) from None


class DbHub(PlannerHub):
    def __init__(
        self,
        services: StudioServices,
        *,
        data_dir: Path,
        authenticator: Authenticator,
        providers: ProviderCatalog,
        db: DbService,
    ):
        super().__init__(
            services, data_dir=data_dir, authenticator=authenticator, providers=providers
        )
        self._db = db
        self._cwd = data_dir / "db-agent"

    @property
    def has_active_work(self) -> bool:
        return self._db.has_active_work or super().has_active_work

    async def _resolve_workspace(self, workspace_id: str) -> tuple[Project, Workspace]:
        if workspace_id != STANDALONE:
            return await super()._resolve_workspace(workspace_id)
        project = Project(
            id=STANDALONE, name="DB Studio", path=str(self._cwd), is_git=False, exists=True
        )
        return project, Workspace(
            id=STANDALONE, project_id=project.id, path=project.path, kind="root"
        )

    async def _build(
        self,
        config: ProviderConfig,
        label: str,
        project: Project,
        workspace: Workspace,
        local_targets: LocalTargets,
    ) -> FastAPI:
        make_private_dir(self._cwd)
        tool = DbTool(self._db, self._services.workspace_files, workspace)
        network = await asyncio.to_thread(db_network.settings)
        return await self._planner_app(
            config, label, str(self._cwd), tool, db_system_prompt(config.kind), network=network
        )
