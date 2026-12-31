from __future__ import annotations

import asyncio
import json
import re
import threading
from collections.abc import AsyncIterator
from dataclasses import replace
from typing import Any

import httpx
import pytest
from agent_codex import CodexRuntime
from agent_core.testing import text_response, tool_call_response

from ssd_studio.agent import excel as agent_excel
from ssd_studio.agent import mount, planner
from ssd_studio.agent.prompt import load_prompt
from ssd_studio.services.excel import ExcelPlan, ExcelResult, ExcelService
from ssd_studio.services.excel_com import ExcelGrid, ExcelLayout

from .conftest import FakeBuilds, Studio, World, parse_sse, running_studio

API = "/api/studio/excel"
BOOK = "selected-book"
OTHER = "other-book"
SHEET = "Sheet1"
PRIVATE_LABEL = "private-category"
PRIVATE_VALUE = 918273645
LAYOUT = ExcelLayout(2, 4, 5, 4, ("Category", "Value"))


def test_excel_prompt_examples_are_valid_preview_plans() -> None:
    assert agent_excel.ExcelTool.timeout == 300.0
    prompt = load_prompt("excel")
    assert prompt == agent_excel.PROMPT
    assert not re.search("[가-힣]", prompt)
    assert "Reply briefly in the user's language" in prompt
    assert "concise English for internal reasoning" in prompt and "Preserve exact names" in prompt
    plans = [
        ExcelPlan.model_validate_json(line) for line in prompt.splitlines() if line.startswith("{")
    ]
    assert {"query", "filter", "chart"} <= {plan.action for plan in plans}
    assert {plan.action for plan in plans if plan.show_metadata} == {"sheets", "columns"}
    with pytest.raises(ValueError, match="show_metadata"):
        ExcelPlan(action="query", sheet=SHEET, show_metadata=True)


class ExcelPort:
    def __init__(self) -> None:
        self.calls: list[tuple[object, ...]] = []
        self.changes: list[object] = []
        self.header_requests: list[int | None] = []

    def books(self) -> list[dict[str, str]]:
        self.calls.append(("books",))
        return [{"id": BOOK, "name": "Selected"}, {"id": OTHER, "name": "Other"}]

    def sheets(self, book_id: str) -> list[str]:
        self.calls.append(("sheets", book_id))
        return [SHEET]

    def selection(self, book_id: str, header_index: int) -> tuple[str, object, ExcelLayout]:
        self.calls.append(("selection", book_id, header_index))
        assert header_index == 3
        return SHEET, self.sheet_identity(book_id, SHEET), replace(LAYOUT, selection="D2:E5")

    def headers(
        self,
        book_id: str,
        sheet: str,
        *,
        header_row: int | None = None,
        selection: str | None = None,
        header_index: int | None = None,
    ) -> ExcelLayout:
        self.calls.append(("headers", book_id, sheet))
        self.header_requests.append(header_row)
        assert header_row in (None, LAYOUT.header_row)
        return replace(LAYOUT, selection=selection)

    def read(
        self,
        book_id: str,
        sheet: str,
        *,
        header_row: int | None = None,
        selection: str | None = None,
        restricted: bool = False,
        cancelled: threading.Event | None = None,
    ) -> ExcelGrid:
        self.calls.append(("read", book_id, sheet))
        assert header_row in (None, LAYOUT.header_row)
        return ExcelGrid(replace(LAYOUT, selection=selection), [[PRIVATE_LABEL, PRIVATE_VALUE]])

    def sheet_identities(
        self, book_id: str, names: list[str], cancelled: threading.Event
    ) -> list[object]:
        return [self.sheet_identity(book_id, name) for name in names]

    def sheet_identity(self, book_id: str, sheet: str) -> object:
        return (book_id, sheet)

    def filter(
        self,
        book_id: str,
        sheet: str,
        criteria: dict[int, str],
        *,
        expected_sheet: object,
        expected_layout: ExcelLayout,
    ) -> object:
        assert expected_sheet == self.sheet_identity(book_id, sheet)
        assert expected_layout == LAYOUT
        self.calls.append(("filter", book_id, sheet, criteria))
        return self.change()

    def insert(
        self,
        book_id: str,
        sheet: str,
        kind: str,
        labels: list[str],
        values: list[float],
        *,
        expected_sheet: object,
        expected_layout: ExcelLayout,
    ) -> object:
        assert expected_sheet == self.sheet_identity(book_id, sheet)
        assert expected_layout == LAYOUT
        self.calls.append(("insert", book_id, sheet, kind, labels, values))
        return self.change()

    def change(self) -> object:
        token = object()
        self.changes.append(token)
        return token

    def undo(self, book_id: str, sheet: str, change: object, *, expected_sheet: object) -> None:
        assert expected_sheet == self.sheet_identity(book_id, sheet)
        self.calls.append(("undo", book_id, sheet, change))

    def close(self) -> None:
        self.calls.append(("close",))


@pytest.fixture
def excel_port(monkeypatch: pytest.MonkeyPatch) -> ExcelPort:
    port = ExcelPort()
    monkeypatch.delenv("SSD_STUDIO_EXCEL_AUTOMATION", raising=False)
    monkeypatch.delenv("SSD_STUDIO_EXCEL_EXPORT", raising=False)
    monkeypatch.setattr(mount, "ExcelService", lambda: ExcelService(lambda: port))
    return port


@pytest.fixture
async def excel_studio(world: World, excel_port: ExcelPort) -> AsyncIterator[Studio]:
    async with running_studio(world) as running:
        yield running


def excel_base(studio: Studio) -> str:
    return f"/excel-agent/{studio.world.workspace_id}/mock"


async def session(client: httpx.AsyncClient, studio: Studio) -> str:
    response = await client.post(f"{excel_base(studio)}/api/sessions")
    assert response.status_code == 201, response.text
    return response.json()["id"]


@pytest.mark.parametrize("mount", ["excel-agent", "db-agent"])
async def test_chat_delegation_toggle_preserves_planner_sessions(
    excel_studio: Studio, mount: str
) -> None:
    path = excel_studio.world.data_dir / "providers.yaml"
    base = f"/{mount}/{excel_studio.world.workspace_id}/mock/api/sessions"
    async with excel_studio.client() as client:
        session_id = (await client.post(base)).raise_for_status().json()["id"]
        path.write_text(
            "auto_delegate: false\n" + path.read_text(encoding="utf-8"), encoding="utf-8"
        )
        response = await client.get(f"{base}/{session_id}")
        assert response.status_code == 200, response.text


async def applied_scope(client: httpx.AsyncClient, book: str = BOOK) -> str:
    listing = (
        (await client.post(f"{API}/inspect", json={"book_id": book})).raise_for_status().json()
    )
    result = await client.post(
        f"{API}/scopes",
        json={
            "book_id": book,
            "sheets": [
                {"sheet": SHEET, "catalog_id": listing["id"], "header_id": None, "columns": None}
            ],
        },
    )
    return result.raise_for_status().json()["scope_id"]


async def run_plan(
    studio: Studio,
    session_id: str,
    *,
    selected: str | None,
    scope_id: str | None = None,
    source_id: str | None = None,
    header_id: str | None = None,
    share_values: bool = False,
    column_scope: list[str] | None = None,
) -> tuple[dict[str, Any], str]:
    path = f"{excel_base(studio)}/api/sessions/{session_id}/messages"
    body: dict[str, Any] = {"content": "Preview the data", "client_context": {}}
    if selected is not None:
        body["client_context"]["excel_book_id"] = selected
    if scope_id is not None:
        body["client_context"]["excel_scope_id"] = scope_id
    if source_id is not None:
        body["client_context"]["excel_source_id"] = source_id
    if header_id is not None:
        body["client_context"]["excel_header_id"] = header_id
    if share_values:
        body["client_context"]["excel_share_values"] = True
    if column_scope is not None:
        body["client_context"]["excel_column_scope"] = column_scope

    call = studio.stream(path, body)
    await asyncio.wait_for(call.start(), 10)
    assert call.status == 200, call.text
    (completed,) = [
        event for event in parse_sse(call.text) if event["type"] == "tool_call_completed"
    ]
    assert completed["tool_name"] == "excel_plan"
    return completed, call.text


@pytest.mark.parametrize("show", [False, True])
async def test_excel_metadata_is_internal_unless_requested(
    excel_studio: Studio, builds: FakeBuilds, show: bool
) -> None:
    options = {"show_metadata": True} if show else {}
    builds.script = lambda: [
        tool_call_response("excel_plan", {"action": "sheets", **options}, "sheets"),
        text_response("Ready."),
        tool_call_response(
            "excel_plan", {"action": "columns", "sheet": SHEET, **options}, "columns"
        ),
        text_response("Ready."),
    ]
    async with excel_studio.client() as client:
        sid = await session(client, excel_studio)
        for action in ("sheets", "columns"):
            event, _ = await run_plan(
                excel_studio, sid, selected=BOOK, scope_id=await applied_scope(client)
            )
            summary = json.loads(event["content"])
            assert summary["preview"] == action
            assert summary["show_metadata"] is show
            if action == "columns":
                assert summary["names"] == ["Category", "Value"]
                assert summary["addresses"] == ["D", "E"]
            else:
                assert summary["names"] == [SHEET]


async def test_excel_tool_requires_user_selected_header_for_explicit_positive_row(
    excel_studio: Studio, excel_port: ExcelPort, builds: FakeBuilds
) -> None:
    builds.script = lambda: [
        tool_call_response(
            "excel_plan", {"action": "columns", "sheet": SHEET, "header_row": 5}, "arbitrary"
        ),
        text_response("Choose a header."),
        tool_call_response(
            "excel_plan", {"action": "columns", "sheet": SHEET, "header_row": 4}, "pinned"
        ),
        text_response("Columns ready."),
    ]
    async with excel_studio.client() as client:
        sid = await session(client, excel_studio)
        denied, stream = await run_plan(excel_studio, sid, selected=BOOK)
        assert denied["is_error"]
        assert PRIVATE_LABEL not in stream and str(PRIVATE_VALUE) not in stream
        assert excel_port.calls == []

        inspected = await client.post(
            f"{API}/inspect", json={"book_id": BOOK, "sheet": SHEET, "header_row": 4}
        )
        assert inspected.status_code == 200, inspected.text
        pinned, stream = await run_plan(
            excel_studio, sid, selected=BOOK, header_id=inspected.json()["id"]
        )
        assert not pinned["is_error"], pinned
        summary = json.loads(pinned["content"])
        assert summary["names"] == ["Category", "Value"]
        assert summary["addresses"] == ["D", "E"]
        assert summary["header_row"] == 4
        assert PRIVATE_LABEL not in stream and str(PRIVATE_VALUE) not in stream
        assert all(call[0] == "headers" for call in excel_port.calls)


@pytest.mark.parametrize("action", ["columns", "query"])
async def test_scoped_agent_only_receives_checked_fields(
    excel_studio: Studio, builds: FakeBuilds, action: str
) -> None:
    builds.script = lambda: [
        tool_call_response("excel_plan", {"action": action, "sheet": SHEET}, "scoped"),
        text_response("Done."),
    ]
    async with excel_studio.client() as client:
        inspected = await client.post(f"{API}/inspect", json={"book_id": BOOK, "sheet": SHEET})
        completed, stream = await run_plan(
            excel_studio,
            await session(client, excel_studio),
            selected=BOOK,
            header_id=inspected.json()["id"],
            column_scope=["E"],
            share_values=True,
        )
        summary = json.loads(completed["content"])
        assert not completed["is_error"] and summary["restricted_columns"] == 1
        assert summary["addresses"] == ["E"]
        assert "Category" not in completed["content"] and PRIVATE_LABEL not in stream
        if action == "query":
            assert summary["rows"] == [[PRIVATE_VALUE]]
        else:
            assert summary["names"] == ["Value"]


def test_result_summary_keeps_whole_rows_and_distinguishes_no_matches() -> None:
    result = ExcelResult(
        book_id=BOOK, sheet=SHEET, columns=["Category"], column_addresses=["D"], total=0, rows=[]
    )
    summary = agent_excel._data_summary(result, share_values=False)
    assert summary["total"] == 0 and summary["columns"] == ["Category"]
    assert "rows" not in summary
    result.rows = [[PRIVATE_LABEL], ["x" * 12000], ["later"]]
    result.total = 3
    summary = agent_excel._data_summary(result, share_values=True)
    assert summary["rows_truncated"] and summary["rows"] == [[PRIVATE_LABEL]]
    result.columns = ["a" * 250] * 1000
    result.column_addresses = [None] * 1000
    result.rows = [[PRIVATE_LABEL] * 1000]
    result.total = 1
    summary = agent_excel._data_summary(result, share_values=True)
    assert summary["columns_truncated"] and summary["column_count"] == 1000
    assert summary["rows_truncated"] and summary["rows"] == []


async def test_only_explicit_sharing_sends_a_bounded_sample(
    excel_studio: Studio, excel_port: ExcelPort, builds: FakeBuilds, monkeypatch: pytest.MonkeyPatch
) -> None:
    def read(
        book_id: str,
        sheet: str,
        *,
        header_row: int | None = None,
        selection: str | None = None,
        restricted: bool = False,
        cancelled: threading.Event | None = None,
    ) -> ExcelGrid:
        return ExcelGrid(LAYOUT, ([PRIVATE_LABEL, i] for i in range(31)))

    monkeypatch.setattr(excel_port, "read", read)
    builds.script = lambda: [
        tool_call_response(
            "excel_plan",
            {
                "action": "query",
                "sheet": SHEET,
                "document_title": "Matches",
                "conditions": [{"address": "E", "op": "gt", "value": 1}],
            },
            "query-call",
        ),
        text_response("Preview ready."),
    ]
    async with excel_studio.client() as client:
        completed, _ = await run_plan(
            excel_studio,
            await session(client, excel_studio),
            selected=BOOK,
            scope_id=await applied_scope(client),
            share_values=True,
        )
        summary = json.loads(completed["content"])
        assert summary["document"] and summary["values_shared"]
        assert summary["total"] == 29 and summary["rows_truncated"]
        assert summary["rows"] == [[PRIVATE_LABEL, i] for i in range(2, 22)]


async def test_result_api_reads_pages_from_one_snapshot(
    excel_studio: Studio, excel_port: ExcelPort, monkeypatch: pytest.MonkeyPatch
) -> None:
    def read(
        book_id: str,
        sheet: str,
        *,
        header_row: int | None = None,
        selection: str | None = None,
        restricted: bool = False,
        cancelled: threading.Event | None = None,
    ) -> ExcelGrid:
        excel_port.calls.append(("read", book_id, sheet))
        return ExcelGrid(LAYOUT, ([PRIVATE_LABEL, i] for i in range(1003)))

    monkeypatch.setattr(excel_port, "read", read)
    service = excel_studio.app.state.excel_hub.excel
    result = await service.plan(BOOK, ExcelPlan(action="query", sheet=SHEET))
    path = f"{API}/results/{result.id}"
    async with excel_studio.client() as client:
        first = (await client.get(path)).raise_for_status().json()
        assert first["offset"] == 0 and first["page_size"] == len(first["rows"]) == 500
        page = (
            (await client.get(path, params={"offset": 999, "limit": 2})).raise_for_status().json()
        )
        assert page["offset"] == 999 and page["total"] == 1003
        assert page["rows"] == [[PRIVATE_LABEL, 999], [PRIVATE_LABEL, 1000]]
        for invalid in ({"offset": -1}, {"limit": 0}, {"limit": 501}):
            assert (await client.get(path, params=invalid)).status_code == 422
        assert excel_port.calls == [("read", BOOK, SHEET)]


async def test_selection_is_only_captured_by_the_ui_and_pinned_for_the_agent(
    excel_studio: Studio, excel_port: ExcelPort, builds: FakeBuilds
) -> None:
    path = f"{API}/selection"
    body = {"book_id": BOOK, "header_index": 3}
    async with excel_studio.client(login=False) as client:
        assert (await client.post(path, json=body)).status_code == 401
    builds.script = lambda: [
        tool_call_response("excel_plan", {"action": "columns", "sheet": SHEET}, "columns"),
        text_response("Ready."),
    ]
    async with excel_studio.client() as client:
        for invalid in ({"header_index": -1}, {"header_index": True}, {"selection": "A1:B2"}):
            assert (await client.post(path, json={**body, **invalid})).status_code == 422
        result = (await client.post(path, json=body)).raise_for_status().json()
        assert result["selection"] == "D2:E5" and result["header_row"] == 4
        assert excel_port.calls == [("selection", BOOK, 3)]
        event, stream = await run_plan(
            excel_studio,
            await session(client, excel_studio),
            selected=BOOK,
            header_id=result["id"],
            column_scope=["E"],
        )
        summary = json.loads(event["content"])
        assert summary["selection"] == "D2:E5" and summary["addresses"] == ["E"]
        assert PRIVATE_LABEL not in stream and str(PRIVATE_VALUE) not in stream
        assert excel_port.calls[1:] == [("headers", BOOK, SHEET)]


async def test_excel_rest_requires_authentication_and_only_inspects_metadata(
    excel_studio: Studio, excel_port: ExcelPort
) -> None:
    async with excel_studio.client(login=False) as client:
        assert (await client.get(f"{API}/books")).status_code == 401
        assert (await client.get(f"{API}/results/unknown")).status_code == 401
        assert (await client.post(f"{API}/auto-apply", json={})).status_code == 401
        response = await client.get(f"{API}/undo", params={"book_id": BOOK})
        assert response.status_code == 401
        response = await client.post(f"{API}/undo", json={"book_id": BOOK, "undo_id": "unknown"})
        assert response.status_code == 401
        denied = await client.post(f"{excel_base(excel_studio)}/api/sessions")
        assert (denied.status_code, excel_port.calls) == (401, [])
    async with excel_studio.client() as client:
        books = await client.get(f"{API}/books")
        assert books.json() == [
            {"id": BOOK, "name": "Selected"},
            {"id": OTHER, "name": "Other"},
        ]
        sheets = await client.post(f"{API}/inspect", json={"book_id": BOOK})
        assert sheets.status_code == 200, sheets.text
        assert sheets.json()["rows"] == [[SHEET]]
        columns = await client.post(
            f"{API}/inspect", json={"book_id": OTHER, "sheet": SHEET, "header_row": 4}
        )
        assert columns.status_code == 200, columns.text
        assert columns.json()["rows"] == [["Category", "D"], ["Value", "E"]]
        assert columns.json()["header_row"] == 4
        assert excel_port.header_requests == [4]
        invalid = await client.post(f"{API}/inspect", json={"book_id": OTHER, "header_row": 4})
        assert invalid.status_code == 422
        assert excel_port.calls == [("books",), ("sheets", BOOK), ("headers", OTHER, SHEET)]


async def test_excel_agent_chart_keeps_cell_data_out_of_model_and_stream(
    excel_studio: Studio, excel_port: ExcelPort, builds: FakeBuilds
) -> None:
    builds.script = lambda: [
        tool_call_response(
            "excel_plan",
            {"action": "chart", "sheet": SHEET, "chart": "bar", "columns": ["Category", "Value"]},
            "chart-call",
        ),
        text_response("Preview ready."),
    ]
    async with excel_studio.client() as client:
        session_id = await session(client, excel_studio)
        completed, stream = await run_plan(
            excel_studio, session_id, selected=BOOK, scope_id=await applied_scope(client)
        )
        assert completed["is_error"] is False
        summary = json.loads(completed["content"])
        result_id = summary["result_id"]
        assert summary == {
            "result_id": result_id,
            "preview": "chart",
            "total": 1,
            "column_count": 2,
            "columns": ["Category", "Value"],
            "addresses": ["D", "E"],
            "values_shared": False,
            "document": False,
        }
        assert PRIVATE_LABEL not in stream
        assert str(PRIVATE_VALUE) not in stream
        assert excel_port.calls == [
            ("sheets", BOOK),
            ("headers", BOOK, SHEET),
            ("read", BOOK, SHEET),
        ]

        response = await client.get(f"{API}/results/{result_id}")
        assert response.status_code == 200, response.text
        result = response.json()
        assert result["rows"] == [[PRIVATE_LABEL, PRIVATE_VALUE]]
        assert result["book_id"] == BOOK
        assert result["chart"] == "bar"
        before = await client.get(f"{API}/undo", params={"book_id": BOOK})
        assert before.json() == {"undo": None}

        stale = await client.post(f"{API}/insert", json={"book_id": OTHER, "result_id": result_id})
        assert stale.status_code == 409, stale.text
        assert excel_port.calls == [
            ("sheets", BOOK),
            ("headers", BOOK, SHEET),
            ("read", BOOK, SHEET),
        ]
        body = {"book_id": BOOK, "result_id": result_id}
        inserted = await client.post(f"{API}/insert", json=body)
        assert inserted.status_code == 200, inserted.text
        undo = inserted.json()["undo"]
        undo_id = undo["undo_id"]
        assert inserted.json() == {
            "inserted": True,
            "undo": {
                "book_id": BOOK,
                "sheet": SHEET,
                "action": "chart",
                "result_id": result_id,
                "undo_id": undo_id,
            },
        }
        assert excel_port.calls[-1] == (
            "insert",
            BOOK,
            SHEET,
            "bar",
            [PRIVATE_LABEL],
            [PRIVATE_VALUE],
        )
        assert (await client.post(f"{API}/insert", json=body)).status_code == 409
        latest = await client.get(f"{API}/undo", params={"book_id": BOOK})
        assert latest.json() == {"undo": undo}
        wrong_book = await client.post(f"{API}/undo", json={"book_id": OTHER, "undo_id": undo_id})
        assert wrong_book.status_code == 409
        assert all(call[0] != "undo" for call in excel_port.calls)
        undo_body = {"book_id": BOOK, "undo_id": undo_id}
        restored = await client.post(f"{API}/undo", json=undo_body)
        assert restored.json() == {"undo": None}
        assert excel_port.calls[-1] == ("undo", BOOK, SHEET, excel_port.changes[0])
        assert (await client.post(f"{API}/undo", json=undo_body)).status_code == 409
        assert (await client.post(f"{API}/insert", json=body)).status_code == 409

        stored = await client.get(f"{excel_base(excel_studio)}/api/sessions/{session_id}")
        assert PRIVATE_LABEL not in stored.text
        assert str(PRIVATE_VALUE) not in stored.text

    (llm,) = builds.llms
    first, second = llm.requests
    assert {tool.name for tool in first.tools} == {"excel_plan"}
    assert {tool.name for tool in second.tools} == {"excel_plan"}
    messages = repr(second.messages)
    assert result_id in messages
    assert PRIVATE_LABEL not in messages
    assert str(PRIVATE_VALUE) not in messages


async def test_excel_followup_has_only_the_selected_projection(
    excel_studio: Studio, excel_port: ExcelPort, builds: FakeBuilds
) -> None:
    builds.script = lambda: [
        tool_call_response(
            "excel_plan", {"action": "query", "sheet": SHEET, "range": "E"}, "project"
        ),
        text_response("Preview ready."),
        tool_call_response("excel_plan", {"action": "columns", "sheet": SHEET}, "list"),
        text_response("Columns ready."),
        tool_call_response(
            "excel_plan",
            {"action": "query", "sheet": SHEET, "aggregate": "sum", "measure": {"address": "e"}},
            "sum",
        ),
        text_response("Total ready."),
    ]
    async with excel_studio.client() as client:
        sid = await session(client, excel_studio)
        scope_id = await applied_scope(client)
        first, _ = await run_plan(excel_studio, sid, selected=BOOK, scope_id=scope_id)
        source_id = json.loads(first["content"])["result_id"]
        columns, metadata_stream = await run_plan(
            excel_studio, sid, selected=BOOK, scope_id=scope_id, source_id=source_id
        )
        metadata = json.loads(columns["content"])
        assert metadata["names"] == ["Value"]
        assert metadata["addresses"] == ["E"]
        assert metadata["header_row"] == 4
        assert str(PRIVATE_VALUE) not in metadata_stream
        assert PRIVATE_LABEL not in metadata_stream
        total, stream = await run_plan(
            excel_studio, sid, selected=BOOK, scope_id=scope_id, source_id=source_id
        )
        result_id = json.loads(total["content"])["result_id"]
        result = (await client.get(f"{API}/results/{result_id}")).json()
        assert result["rows"] == [[PRIVATE_VALUE]]
        assert result["column_addresses"] == [None]
        assert result["header_row"] == 4
        assert result["can_reference"]
        assert str(PRIVATE_VALUE) not in stream
        assert excel_port.calls == [
            ("sheets", BOOK),
            ("headers", BOOK, SHEET),
            ("read", BOOK, SHEET),
        ]


async def test_excel_filter_uses_workbook_from_current_run(
    excel_studio: Studio, excel_port: ExcelPort, builds: FakeBuilds
) -> None:
    tool = tool_call_response(
        "excel_plan",
        {
            "action": "filter",
            "sheet": SHEET,
            "conditions": [{"column": "Value", "op": "gt", "value": 0}],
        },
        "filter-call",
    )
    builds.script = lambda: [
        tool,
        text_response("First."),
        tool,
        text_response("Second."),
        tool,
        text_response("Third."),
    ]
    async with excel_studio.client() as client:
        session_id = await session(client, excel_studio)
        first, _ = await run_plan(
            excel_studio, session_id, selected=BOOK, scope_id=await applied_scope(client)
        )
        second, _ = await run_plan(
            excel_studio, session_id, selected=OTHER, scope_id=await applied_scope(client, OTHER)
        )
        without_book, _ = await run_plan(excel_studio, session_id, selected=None)
        assert not first["is_error"] and not second["is_error"]
        assert without_book["is_error"]
        assert excel_port.calls == [
            ("sheets", BOOK),
            ("headers", BOOK, SHEET),
            ("read", BOOK, SHEET),
            ("sheets", OTHER),
            ("headers", OTHER, SHEET),
            ("read", OTHER, SHEET),
        ]

        preview_id = json.loads(second["content"])["result_id"]
        preview = (await client.get(f"{API}/results/{preview_id}")).json()
        assert preview["filter_action"] == "filter"
        assert preview["book_id"] == OTHER
        # This fixture uses the OpenAI-compatible provider. A valid manual
        # preview must not be usable for the automatic approval route.
        response = await client.post(
            f"{API}/auto-apply",
            json={
                "book_id": OTHER,
                "result_id": preview_id,
                "session_id": session_id,
                "run_id": second["run_id"],
            },
        )
        assert response.status_code == 409, response.text
        response = await client.post(
            f"{API}/filter", json={"book_id": OTHER, "result_id": preview_id}
        )
        assert response.status_code == 200, response.text
        assert response.json()["applied"] is True
        other_change = response.json()["undo"]
        assert other_change["action"] == "filter"
        assert other_change["book_id"] == OTHER
        assert excel_port.calls[-1] == ("filter", OTHER, SHEET, {2: ">0"})
        first_preview = json.loads(first["content"])["result_id"]
        response = await client.post(
            f"{API}/filter", json={"book_id": BOOK, "result_id": first_preview}
        )
        assert response.status_code == 200, response.text
        first_change = response.json()["undo"]
        assert first_change["book_id"] == BOOK
        latest = await client.get(f"{API}/undo", params={"book_id": OTHER})
        assert latest.json() == {"undo": other_change}
        restored = await client.post(
            f"{API}/undo", json={"book_id": OTHER, "undo_id": other_change["undo_id"]}
        )
        assert restored.json() == {"undo": None}
        latest = await client.get(f"{API}/undo", params={"book_id": BOOK})
        assert latest.json() == {"undo": first_change}


async def test_excel_policy_denies_authenticated_requests_before_build_or_port_use(
    world: World, excel_port: ExcelPort, builds: FakeBuilds, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SSD_STUDIO_EXCEL_EXPORT", "0")
    async with running_studio(world) as studio, studio.client() as client:
        response = await client.get(f"{API}/books")
        assert response.status_code == 503, response.text
        response = await client.get(f"{API}/undo", params={"book_id": BOOK})
        assert response.status_code == 503, response.text
        response = await client.post(f"{API}/undo", json={"book_id": BOOK, "undo_id": "blocked"})
        assert response.status_code == 503, response.text
        response = await client.post(f"{excel_base(studio)}/api/sessions")
        assert response.status_code == 503, response.text
        assert excel_port.calls == []
        assert builds.llms == []


@pytest.mark.parametrize("action", ["query", "filter", "chart", "insert_chart"])
async def test_excel_local_wire_exposes_only_preview(
    world: World, excel_port: ExcelPort, action: str
) -> None:
    from .test_delegation import PROVIDERS, _call, _completion, _model_server, _wire_tools

    def reply(model: str, messages: list[dict[str, Any]]) -> Any:
        if messages[-1]["role"] == "tool":
            return _completion(model, {"content": "Ready"})
        plan: dict[str, Any] = {"action": action, "sheet": SHEET}
        if action == "filter":
            plan["conditions"] = [{"column": "Value", "op": "gt", "value": 0}]
        if action in ("chart", "insert_chart"):
            plan.update(
                action="chart",
                chart="bar",
                columns=["Category", "Value"],
                insert_chart=action == "insert_chart",
            )
        return _call(model, "excel_plan", plan)

    async with (
        _model_server(world, reply=reply) as requests,
        running_studio(world, PROVIDERS) as studio,
        studio.client() as client,
    ):
        base = f"/excel-agent/{world.workspace_id}/local/api"
        sid = (await client.post(f"{base}/sessions")).raise_for_status().json()["id"]
        call = studio.stream(
            f"{base}/sessions/{sid}/messages",
            {
                "content": "Show data",
                "options": {"model": "selected-model"},
                "client_context": {
                    "excel_book_id": BOOK,
                    "excel_scope_id": await applied_scope(client),
                },
                "tool_approvals": True,
                "user_input": True,
            },
        )
        await asyncio.wait_for(call.start(), 10)
        assert call.events[-1]["type"] == "run_completed", call.text
        assert excel_port.calls == [
            ("sheets", BOOK),
            ("headers", BOOK, SHEET),
            ("read", BOOK, SHEET),
        ]
        assert len(requests) == 2
        for request in requests:
            assert set(_wire_tools(request)) == {"excel_plan"}
            system_messages = [
                message["content"] for message in request["messages"] if message["role"] == "system"
            ]
            assert any(agent_excel.PROMPT.strip() in content for content in system_messages)
            assert all(
                load_prompt("domain").strip()[:200] not in content for content in system_messages
            )
            assert PRIVATE_LABEL not in repr(request)
            assert str(PRIVATE_VALUE) not in repr(request)

        tool = next(event for event in call.events if event["type"] == "tool_call_completed")
        summary = json.loads(tool["content"])
        change = action in ("filter", "insert_chart")
        assert summary.get("change", False) is change
        body = {
            "session_id": sid,
            "run_id": tool["run_id"],
            "book_id": BOOK,
            "result_id": summary["result_id"],
        }
        for field in ("book_id", "session_id", "run_id"):
            wrong = await client.post(f"{API}/auto-apply", json={**body, field: "other"})
            assert wrong.status_code == 409, wrong.text
        assert not excel_port.changes
        applied = await client.post(f"{API}/auto-apply", json=body)
        if change:
            assert applied.status_code == 200, applied.text
            info = applied.json()["undo"]
            assert info["action"] == ("chart" if action == "insert_chart" else "filter")
            assert (await client.post(f"{API}/auto-apply", json=body)).status_code == 409
            assert len(excel_port.changes) == 1
            restored = await client.post(
                f"{API}/undo", json={"book_id": BOOK, "undo_id": info["undo_id"]}
            )
            assert restored.json() == {"undo": None}
        else:
            assert applied.status_code == 409
            assert not excel_port.changes


async def test_excel_codex_requires_isolation_and_explicit_model(
    world: World, excel_port: ExcelPort, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Construct the runtime but never connect to a CLI, even on an unexpected model.
    from unittest.mock import AsyncMock

    monkeypatch.setattr("agent_codex.find_system_cli", lambda: world.data_dir)
    monkeypatch.setattr(planner, "find_isolated_system_cli", lambda: None)
    connect = AsyncMock(side_effect=AssertionError("No real CLI"))
    monkeypatch.setattr(CodexRuntime, "catalog", AsyncMock(return_value=None))
    monkeypatch.setattr(CodexRuntime, "run", connect)
    providers = "providers:\n  - {id: codex, kind: codex}\n"
    async with running_studio(world, providers) as studio, studio.client() as client:
        base = f"/excel-agent/{world.workspace_id}/codex/api/sessions"
        assert (await client.post(base)).status_code == 503
        monkeypatch.setattr(planner, "find_isolated_system_cli", lambda: world.data_dir)
        sid = (await client.post(base)).raise_for_status().json()["id"]
        for options in ({}, {"model": "other"}):
            response = await client.post(
                f"{base}/{sid}/messages",
                json={
                    "content": "data",
                    "options": options,
                    "client_context": {"excel_book_id": BOOK},
                },
            )
            assert response.status_code in (400, 422), response.text
        connect.assert_not_called()
        assert not excel_port.calls


async def test_scoped_combination_is_server_only_and_fails_closed(
    excel_studio: Studio, excel_port: ExcelPort, builds: FakeBuilds
) -> None:
    names = [SHEET, "Archive"]
    plans = [
        {"action": "sheets"},
        {"action": "sheets"},
        {"action": "sheets"},
        {"action": "columns", "sheet": "Private"},
        {"action": "query", "sheets": names, "columns": ["Category"]},
        {"action": "query", "sheets": names, "aggregate": "sum", "measure": "Value"},
        {
            "action": "chart",
            "sheets": names,
            "aggregate": "sum",
            "measure": "Value",
            "chart": "bar",
        },
    ]
    builds.script = lambda: [
        response
        for i, plan in enumerate(plans)
        for response in (tool_call_response("excel_plan", plan, f"p{i}"), text_response("Done."))
    ]
    async with excel_studio.client() as client:
        sid = await session(client, excel_studio)
        path = f"{API}/scopes"
        for picks in [
            [],
            [{"sheet": SHEET, "header_id": None, "columns": []}],
            [{"sheet": SHEET, "header_id": None}],
        ]:
            assert (
                await client.post(path, json={"book_id": BOOK, "sheets": picks})
            ).status_code == 422
        picks = []
        for name in names:
            header = await client.post(f"{API}/inspect", json={"book_id": BOOK, "sheet": name})
            picks.append({"sheet": name, "header_id": header.json()["id"], "columns": ["E"]})
        response = await client.post(path, json={"book_id": BOOK, "sheets": picks})
        scope = response.raise_for_status().json()["scope_id"]
        for i, token in enumerate([None, "expired", scope, scope, scope, scope, scope]):
            event, stream = await run_plan(excel_studio, sid, selected=BOOK, scope_id=token)
            assert PRIVATE_LABEL not in stream and str(PRIVATE_VALUE) not in stream
            if i in {0, 1, 3, 4}:
                assert event["is_error"]
                continue
            assert not event["is_error"], event
            summary = json.loads(event["content"])
            if i == 2:
                assert summary["names"] == names
            else:
                assert summary["total"] == 2 and "rows" not in summary
                result = await client.get(f"{API}/results/{summary['result_id']}")
                assert result.json()["rows"] == [[name, PRIVATE_VALUE] for name in names]
        assert all("Private" not in call for call in excel_port.calls)
