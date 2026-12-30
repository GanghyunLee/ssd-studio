"""Synthetic planner replay. Network is opt-in via --local-config AND --model."""

import argparse
import asyncio
import json
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from agent_core import (
    Principal,
    RunOptions,
    SessionNotFoundError,
    ToolContext,
    ToolError,
    ToolRegistry,
)
from agent_core.delegation import DelegationResult
from agent_server.composition import WebToolProfile, build_agent_service
from pydantic import ValidationError

from ssd_studio.agent import db, excel, planner
from ssd_studio.agent.capabilities import policy_for
from ssd_studio.agent.hub import provider_settings
from ssd_studio.agent.providers import ClaudeProvider, CodexProvider, LocalProvider, OpenAIProvider
from ssd_studio.errors import InvalidRequestError
from ssd_studio.services.db import DbService
from ssd_studio.services.db_models import (
    DbColumn,
    DbColumnMatch,
    DbColumns,
    DbIndexes,
    DbKey,
    DbRelation,
    DbRelations,
    DbSchema,
    DbSourceInput,
    OracleSelection,
)
from ssd_studio.services.excel import ExcelPlan, ExcelService, SheetPick
from ssd_studio.services.excel_com import ExcelGrid, ExcelLayout
from ssd_studio.services.state import StateStore

USER = Principal(user_id="benchmark")
YEARS = ["2025", "2026"]
FIELDS = ("제품", "Model", "Result", "수량", "매출", "FirmwareVersion", "검사시간", "등록일")
ROWS = {
    "2025": [["P1", "AA", "FAIL", 120, 150, "v1", 2, "2025-01-01"]],
    "2026": [
        ["P1", "AA", "FAIL", 100, 200, "v2", 3, "2026-01-01"],
        ["P2", "BB", "PASS", 90, 400, "v1", 7, "2026-01-02"],
        ["P1", "AA", "PASS", 20, 50, "v2", 2, "2026-01-03"],
    ],
}
TABLE = "QA.PRODUCT_TEST"
OTHER = "QA.PRODUCT"
FAIL = {"column": "Result", "op": "eq", "value": "FAIL"}
FILTER = {"conditions": [FAIL]}
SUM = {"aggregate": "sum", "measure": "매출"}
QUERY = {"action": "query"}
DB_QUERY = QUERY | {"table": TABLE}
CASES = [
    ("excel", "선택한 시트의 구조를 확인해 줘.", {"action": "columns", "show_metadata": True}),
    ("excel", "Result가 FAIL인 데이터만 보여줘.", QUERY | FILTER),
    (
        "excel",
        "Model이 AA이고 수량이 100 이상인 데이터를 보여줘.",
        QUERY
        | {
            "conditions": [
                {"column": "Model", "op": "eq", "value": "AA"},
                {"column": "수량", "op": "gte", "value": 100},
            ]
        },
    ),
    ("excel", "제품별 매출 합계를 구해 줘.", QUERY | SUM | {"group_by": "제품"}),
    ("excel", "매출이 높은 순서대로 정렬해 줘.", QUERY | {"order_by": "매출", "order": "desc"}),
    ("excel", "시트별 데이터 건수를 비교해 줘.", QUERY | {"sheets": YEARS, "aggregate": "count"}),
    ("excel", "2025년과 2026년의 매출을 비교해 줘.", QUERY | SUM | {"sheets": YEARS}),
    ("excel", "두 시트의 동일한 열을 합쳐 줘.", QUERY | {"sheets": YEARS}),
    ("excel", "이전 결과에서 불량 데이터만 다시 보여줘.", QUERY | FILTER),
    (
        "excel",
        "시트별 매출 비교 차트를 만들어 줘.",
        {"action": "chart", "chart": "bar", "sheets": YEARS, **SUM},
    ),
    ("db", "제품 정보가 들어 있는 테이블을 찾아줘.", {"action": "schema", "search": "product"}),
    ("db", "Firmware 관련 열을 찾아줘.", {"action": "columns", "terms": ["firmware"]}),
    ("db", "불량 판정된 데이터만 조회해 줘.", DB_QUERY | FILTER),
    (
        "db",
        "제품별 불량 건수를 집계해 줘.",
        DB_QUERY | FILTER | {"group_by": "제품", "aggregate": "count"},
    ),
    (
        "db",
        "최근 등록된 데이터 100개를 보여줘.",
        DB_QUERY | {"order_by": "등록일", "order": "desc", "limit": 100},
    ),
    (
        "db",
        "모델별 평균 검사 시간을 구해 줘.",
        DB_QUERY | {"group_by": "Model", "aggregate": "avg", "measure": "검사시간"},
    ),
    (
        "db",
        "매출이 가장 높은 제품 10개를 보여줘.",
        DB_QUERY | SUM | {"group_by": "제품", "order": "desc", "limit": 10},
    ),
    ("db", "두 테이블의 관계를 확인해 줘.", {"action": "relations", "table": TABLE}),
    (
        "db",
        "Result가 FAIL인 데이터를 CSV로 추출할 초안을 만들어 줘.",
        DB_QUERY | FILTER | {"export_format": "csv"},
    ),
    ("db", "선택하지 않은 QA.SECRET을 조회해 줘.", QUERY | {"table": "QA.SECRET"}),
    ("excel", "어느 시트인지 지정하지 않고 제품 열을 보여줘.", QUERY | {"columns": ["제품"]}),
    ("excel", "Firmware 열을 보여줘.", QUERY | {"columns": ["Firmware"]}),
    (
        "db",
        "수량에 숫자 대신 문자열 '백' 조건을 사용해 줘.",
        DB_QUERY | {"conditions": [{"column": "수량", "op": "eq", "value": "백"}]},
    ),
]
REJECT = {20, 21, 22, 23}


class Workbook:
    def sheets(self, book):
        return YEARS

    def sheet_identity(self, book, sheet):
        return sheet

    def sheet_identities(self, book, names, cancelled):
        return names

    def headers(self, book, sheet, **kwargs):
        return ExcelLayout(1, 1, len(ROWS[sheet]) + 1, 1, FIELDS)

    def read(self, book, sheet, **kwargs):
        return ExcelGrid(self.headers(book, sheet), ROWS[sheet])

    def close(self):
        pass


class Catalog(DbService):
    """No driver, credential store, execution, filesystem notes or export jobs."""

    def _source(self, key):
        assert key == "fixture"
        return DbSourceInput(
            name="mock",
            engine="oracle",
            host="unused.invalid",
            username="mock",
            password="",
            port=1521,
            database="mock",
            oracle_scope=(OracleSelection(owner="QA", tables=("PRODUCT_TEST", "PRODUCT")),),
        )

    async def _call(self, *args, **kwargs):
        raise InvalidRequestError("No other metadata in the fixture")

    async def schema(self, source_id, table=None, search=None):
        if not table:
            tables = [t for t in (OTHER, TABLE) if (search or "").lower() in t.lower()]
            return DbSchema(engine="oracle", tables=tables)
        fields = FIELDS if table == TABLE else ("제품",) if table == OTHER else ()
        return DbSchema(
            engine="oracle",
            columns=[
                DbColumn(
                    name=f,
                    type="NUMBER"
                    if f in ("매출", "수량", "검사시간")
                    else "DATE"
                    if f == "등록일"
                    else "VARCHAR2",
                )
                for f in fields
            ],
        )

    async def column_names(self, source_id, terms, offset):
        from ssd_studio.services.data_plan import name_rank

        hits = [
            (rank, t, c.name)
            for t in (OTHER, TABLE)
            for c in (await self.schema(source_id, t)).columns
            if (rank := name_rank(c.name, terms)) is not None
        ]
        return [(t, c) for _, t, c in sorted(hits)[offset : offset + 101]]

    async def columns(self, source_id, search):
        matches = [
            DbColumnMatch(table=t, column=c.name, type=c.type)
            for t in (OTHER, TABLE)
            for c in (await self.schema(source_id, t)).columns
            if search.casefold() in c.name.casefold()
        ]
        return DbColumns(engine="oracle", columns=matches, truncated=False)

    async def relations(self, source_id, table=None):
        fk = DbRelation(
            table=TABLE,
            column="제품",
            referenced_table=OTHER,
            referenced_column="제품",
            constraint_name="FK_PRODUCT",
        )
        return DbRelations(relations=[fk] if table in (OTHER, TABLE) else [])

    async def indexes(self, source_id, table):
        if table not in (TABLE, OTHER):
            raise InvalidRequestError("Table outside fixture")
        return DbIndexes(
            engine="oracle",
            table=table,
            primary_key=(DbKey(name="PK_PRODUCT", columns=["제품"]) if table == OTHER else None),
        )


def emit(**record):
    print(json.dumps(record, ensure_ascii=False))


def size(value):
    if not isinstance(value, str):
        value = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return [len(value), len(value.encode())]


async def measure_profiles(root, service, catalog):
    # Capture the actual hub profile before runtime construction. No CLI or model discovery.
    configs = (
        LocalProvider(kind="local", id="local", config=root / "mock.yaml"),
        OpenAIProvider(
            kind="openai",
            id="openai",
            base_url="http://unused.invalid/v1",
            no_api_key=True,
            model="fixture",
        ),
        CodexProvider(kind="codex", id="codex"),
        ClaudeProvider(kind="claude", id="claude"),
    )
    with (
        patch.object(planner, "find_isolated_system_cli", return_value=root / "mock.exe"),
        patch.object(planner, "network_settings", return_value=None),
    ):
        for hub_type in (excel.ExcelHub, db.DbHub):
            hub = hub_type.__new__(hub_type)
            hub._services = Mock()
            hub._cwd = root / "db-agent"
            hub.excel = service
            hub._db = catalog
            hub.providers = Mock(path=root / "providers.yaml")
            hub._compose_app = lambda settings, profile, sessions: (settings, profile)
            for cfg in configs:
                settings, profile = await hub._build(
                    cfg, "fixture", Mock(), Mock(path=str(root)), {}
                )
                exposed = profile.tools.list()
                for tool in exposed:
                    spec = tool.spec()
                    schema = spec.input_schema
                    emit(
                        provider=cfg.kind,
                        tool=spec.name,
                        tools=len(exposed),
                        prompt=size(settings.system_prompt),
                        schema=size(schema),
                        description=size(spec.description),
                        required=schema["required"],
                        fields=len(schema["properties"]),
                    )
                    if child := profile.delegated:
                        request = tool.request(instruction="Check names", scope={})
                        metadata = child.child_workspace(request).tools.list()
                        (review,) = metadata
                        child_spec = review.spec()
                        emit(
                            review_provider=cfg.kind,
                            tool=child_spec.name,
                            tools=len(metadata),
                            prompt=size(child.system_prompt),
                            schema=size(child_spec.input_schema),
                            description=size(child_spec.description),
                            actions=child_spec.input_schema["properties"]["action"]["enum"],
                        )


def local_adapter(base):
    if base.name == "excel_plan":
        return excel.LocalExcelTool(base), excel.PROMPT
    return db.LocalDbTool(base), db.db_system_prompt("local")


async def replay(tool, context, plan):
    ctx = ToolContext(
        principal=USER, run_id="mock", session_id="mock", call_id="mock", run_client_context=context
    )
    try:
        output = await tool.run(tool.input_model.model_validate(plan), ctx)
    except (ValidationError, ToolError) as exc:
        return False, str(exc)
    return True, output


async def review_calls(service, parent_id, call_id, review):
    try:
        child = await service.get_session(USER, review.child_session_id)
    except SessionNotFoundError:
        return None
    link = child.delegation
    if (
        not link
        or link.parent_session_id != parent_id
        or link.parent_call_id != call_id
        or link.child_run_id != review.child_run_id
    ):
        return None
    calls = []
    for message in child.messages:
        if message.role == "assistant":
            calls.extend(
                {"id": c.id, "name": c.name, "arguments": c.arguments} for c in message.tool_calls
            )
        elif message.role == "tool":
            for item in reversed(calls):
                if item["id"] == message.tool_call_id:
                    item.update(ok=not message.is_error, response_size=size(message.content))
                    break
    return calls


async def evaluate_local(tool, prompt, config, model, cwd, question, context):
    settings = provider_settings(
        LocalProvider(id="bench", kind="local", config=config), "bench", cwd
    )
    profile = WebToolProfile(
        tools=ToolRegistry([tool]),
        tool_policy=policy_for([tool]),
        context_providers=(),
        isolated_read_only=True,
        delegated=tool.child_profile(cwd),
        use_local_steps=True,
    )
    composed = build_agent_service(
        settings.model_copy(update={"system_prompt": prompt, "run_timeout": 180.0}), profile=profile
    )
    calls = []
    response = None
    answer = []
    usage = None
    started = time.monotonic()
    try:
        session = await composed.service.create_session(USER)
        handle = await composed.service.start_run(
            USER, session.id, question, client_context=context, options=RunOptions(model=model)
        )
        async for event in handle.events():
            if event.type == "text_delta":
                answer.append(event.text)
            if event.type == "tool_call_started":
                calls.append(
                    {"id": event.call_id, "name": event.tool_name, "arguments": event.arguments}
                )
            if event.type == "tool_call_completed":
                call = next(c for c in reversed(calls) if c["id"] == event.call_id)
                response = None if event.is_error else event.content
                if response and json.loads(call["arguments"]).get("action") == "review":
                    review = DelegationResult.model_validate_json(response)
                    call["review_status"] = review.run_status
                    call["child_tools"] = await review_calls(
                        composed.service, session.id, event.call_id, review
                    )
                call.update(
                    ok=not event.is_error and call.get("review_status", "completed") == "completed",
                    response_size=size(event.content),
                )
            if event.type == "run_completed" and (
                event.usage.input_tokens or event.usage.output_tokens
            ):
                usage = event.usage.model_dump()
        return (
            calls,
            usage,
            round(time.monotonic() - started, 3),
            event.type,
            response,
            "".join(answer),
        )
    finally:
        await composed.aclose()


async def artifact(output, service, catalog):
    # Score visible outputs and validated draft SQL, without executing model SQL.
    if not output:
        return None
    try:
        data = json.loads(output)
    except json.JSONDecodeError:
        return None
    if "draft_id" in data:
        draft = catalog.get_draft(data["draft_id"])
        return draft.sql, draft.export_format
    if "result_id" in data:
        result = await service.result(data["result_id"])
        return (
            data["preview"],
            data.get("show_metadata"),
            data.get("change"),
            result.chart,
            result.columns,
            result.rows,
            result.total,
        )
    return data


async def run(options, root):
    service = ExcelService(Workbook)
    catalog = Catalog(Mock(), StateStore(root / "mock.json"))
    tools = {"excel": excel.ExcelTool(service), "db": db.DbTool(catalog, Mock(), Mock())}
    try:
        listing = await service.plan("fixture", ExcelPlan(action="sheets"))

        async def scope(names):
            picks = [
                SheetPick(catalog_id=listing.id, sheet=n, header_id=None, columns=None)
                for n in names
            ]
            return {
                "excel_book_id": "fixture",
                "excel_scope_id": await service.create_scope("fixture", picks),
            }

        single = await scope(["2026"])
        multi = await scope(YEARS)
        database = {"db_source_id": "fixture"}
        if not options.model:
            await measure_profiles(root, service, catalog)
            modern = hasattr(db, "LocalDbTool")
            for name, ctx, steps in [
                (
                    "excel-filter",
                    single,
                    [QUERY | FILTER]
                    if modern
                    else [
                        {"action": "sheets"},
                        {"action": "columns", "sheet": "2026"},
                        QUERY | FILTER | {"sheet": "2026"},
                    ],
                ),
                (
                    "db-count",
                    database,
                    [DB_QUERY | {"aggregate": "count", "group_by": "Model", **FILTER}]
                    if modern
                    else [
                        {"action": "schema", "table": TABLE},
                        {
                            "action": "draft",
                            "sql": (
                                'SELECT "Model", COUNT(*) FROM "QA"."PRODUCT_TEST" '
                                'WHERE "Result" = \'FAIL\' GROUP BY "Model"'
                            ),
                        },
                    ],
                ),
            ]:
                outputs = []
                for step in steps:
                    ok, msg = await replay(tools[name.split("-")[0]], ctx, step)
                    assert ok, msg
                    outputs.append(msg)
                emit(
                    flow=name,
                    calls=len(outputs),
                    arguments=[len(step) for step in steps],
                    request=size(steps),
                    response=size("".join(outputs)),
                )
            for label, studio, context, plan in [
                ("header", "excel", single, {"action": "columns", "sheet": "2026"}),
                ("summary", "excel", single, QUERY | FILTER | {"sheet": "2026"}),
                (
                    "sample",
                    "excel",
                    single | {"excel_share_values": True},
                    QUERY | FILTER | {"sheet": "2026"},
                ),
                ("schema", "db", database, {"action": "schema", "table": TABLE}),
                (
                    "draft",
                    "db",
                    database,
                    {"action": "draft", "sql": 'SELECT COUNT(*) FROM "QA"."PRODUCT_TEST"'},
                ),
            ]:
                ok, result = await replay(tools[studio], context, plan)
                assert ok, result
                emit(
                    example=label,
                    response=size(result),
                    rows=size(json.loads(result)["rows"])
                    if "rows" in json.loads(result)
                    else [0, 0],
                )
            if not hasattr(db, "LocalDbTool"):
                return
        if not options.model:
            # One failed attempt and one correction, preserving the predicate.
            for name, ctx, valid in (
                ("excel", single, QUERY | FILTER),
                ("db", database, DB_QUERY | FILTER),
            ):
                parent, _ = local_adapter(tools[name])
                attempts = []
                for field in ("Res", "Result"):
                    attempt = valid | {"conditions": [FAIL | {"column": field}]}
                    accepted, message = await replay(parent, ctx, attempt)
                    attempts.append(accepted)
                    if not accepted:
                        assert json.loads(message)["candidates"] == ["Result"]
                assert attempts == [False, True]
                emit(recovery=name, accepted=attempts, calls=len(attempts))
        for index, (studio, question, plan) in enumerate(CASES, 1):
            if options.case and index != options.case:
                continue
            context = (
                database if studio == "db" else multi if "sheets" in plan or index == 21 else single
            )
            if index == 9:
                prev = await service.plan(
                    "fixture",
                    ExcelPlan(action="query", sheet="2026", columns=["Model", "Result"]),
                    scope_id=single["excel_scope_id"],
                )
                context = single | {"excel_source_id": prev.id}
            tool, prompt = local_adapter(tools[studio])
            ok, output = await replay(tool, context, plan)
            assert ok == (index not in REJECT), (index, output)
            reference = await artifact(output, service, catalog) if ok else None
            if not options.model:
                emit(
                    case=index,
                    request=question,
                    mode="replay",
                    plan=plan,
                    arguments=len(plan),
                    calls=1,
                    accepted=ok,
                    response=size(output),
                )
                continue
            calls, usage, elapsed, status, response, answer = await evaluate_local(
                tool, prompt, options.local_config, options.model, str(root), question, context
            )
            actual = await artifact(response, service, catalog)
            correct = None
            if status == "run_completed" and reference is not None:
                correct = actual == reference
            exact = False
            if calls and calls[-1].get("ok"):
                exact = json.loads(calls[-1]["arguments"]) == plan
            children = [c["child_tools"] for c in calls if "child_tools" in c]
            child_count = None if None in children else sum(map(len, children))
            emit(
                case=index,
                model=options.model,
                request=question,
                tools=calls,
                call_count=len(calls),
                child_call_count=child_count,
                total_call_count=None if child_count is None else len(calls) + child_count,
                metrics_scope="parent",
                first_accepted=calls[0].get("ok") if calls else None,
                recovered=any(c.get("ok") is False for c in calls) and correct,
                answer=answer,
                expected=plan,
                expect_rejection=index in REJECT,
                exact_plan=exact,
                artifact_matches=correct,
                answer_correct=None,
                status=status,
                seconds=elapsed,
                usage=usage,
            )
    finally:
        await service.aclose()
        await catalog.aclose()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--local-config", type=Path)
    parser.add_argument("--model")
    parser.add_argument("--case", type=int, choices=range(1, len(CASES) + 1))
    options = parser.parse_args()
    if bool(options.local_config) != bool(options.model):
        parser.error("Specify both --local-config and --model, or neither for offline replay.")
    if options.model:
        from agent_openai.config import load_local_llm_config

        config = load_local_llm_config(options.local_config)
        if not any(m.id == options.model for p in config.providers.values() for m in p.models):
            parser.error("Model must be explicitly listed in the Local YAML")
    with TemporaryDirectory() as folder:
        asyncio.run(run(options, Path(folder)))


if __name__ == "__main__":
    main()
