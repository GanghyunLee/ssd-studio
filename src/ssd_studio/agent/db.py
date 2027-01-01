"""Only metadata and draft creation are available to DB Studio conversations."""

import json
from itertools import groupby
from pathlib import Path
from typing import Annotated, Any, ClassVar, Literal

from agent_core import ToolContext, ToolError
from agent_server.auth import Authenticator
from fastapi import FastAPI
from pydantic import Field, RootModel

from ssd_studio.agent.hub import AgentApp, LocalTargets
from ssd_studio.agent.plan_tools import (
    LocalPlanTool,
    MetadataTool,
    PlanTool,
    Review,
    ScopedReview,
    plan_error,
)
from ssd_studio.agent.planner import PlannerHub
from ssd_studio.agent.prompt import db_system_prompt
from ssd_studio.agent.providers import LocalProvider, ProviderCatalog, ProviderConfig
from ssd_studio.errors import StudioError
from ssd_studio.models import Project, Workspace
from ssd_studio.services import StudioServices
from ssd_studio.services.db import DbService
from ssd_studio.services.db_export import ExportFormat
from ssd_studio.services.db_models import DbRelations
from ssd_studio.services.db_query import DbJsonInput, DbQuery, DbQueryFields
from ssd_studio.services.paths import make_private_dir
from ssd_studio.services.workspace_files import WorkspaceFilesService

STANDALONE = "_standalone"
MAX_METADATA_CHARS = 15000


class DbPlan(DbQueryFields):
    action: Literal["schema", "columns", "relations", "indexes", "query", "draft"]
    table: str | None = Field(default=None, min_length=1, max_length=257)
    search: str | None = Field(default=None, max_length=256)
    terms: list[str] | None = Field(default=None, min_length=1, max_length=12)
    offset: int = Field(default=0, strict=True, ge=0)
    sql: str | None = Field(default=None, min_length=1, max_length=16000)
    export_format: ExportFormat | None = None


def _metadata_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _metadata(payload: dict[str, Any], *keys: str) -> str:
    encoded = _metadata_json(payload)
    if len(encoded) <= MAX_METADATA_CHARS:
        return encoded

    original = {key: payload[key] for key in keys}
    payload.update(
        {key: [] if isinstance(value, list) else None for key, value in original.items()}
    )
    payload["truncated"] = True
    remaining = MAX_METADATA_CHARS - len(_metadata_json(payload))
    if remaining < 0:
        raise ToolError("연결한 Markdown 문서의 크기를 줄여 주세요.")

    # Keep each key or index intact and give earlier fields, such as the primary key, priority.
    for key, value in original.items():
        if not isinstance(value, list):
            size = len(_metadata_json(value)) - len("null")
            if size <= remaining:
                payload[key] = value
                remaining -= size
            continue
        items: list[Any] = payload[key]
        for item in value:
            # Include the comma between items.
            size = len(_metadata_json(item)) + bool(items)
            if size <= remaining:
                items.append(item)
                remaining -= size
    return _metadata_json(payload)


def _column_page(rows: list[tuple[str, str]], offset: int) -> str:
    # Keep a contiguous prefix so continuing at next_offset cannot skip a long name.
    items = [{"table": table, "column": name} for table, name in rows[:100]]
    while True:
        more = len(rows) > len(items)
        encoded = _metadata_json(
            {
                "column_names": items,
                "truncated": more,
                "next_offset": offset + len(items) if more else None,
            }
        )
        if len(encoded) <= MAX_METADATA_CHARS:
            return encoded
        items.pop()


def _relations(result: DbRelations) -> str:
    relations = []
    for (table, name, target), rows in groupby(result.relations, key=lambda r: r.constraint_key):
        relations.append(
            {
                "constraint_name": name,
                "table": table,
                "referenced_table": target,
                "columns": [
                    {"column": r.column, "referenced_column": r.referenced_column} for r in rows
                ],
            }
        )
    return _metadata({"relations": relations, "truncated": result.truncated}, "relations")


class DbTool(PlanTool[DbPlan]):
    name = "db_plan"
    description = (
        "schema: search OR table. columns: terms + optional offset=next_offset OR search. "
        "relations/indexes: table. query: exact table, conditions AND, any_of OR of AND "
        "arrays, dates YYYY-MM-DD. columns or aggregate (measure except count). "
        "order_by field or order alone for aggregate. Advanced draft: sql, quote Oracle "
        "owner/table separately. Preserve filters. No SQL fallback or repeated failures. "
        "Drafts only, no rows. "
        '{"action":"query","table":"T","group_by":"Model","aggregate":"count","order":"desc"}'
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
        supplied = args.model_fields_set
        try:
            if args.action == "query":
                if (
                    not args.table
                    or not args.table.strip()
                    or supplied & {"terms", "offset", "sql", "search"}
                ):
                    raise ToolError("query requires table. Omit sql, terms, offset and search.")
                plan = DbQuery.model_validate(
                    args.model_dump(exclude_unset=True, exclude={"action", "export_format"})
                )
                draft = await self._db.query(source_id, plan, export_format=args.export_format)
                return _metadata_json({"draft_id": draft.id})
            if supplied.intersection(DbQueryFields.model_fields):
                raise ToolError("Use query fields only with action=query.")
            if supplied & {"terms", "offset"}:
                if (
                    args.action != "columns"
                    or not args.terms
                    or supplied - {"action", "terms", "offset"}
                ):
                    raise ToolError(
                        "이름 검색에는 columns, terms와 선택 사항인 offset만 입력하세요."
                    )
                rows = await self._db.column_names(source_id, args.terms, args.offset)
                return _column_page(rows, args.offset)
            if args.action == "draft":
                if not args.sql or supplied & {"table", "search"}:
                    raise ToolError("초안에는 SQL과 선택 사항인 내보내기 형식만 입력하세요.")
                draft = await self._db.draft(source_id, args.sql, export_format=args.export_format)
                return json.dumps({"draft_id": draft.id})
            if supplied & {"sql", "export_format"}:
                raise ToolError("SQL과 내보내기 형식은 초안을 요청할 때만 입력하세요.")
            if args.action == "columns":
                if args.search is None or not args.search.strip() or "table" in supplied:
                    raise ToolError("열 검색에는 검색어만 입력하세요.")
                result = await self._db.columns(source_id, args.search)
                return _metadata(result.model_dump(), "columns")
            if args.action in ("relations", "indexes"):
                if not args.table or not args.table.strip() or "search" in supplied:
                    if args.action == "indexes":
                        raise ToolError("키와 인덱스 조회에는 테이블 이름만 입력하세요.")
                    raise ToolError("외래 키 조회에는 테이블 이름만 입력하세요.")
                if args.action == "relations":
                    return _relations(await self._db.relations(source_id, args.table))
                indexes = await self._db.indexes(source_id, args.table)
                return _metadata(indexes.model_dump(), "primary_key", "unique_keys", "indexes")
            if {"table", "search"} <= supplied:
                raise ToolError("테이블 이름과 검색어를 함께 입력할 수 없습니다.")
            schema = await self._db.schema(source_id, args.table, args.search)
            payload = schema.model_dump(exclude_none=True, exclude_defaults=True)
            payload["truncated"] = schema.truncated
            payload.setdefault("columns" if args.table else "tables", [])
            if args.table is None and not args.search:
                payload["markdown"] = await self._notes(ctx.run_client_context.get("db_markdown"))
            return _metadata(payload, "columns" if args.table else "tables")
        except StudioError as exc:
            raise plan_error(exc) from None


class DbReview(ScopedReview):
    tool_name: ClassVar[str] = "db_plan"


class DbMetadata(MetadataTool):
    name = DbTool.name
    description = "schema: search or table. columns: terms or search. relations/indexes: table."
    input_model = DbPlan
    capabilities = DbTool.capabilities
    read_only = True
    actions = ("schema", "columns", "relations", "indexes")
    fields: ClassVar[set[str]] = {"action", "table", "search", "terms", "offset"}


class LocalDbInput(
    DbJsonInput, RootModel[Annotated[DbPlan | Review, Field(discriminator="action")]]
):
    pass


class LocalDbTool(LocalPlanTool):
    name = DbTool.name
    description = DbTool.description
    input_model = LocalDbInput
    capabilities = DbTool.capabilities
    read_only = True
    metadata = DbMetadata
    request = DbReview
    scope_keys = ("db_source_id",)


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

    async def workspace_changed(self, slot: AgentApp) -> bool:
        if slot.key[0] == STANDALONE:
            return slot.workspace_changed()
        return await super().workspace_changed(slot)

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
        *,
        auto_delegate: bool,
    ) -> FastAPI:
        make_private_dir(self._cwd)
        tool = DbTool(self._db, self._services.workspace_files, workspace)
        return await self._planner_app(
            config,
            label,
            str(self._cwd),
            LocalDbTool(tool) if isinstance(config, LocalProvider) else tool,
            db_system_prompt(config.kind),
            (project.id, workspace.id),
        )
