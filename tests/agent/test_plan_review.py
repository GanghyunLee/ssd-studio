"""Real Local adapter, loopback scripted completions and isolated synthetic data."""

import asyncio
import json
import runpy
from argparse import Namespace
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest
from pydantic import ValidationError

from ssd_studio.agent import mount
from ssd_studio.agent.db import DbTool, LocalDbTool
from ssd_studio.agent.excel import ExcelTool, LocalExcelTool
from ssd_studio.services import db_driver
from ssd_studio.services.db_models import DbColumn, DbSchema
from ssd_studio.services.excel import ExcelService

from .conftest import World, running_studio
from .test_db import _register
from .test_db import credentials as credentials
from .test_delegation import PROVIDERS, _call, _completion, _model_server, _wire_tools
from .test_excel import API, BOOK, PRIVATE_LABEL, PRIVATE_VALUE, SHEET, ExcelPort, applied_scope


@pytest.mark.parametrize("base,local", [(DbTool, LocalDbTool), (ExcelTool, LocalExcelTool)])
def test_review_schema_and_validation(base, local) -> None:
    tool = base.__new__(base)
    assert tool.spec().input_schema["required"] == ["action"]
    wrapped = local(tool)
    review = wrapped.input_model.model_validate({"action": "review", "instruction": "Inspect"})
    assert wrapped.timeout_for(review) == float("inf")
    ordinary = "sheets" if base == ExcelTool else "schema"
    assert (
        wrapped.timeout_for(wrapped.input_model.model_validate({"action": ordinary}))
        == tool.timeout
    )
    for parent, enabled in ((tool, False), (wrapped, True), (tool, False)):
        props = parent.spec().input_schema["properties"]
        assert ("review" in props["action"]["enum"]) is enabled
        assert ("instruction" in props) is enabled
        assert "format" not in props["action"]["enum"]
    for invalid in (
        '{"action":',
        "{}",
        '{"action":"invalid"}',
        '{"action":"review","instruction":" "}',
        '{"action":"review","instruction":"inspect","target":"external"}',
        '{"action":"review","instruction":"inspect","sheet":"other"}',
        '{"action":"query","conditions":[{"column":"X","op":"oops","value":0}]}',
        '{"action":"query","aggregate":"count","measure":"X"}',
        '{"action":"query","limit":true}',
    ):
        with pytest.raises(ValidationError):
            wrapped.input_model.model_validate_json(invalid)


@pytest.mark.parametrize("tool", [DbTool, LocalDbTool])
def test_db_wire_rejects_lossy_decimals(tool) -> None:
    def parse(value: str):
        return tool.input_model.model_validate_json(
            '{"action":"query","table":"T","conditions":[{"column":"Amount","op":"eq","value":'
            + value
            + "}]}"
        )

    for token in ("123456789123456789.1", "1.0000000000000001", "0.099999999999999999", "1e-500"):
        with pytest.raises(ValidationError, match="precision"):
            parse(token)
    for token in ("0.125", "123456789123456789"):
        model = parse(token)
        assert getattr(model, "root", model).conditions[0].value == json.loads(token)


@pytest.mark.usefixtures("credentials")
@pytest.mark.parametrize("studio", ["excel", "db"])
async def test_isolated_local_metadata_review(
    studio: str, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    excel = studio == "excel"
    name = studio + "_plan"
    port = ExcelPort()
    monkeypatch.setattr(mount, "ExcelService", lambda: ExcelService(lambda: port))
    schema = DbSchema(engine="mysql", columns=[DbColumn(name="Value", type="int")])
    lookup = Mock(return_value=schema)
    monkeypatch.setattr(db_driver, "inspect_schema", lookup)
    monkeypatch.setattr(db_driver, "test_connection", Mock())
    execute = Mock(side_effect=AssertionError("No execution"))
    monkeypatch.setattr(db_driver, "execute_query", execute)
    query = {"action": "query", "aggregate": "count"}
    if not excel:
        query.update(table="T")
    child_lookup = {"action": "columns"} if excel else {"action": "schema", "table": "T"}
    review = {"action": "review", "instruction": "Find numeric fields"}
    parent = [review, query]
    child = [query, child_lookup]

    def reply(model: str, messages: list[dict[str, Any]]) -> Any:
        delegated = "Inspect only the requested metadata" in messages[0]["content"]
        sequence = child if delegated else parent
        count = sum(m["role"] == "tool" for m in messages)
        if count < len(sequence):
            return _call(model, name, sequence[count])
        return _completion(model, {"content": "Value only" if delegated else "Done"})

    async with (
        _model_server(world, reply=reply) as requests,
        running_studio(world, PROVIDERS) as app,
        app.client() as client,
    ):
        if excel:
            context = {"excel_book_id": BOOK, "excel_scope_id": await applied_scope(client)}
        else:
            context = {"db_source_id": await _register(client)}
        base = f"/{studio}-agent/{world.workspace_id}/local/api/sessions"
        sid = (await client.post(base)).raise_for_status().json()["id"]
        call = app.stream(
            f"{base}/{sid}/messages",
            {
                "content": "parent-only",
                "options": {"model": "selected-model"},
                "client_context": context,
            },
        )
        await asyncio.wait_for(call.start(), 15)
        assert call.events[-1]["type"] == "run_completed", call.text
        events = [e for e in call.events if e["type"] == "tool_call_completed"]
        assert len(events) == 2 and not any(e["is_error"] for e in events), events
        # The fixture reuses a provider call ID across steps. The UI de-duplicates by ID.
        assert events[0]["call_id"] != events[1]["call_id"]
        assert json.loads(events[0]["content"])["model_summary"] == "Value only"
        assert len(requests) == 6
        for i, request in enumerate(requests):
            assert request["model"] == "selected-model"
            assert set(_wire_tools(request)) == {name}
            props = _wire_tools(request)[name]["parameters"]["properties"]
            assert ("review" in props["action"]["enum"]) == (i not in (1, 2, 3))
            if i in (1, 2, 3):
                assert "parent-only" not in repr(request) and "aggregate" not in props
                assert "query" not in props["action"]["enum"]
            assert all(v not in repr(request) for v in context.values())
            assert PRIVATE_LABEL not in repr(request) and str(PRIVATE_VALUE) not in repr(request)
        assert "Metadata only" in repr(requests[2])
        assert "Value" in repr(requests[3])
        summary = json.loads(events[1]["content"])
        if excel:
            assert not summary["values_shared"] and summary["total"] == 1
            assert sum(c[0] == "read" for c in port.calls) == 1
        else:
            assert list(summary) == ["draft_id"] and lookup.call_count == 2
        execute.assert_not_called()


@pytest.mark.parametrize("steps,attempts", [(2, 1), (8, 3)])
async def test_local_review_respects_steps_and_repeat_guard(
    world: World, tmp_path: Path, capsys, steps: int, attempts: int
) -> None:
    benchmark = runpy.run_path(str(Path(__file__).parents[2] / "benchmarks/planner_eval.py"))

    def reply(model: str, messages: list[dict[str, Any]]) -> Any:
        count = sum(m["role"] == "tool" for m in messages)
        if "Inspect only the requested metadata" in messages[0]["content"]:
            if count < attempts:
                return _call(model, "excel_plan", {"action": "columns"})
        elif not count:
            return _call(model, "excel_plan", {"action": "review", "instruction": "Check names"})
        return _completion(model, {"content": "Done"})

    async with _model_server(world, steps=steps, reply=reply) as requests:
        options = Namespace(
            model="selected-model", local_config=world.data_dir / "local.yaml", case=2
        )
        await benchmark["run"](options, tmp_path)
    record = json.loads(capsys.readouterr().out)
    assert record["tools"][0]["review_status"] == "completed"
    assert not requests[-2].get("tools")
    assert [item["ok"] for item in record["tools"][0]["child_tools"]] == [True, True, False][
        :attempts
    ]


async def test_review_after_filter_invalidates_auto_apply(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    port = ExcelPort()
    monkeypatch.setattr(mount, "ExcelService", lambda: ExcelService(lambda: port))
    steps = [
        {
            "action": "filter",
            "sheet": SHEET,
            "conditions": [{"column": "Value", "op": "gt", "value": 0}],
        },
        {"action": "review", "instruction": "Check column names"},
    ]

    def reply(model: str, messages: list[dict[str, Any]]) -> Any:
        count = sum(m["role"] == "tool" for m in messages)
        if count == len(steps) or "Inspect only the requested metadata" in messages[0]["content"]:
            return _completion(model, {"content": "Done"})
        return _call(model, "excel_plan", steps[count])

    async with (
        _model_server(world, reply=reply),
        running_studio(world, PROVIDERS) as app,
        app.client() as client,
    ):
        base = f"/excel-agent/{world.workspace_id}/local/api/sessions"
        sid = (await client.post(base)).raise_for_status().json()["id"]
        call = app.stream(
            f"{base}/{sid}/messages",
            {
                "content": "Prepare filter and check names",
                "options": {"model": "selected-model"},
                "client_context": {
                    "excel_book_id": BOOK,
                    "excel_scope_id": await applied_scope(client),
                },
            },
        )
        await asyncio.wait_for(call.start(), 15)
        assert call.events[-1]["type"] == "run_completed", call.text
        preview, review = [e for e in call.events if e["type"] == "tool_call_completed"]
        assert json.loads(review["content"])["run_status"] == "completed"
        summary = json.loads(preview["content"])
        assert summary["change"]
        blocked = await client.post(
            f"{API}/auto-apply",
            json={
                "session_id": sid,
                "run_id": preview["run_id"],
                "book_id": BOOK,
                "result_id": summary["result_id"],
            },
        )
        assert blocked.status_code == 409, blocked.text
        assert not port.changes


@pytest.mark.parametrize("review", [False, True])
async def test_benchmark_local_mode_against_mock_only(
    world: World, tmp_path: Path, capsys, review: bool
) -> None:
    benchmark = runpy.run_path(str(Path(__file__).parents[2] / "benchmarks/planner_eval.py"))

    def reply(model: str, messages: list[dict[str, Any]]) -> Any:
        count = sum(m["role"] == "tool" for m in messages)
        if "Inspect only the requested metadata" in messages[0]["content"]:
            if count:
                return _completion(model, {"content": "Result"})
            return _call(model, "excel_plan", {"action": "columns"})
        if review and not count:
            return _call(model, "excel_plan", {"action": "review", "instruction": "Find Result"})
        if count == 2:
            return _completion(model, {"content": "ready"})
        return _call(
            model,
            "excel_plan",
            {
                "action": "query",
                "conditions": [
                    {"column": "Result" if count else "Res", "op": "eq", "value": "FAIL"}
                ],
            },
        )

    async with _model_server(world, reply=reply) as requests:
        options = Namespace(
            model="selected-model", local_config=world.data_dir / "local.yaml", case=2
        )
        await benchmark["run"](options, tmp_path)
        assert len(requests) == (5 if review else 3)
    record = json.loads(capsys.readouterr().out)
    assert record["first_accepted"] is review and record["recovered"] is not review
    assert record["child_call_count"] == int(review)
    assert record["total_call_count"] == 2 + int(review)
    if review:
        assert record["tools"][0]["child_tools"][0]["ok"]
    assert record["artifact_matches"] and record["call_count"] == 2
    assert record["usage"] is None
