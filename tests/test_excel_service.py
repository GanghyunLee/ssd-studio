from __future__ import annotations

import asyncio
import threading
import zlib
from collections.abc import AsyncIterator

import pytest
from pydantic import ValidationError

from ssd_studio.errors import (
    ConflictError,
    InvalidRequestError,
    NotFoundError,
    UnavailableError,
)
from ssd_studio.services.data_plan import ColumnError
from ssd_studio.services.excel import (
    MAX_POINTS,
    MAX_RESULTS,
    MAX_ROWS,
    Condition,
    ExcelPlan,
    ExcelRun,
    ExcelService,
)
from ssd_studio.services.excel_com import ExcelGrid, ExcelLayout
from ssd_studio.services.excel_scope import SheetPick

BOOK = "book-1"
OTHER_BOOK = "book-2"
SHEET = "Sales"


class FakeExcel:
    def __init__(self) -> None:
        self.data: list[list[object]] = [
            ["Region", "Value", "Label"],
            ["East", 4, "Alpha"],
            ["West", -2, "alphabet"],
            ["East", 10, "Beta"],
            ["West", None, "Alpha"],
            [None, None, None],
        ]
        self.calls: list[tuple[object, ...]] = []
        self.thread_ids: set[int] = set()
        self.fail_insert = False
        self.undo_error: Exception | None = None
        self.identity = object()
        self.changes: list[object] = []
        self.top = 1
        self.left = 1
        self.header_row = 1

    def record(self, *call: object) -> None:
        self.thread_ids.add(threading.get_ident())
        self.calls.append(call)

    def books(self) -> list[dict[str, str]]:
        self.record("books")
        return [{"id": BOOK, "name": "Workbook"}]

    def sheets(self, book_id: str) -> list[str]:
        self.record("sheets", book_id)
        return [SHEET]

    def layout(self, header_row: int | None) -> ExcelLayout:
        row = self.header_row if header_row is None else header_row
        index = row - self.top if row else 0
        headers = tuple(
            str(value).strip() if row and value is not None else "" for value in self.data[index]
        )
        return ExcelLayout(self.top, self.left, self.top + len(self.data) - 1, row, headers)

    def selection(self, book_id: str, header_index: int) -> tuple[str, object, ExcelLayout]:
        raise AssertionError("Sheet queries must not inspect the current selection")

    def headers(
        self,
        book_id: str,
        sheet: str,
        *,
        header_row: int | None = None,
        selection: str | None = None,
        header_index: int | None = None,
    ) -> ExcelLayout:
        assert selection is None
        self.record("headers", book_id, sheet)
        return self.layout(header_row)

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
        assert selection is None
        self.record("read", book_id, sheet)
        layout = self.layout(header_row)
        start = layout.header_row - layout.top + 1 if layout.header_row else 0
        return ExcelGrid(layout, [row[:] for row in self.data[start:]])

    def sheet_identities(
        self, book_id: str, names: list[str], cancelled: threading.Event
    ) -> list[object]:
        return [self.sheet_identity(book_id, name) for name in names]

    def sheet_identity(self, book_id: str, sheet: str) -> object:
        return self.identity

    def filter(
        self,
        book_id: str,
        sheet: str,
        criteria: dict[int, str],
        *,
        expected_sheet: object,
        expected_layout: ExcelLayout,
    ) -> object:
        assert expected_sheet is self.identity
        assert expected_layout == self.layout(expected_layout.header_row)
        self.record("filter", book_id, sheet, criteria)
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
        assert expected_sheet is self.identity
        assert expected_layout == self.layout(expected_layout.header_row)
        self.record("insert", book_id, sheet, kind, labels, values)
        if self.fail_insert:
            raise RuntimeError("fake Excel failure")
        return self.change()

    def change(self) -> object:
        token = object()
        self.changes.append(token)
        return token

    def undo(self, book_id: str, sheet: str, change: object, *, expected_sheet: object) -> None:
        self.record("undo", book_id, sheet, change, expected_sheet)
        if expected_sheet is not self.identity:
            raise ConflictError("fake worksheet identity changed")
        if self.undo_error is not None:
            raise self.undo_error

    def close(self) -> None:
        self.record("close")


@pytest.fixture
async def excel(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[tuple[ExcelService, FakeExcel]]:
    monkeypatch.delenv("SSD_STUDIO_EXCEL_AUTOMATION", raising=False)
    monkeypatch.delenv("SSD_STUDIO_EXCEL_EXPORT", raising=False)
    fake = FakeExcel()
    service = ExcelService(lambda: fake)
    try:
        yield service, fake
    finally:
        await service.aclose()
        if fake.calls:
            assert fake.calls[-1] == ("close",)
            assert len(fake.thread_ids) == 1
            assert threading.get_ident() not in fake.thread_ids


@pytest.mark.parametrize(("automation", "export"), [("0", "1"), ("1", "0"), ("0", "0")])
async def test_policy_prevents_opening_port(
    monkeypatch: pytest.MonkeyPatch, automation: str, export: str
) -> None:
    monkeypatch.setenv("SSD_STUDIO_EXCEL_AUTOMATION", automation)
    monkeypatch.setenv("SSD_STUDIO_EXCEL_EXPORT", export)

    def forbidden() -> FakeExcel:
        pytest.fail("The port factory must not run while policy is disabled")

    service = ExcelService(forbidden)
    try:
        with pytest.raises(UnavailableError):
            await service.books()
        with pytest.raises(UnavailableError):
            await service.plan(BOOK, ExcelPlan(action="sheets"))
        with pytest.raises(UnavailableError):
            await service.latest_undo(BOOK)
        with pytest.raises(UnavailableError):
            await service.undo(BOOK, "blocked")
    finally:
        await service.aclose()


@pytest.mark.parametrize("previous", [True, False])
async def test_cancel_stops_decoding_after_current_block(
    excel: tuple[ExcelService, FakeExcel], monkeypatch: pytest.MonkeyPatch, previous: bool
) -> None:
    service, fake = excel
    fake.data = [["Value", "Name" if previous else ""], *[[i, None] for i in range(1500)]]
    plan = ExcelPlan(action="query", sheet=SHEET)
    source_id = (await service.plan(BOOK, plan)).id if previous else None
    started, resume = threading.Event(), threading.Event()
    decompress = zlib.decompress
    calls = 0

    def pause(data: bytes) -> bytes:
        nonlocal calls
        calls += 1
        started.set()
        resume.wait(5)
        return decompress(data)

    monkeypatch.setattr(zlib, "decompress", pause)
    task = asyncio.create_task(service.plan(BOOK, plan, source_id=source_id))
    try:
        assert await asyncio.to_thread(started.wait, 5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    finally:
        resume.set()
    await service.books()  # Runs behind the cancelled operation on the same worker.
    assert calls == 1


async def test_book_and_column_metadata_do_not_read_rows(
    excel: tuple[ExcelService, FakeExcel],
) -> None:
    service, fake = excel

    assert await service.books() == [{"id": BOOK, "name": "Workbook"}]
    sheets = await service.plan(BOOK, ExcelPlan(action="sheets"))
    columns = await service.plan(BOOK, ExcelPlan(action="columns", sheet=SHEET))
    assert sheets.rows == [[SHEET]]
    assert sheets.sheet is None
    assert columns.rows == [["Region", "A"], ["Value", "B"], ["Label", "C"]]
    assert columns.header_row == 1
    assert columns.book_id == BOOK
    assert fake.calls == [("books",), ("sheets", BOOK), ("headers", BOOK, SHEET)]


async def test_column_limit_and_wide_result_cell_cap(excel: tuple[ExcelService, FakeExcel]) -> None:
    service, fake = excel
    fake.data = [[f"Field {i}" for i in range(1000)], *[list(range(1000)) for _ in range(20)]]
    inspect = ExcelPlan(action="columns", sheet=SHEET)
    columns = await service.plan(BOOK, inspect)
    assert len(columns.rows) == 1000
    assert columns.rows[-1] == ["Field 999", "ALL"]
    result = await service.plan(BOOK, ExcelPlan(action="query", sheet=SHEET, range="A:ALL"))
    assert result.total == 20
    assert len(result.rows) == 10
    assert result.rows[-1] == list(range(1000))

    fake.data[0].append("extra")
    for row in fake.data[1:]:
        row.append(42)
    assert (await service.plan(BOOK, inspect)).rows[-1] == ["extra", "ALM"]
    subset = await service.plan(BOOK, ExcelPlan(action="columns", sheet=SHEET, range="ALM"))
    assert subset.rows == [["extra", "ALM"]]
    selected = await service.plan(BOOK, ExcelPlan(action="query", sheet=SHEET, range="ALM,A"))
    assert selected.rows == [[42, 0]] * 20
    with pytest.raises(InvalidRequestError, match="결과 표는 최대 1000열"):
        await service.plan(BOOK, ExcelPlan(action="query", sheet=SHEET))
    with pytest.raises(InvalidRequestError, match="필터 변경"):
        await service.plan(BOOK, ExcelPlan(action="clear_filter", sheet=SHEET))


async def test_and_with_or_groups_and_document(excel: tuple[ExcelService, FakeExcel]) -> None:
    service, _ = excel
    east = Condition(address="A", op="eq", value="East")
    high = Condition(address="B", op="gt", value=5)
    alpha = Condition(address="C", op="contains", value="Alpha")
    plan = ExcelPlan(
        action="query",
        sheet=SHEET,
        range="B",
        document_title="Report",
        conditions=[Condition(address="B", op="gte", value=0)],
        any_of=[[east, high], [alpha]],
    )
    result = await service.plan(BOOK, plan)
    assert result.rows == [[4], [10]]
    assert result.document_title == "Report"
    assert "또는" in result.query_description and "그리고" in result.query_description
    for groups in ([[]], [[east] * 12, [alpha]]):
        with pytest.raises(ValidationError):
            ExcelPlan(action="query", sheet=SHEET, any_of=groups)
    with pytest.raises(ValidationError):
        ExcelPlan(action="filter", sheet=SHEET, conditions=[high], any_of=[[east]])


async def test_query_combines_conditions_and_preserves_projection_order(
    excel: tuple[ExcelService, FakeExcel],
) -> None:
    service, _ = excel
    query = ExcelPlan(
        action="query",
        sheet=SHEET,
        columns=["Value", "Region"],
        conditions=[
            Condition(column="Label", op="contains", value="ALPHA"),
            Condition(column="Value", op="gte", value=-2),
        ],
    )
    result = await service.plan(BOOK, query)
    assert result.columns == ["Value", "Region"]
    assert result.rows == [[4, "East"], [-2, "West"]]
    assert result.total == 2


async def test_result_cap_preserves_total_and_cache_returns_defensive_copies(
    excel: tuple[ExcelService, FakeExcel],
) -> None:
    service, fake = excel
    fake.data = [["Value"], *[[index] for index in range(MAX_ROWS + 1)]]
    result = await service.plan(BOOK, ExcelPlan(action="query", sheet=SHEET))

    assert result.total == MAX_ROWS + 1
    assert len(result.rows) == MAX_ROWS
    result.rows[0][0] = "changed"
    cached = await service.result(result.id)
    assert cached.rows[0] == [0]
    cached.rows.clear()
    assert len((await service.result(result.id)).rows) == MAX_ROWS
    last = await service.result(result.id, offset=MAX_ROWS, limit=1)
    last.rows[0][0] = "changed"
    last.columns.clear()
    last.column_addresses.clear()
    again = await service.result(result.id, offset=MAX_ROWS, limit=1)
    assert again.rows == [[MAX_ROWS]]
    assert again.columns == ["Value"]
    assert again.column_addresses == ["A"]


async def test_oldest_result_is_evicted(excel: tuple[ExcelService, FakeExcel]) -> None:
    service, _ = excel
    plan = ExcelPlan(action="sheets")
    first = await service.plan(BOOK, plan)
    for _ in range(MAX_RESULTS - 1):
        await service.plan(BOOK, plan)
    latest = await service.plan(BOOK, plan)

    with pytest.raises(NotFoundError):
        await service.result(first.id)
    assert (await service.result(latest.id)).id == latest.id


@pytest.mark.parametrize(
    ("aggregate", "expected"),
    [("count", [2, 2]), ("sum", [14, -2]), ("avg", [7, -2]), ("min", [4, -2]), ("max", [10, -2])],
)
async def test_aggregates_group_and_skip_empty_measures(
    excel: tuple[ExcelService, FakeExcel], aggregate: str, expected: list[int]
) -> None:
    service, _ = excel
    plan = ExcelPlan.model_validate(
        {
            "action": "query",
            "sheet": SHEET,
            "group_by": "Region",
            "aggregate": aggregate,
            "measure": None if aggregate == "count" else "Value",
        }
    )
    result = await service.plan(BOOK, plan)
    assert result.rows == [["East", expected[0]], ["West", expected[1]]]


async def test_duplicate_and_empty_headers_require_address_selection(
    excel: tuple[ExcelService, FakeExcel],
) -> None:
    service, fake = excel
    with pytest.raises(InvalidRequestError):
        await service.plan(BOOK, ExcelPlan(action="query", sheet=SHEET, columns=["Unknown"]))

    fake.data[0] = ["Duplicate", "", " Duplicate "]
    metadata = await service.plan(BOOK, ExcelPlan(action="columns", sheet=SHEET))
    assert metadata.rows == [["Duplicate", "A"], ["", "B"], ["Duplicate", "C"]]
    with pytest.raises(InvalidRequestError):
        await service.plan(BOOK, ExcelPlan(action="query", sheet=SHEET, columns=["Duplicate"]))
    query = ExcelPlan.model_validate(
        {
            "action": "query",
            "sheet": SHEET,
            "columns": [{"address": "B"}, {"address": "C"}],
        }
    )
    result = await service.plan(BOOK, query)
    assert result.column_addresses == ["B", "C"]
    assert result.rows[0] == [4, "Alpha"]


@pytest.mark.parametrize(
    "overrides",
    [
        {"conditions": [{"column": "Label", "op": "gt", "value": "text"}]},
        {"conditions": [{"column": "Label", "op": "contains", "value": ""}]},
        {"conditions": [{"column": "Value", "op": "eq", "value": True}]},
        {"conditions": [{"column": "Value", "op": "eq", "value": float("inf")}]},
        {"columns": ["Value", "Value"]},
        {"chart": "bar"},
        {"measure": "Value"},
        {"workbook": "another-book"},
        {"book_id": "another-book"},
        {"action": "save"},
        {"action": "undo"},
        {"action": "insert"},
        {"insert_chart": True},
        {"action": "chart", "chart": "bar", "columns": ["Region", "Value"], "insert_chart": "true"},
        {"action": "clear_filter", "auto_apply": True},
        {
            "action": "filter",
            "approved": True,
            "conditions": [{"column": "Value", "op": "gt", "value": 10}],
        },
    ],
)
def test_malformed_plans_are_rejected(overrides: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        ExcelPlan.model_validate({"action": "query", "sheet": SHEET, **overrides})


@pytest.mark.parametrize("invalid_row", [["", 4], [None, 4], ["Region", "4"], ["Region", True]])
async def test_chart_rejects_invalid_categories_and_values(
    excel: tuple[ExcelService, FakeExcel], invalid_row: list[object]
) -> None:
    service, fake = excel
    fake.data = [["Region", "Value"], invalid_row]
    plan = ExcelPlan(action="chart", chart="bar", sheet=SHEET, columns=["Region", "Value"])
    with pytest.raises(InvalidRequestError):
        await service.plan(BOOK, plan)
    assert not any(call[0] == "insert" for call in fake.calls)


@pytest.mark.parametrize("size", [0, MAX_POINTS + 1])
async def test_chart_rejects_empty_or_oversized_data(
    excel: tuple[ExcelService, FakeExcel], size: int
) -> None:
    service, fake = excel
    fake.data = [["Region", "Value"], *[[f"Region {i}", i] for i in range(size)]]
    plan = ExcelPlan(action="chart", chart="line", sheet=SHEET, columns=["Region", "Value"])
    with pytest.raises(InvalidRequestError):
        await service.plan(BOOK, plan)


async def test_insert_checks_target_and_headers_then_prevents_replay(
    excel: tuple[ExcelService, FakeExcel],
) -> None:
    service, fake = excel
    plan = ExcelPlan(
        action="chart",
        chart="line",
        sheet=SHEET,
        group_by="Region",
        aggregate="sum",
        measure="Value",
    )
    result = await service.plan(BOOK, plan)
    assert result.rows == [["East", 14], ["West", -2]]
    with pytest.raises(ConflictError):
        await service.apply("wrong-book", result.id, insert=True)
    with pytest.raises(InvalidRequestError):
        await service.apply(BOOK, result.id, insert=False)
    fake.data[0][0] = "Moved"
    with pytest.raises(ConflictError):
        await service.apply(BOOK, result.id, insert=True)
    assert not any(call[0] == "insert" for call in fake.calls)

    fake.data[0][0] = "Region"
    await service.apply(BOOK, result.id, insert=True)
    assert fake.calls[-1] == ("insert", BOOK, SHEET, "line", ["East", "West"], [14.0, -2.0])
    with pytest.raises(ConflictError):
        await service.apply(BOOK, result.id, insert=True)
    assert (await service.result(result.id)).rows == result.rows


async def test_failed_insert_cannot_be_replayed(excel: tuple[ExcelService, FakeExcel]) -> None:
    service, fake = excel
    plan = ExcelPlan(action="chart", chart="bar", sheet=SHEET, group_by="Region", aggregate="count")
    result = await service.plan(BOOK, plan)
    fake.fail_insert = True
    with pytest.raises(UnavailableError, match="fake Excel failure"):
        await service.apply(BOOK, result.id, insert=True)
    assert await service.latest_undo(BOOK) is None
    with pytest.raises(ConflictError):
        await service.apply(BOOK, result.id, insert=True)
    assert sum(call[0] == "insert" for call in fake.calls) == 1


async def test_filter_previews_are_read_only_until_apply(
    excel: tuple[ExcelService, FakeExcel],
) -> None:
    service, fake = excel
    condition = Condition(column="Label", op="contains", value="~*?")
    preview = await service.plan(
        BOOK, ExcelPlan(action="filter", sheet=SHEET, conditions=[condition])
    )
    assert preview.filter_action == "filter"
    assert not any(call[0] == "filter" for call in fake.calls)

    await service.apply(BOOK, preview.id, insert=False)
    assert fake.calls[-1] == ("filter", BOOK, SHEET, {3: "=*~~~*~?*"})
    with pytest.raises(ConflictError):
        await service.apply(BOOK, preview.id, insert=False)
    assert (await service.result(preview.id)).rows == preview.rows

    clear = await service.plan(BOOK, ExcelPlan(action="clear_filter", sheet=SHEET))
    assert clear.filter_action == "clear_filter"
    await service.apply(BOOK, clear.id, insert=False)
    assert fake.calls[-1] == ("filter", BOOK, SHEET, {})


async def test_followup_uses_all_pages_but_only_projected_columns(
    excel: tuple[ExcelService, FakeExcel],
) -> None:
    service, fake = excel
    fake.data = [
        ["Category", "Value", "Omitted"],
        *[[f"item {index}", index, "hidden"] for index in range(MAX_ROWS + 1)],
    ]
    source = await service.plan(
        BOOK, ExcelPlan(action="query", sheet=SHEET, columns=["Category", "Value"])
    )
    assert source.can_reference
    assert source.total == MAX_ROWS + 1
    assert len(source.rows) == MAX_ROWS
    calls_before_followup = fake.calls[:]
    fake.data = [["Other"], ["changed after preview"]]

    last = await service.result(source.id, offset=MAX_ROWS)
    assert last.offset == MAX_ROWS and last.rows == [[f"item {MAX_ROWS}", MAX_ROWS]]
    aggregate = await service.plan(
        BOOK, ExcelPlan(action="query", sheet=SHEET, aggregate="count"), source_id=source.id
    )
    assert aggregate.rows == [[MAX_ROWS + 1]]
    metadata = await service.plan(
        BOOK, ExcelPlan(action="columns", sheet=SHEET), source_id=source.id
    )
    assert metadata.rows == [["Category", "A"], ["Value", "B"]]
    assert not metadata.can_reference
    sheets = await service.plan(BOOK, ExcelPlan(action="sheets"), source_id=source.id)
    assert sheets.rows == [[SHEET]]
    assert not sheets.can_reference
    with pytest.raises(InvalidRequestError):
        await service.plan(
            BOOK, ExcelPlan(action="query", sheet=SHEET, columns=["Omitted"]), source_id=source.id
        )
    assert fake.calls == calls_before_followup


async def test_large_snapshot_pages_and_aggregations(excel: tuple[ExcelService, FakeExcel]) -> None:
    service, fake = excel
    fake.data = [["Value", "Group"], *[[i, i % 2] for i in range(100_005)]]
    source = await service.plan(BOOK, ExcelPlan(action="query", sheet=SHEET))
    assert source.total == 100_005 and source.page_size == MAX_ROWS
    fake.data.clear()
    middle = await service.result(source.id, offset=99_999, limit=3)
    assert middle.rows == [[99_999, 1], [100_000, 0], [100_001, 1]]
    assert (await service.result(source.id, offset=100_005)).rows == []
    grouped = await service.plan(
        BOOK,
        ExcelPlan(action="query", sheet=SHEET, group_by="Group", aggregate="count"),
        source_id=source.id,
    )
    assert grouped.rows == [[0, 50_003], [1, 50_002]]


async def test_long_text_reduces_page_size_without_losing_rows(
    excel: tuple[ExcelService, FakeExcel],
) -> None:
    service, fake = excel
    fake.data = [["Value"], *[["가" * 25_000] for _ in range(23)]]
    source = await service.plan(BOOK, ExcelPlan(action="query", sheet=SHEET))
    assert source.page_size == 20 and len(source.rows) == 20
    assert len((await service.result(source.id, offset=20)).rows) == 3


async def test_applied_filter_can_feed_a_chart_on_the_original_sheet(
    excel: tuple[ExcelService, FakeExcel],
) -> None:
    service, fake = excel
    source = await service.plan(
        BOOK,
        ExcelPlan(
            action="filter",
            sheet=SHEET,
            conditions=[Condition(column="Value", op="gt", value=0)],
        ),
    )
    assert source.can_reference
    await service.apply(BOOK, source.id, insert=False)
    fake.data[1:] = [["New", 125, "Different"] for _ in fake.data[1:]]
    calls_before_followup = fake.calls[:]

    chart = await service.plan(
        BOOK,
        ExcelPlan(action="chart", chart="bar", sheet=SHEET, columns=["Label", "Value"]),
        source_id=source.id,
    )
    assert chart.rows == [["Alpha", 4], ["Beta", 10]]
    assert chart.can_reference
    followup = await service.plan(
        BOOK, ExcelPlan(action="query", sheet=SHEET, columns=["Label"]), source_id=chart.id
    )
    assert followup.rows == [["Alpha"], ["Beta"]]
    assert fake.calls == calls_before_followup
    await service.apply(BOOK, chart.id, insert=True)
    assert fake.calls[-1] == ("insert", BOOK, SHEET, "bar", ["Alpha", "Beta"], [4.0, 10.0])


async def test_followup_rejects_wrong_targets_filters_and_unusable_sources(
    excel: tuple[ExcelService, FakeExcel],
) -> None:
    service, fake = excel
    query = ExcelPlan(action="query", sheet=SHEET)
    source = await service.plan(BOOK, query)
    metadata = await service.plan(BOOK, ExcelPlan(action="sheets"))
    assert not metadata.can_reference
    calls_before_followup = fake.calls[:]

    with pytest.raises(ConflictError):
        await service.plan("different-book", query, source_id=source.id)
    with pytest.raises(NotFoundError) as expired:
        await service.plan(BOOK, query, source_id="expired")
    assert expired.value.code == "expired_result"
    with pytest.raises(InvalidRequestError):
        await service.plan(BOOK, query, source_id=metadata.id)
    with pytest.raises(InvalidRequestError):
        await service.plan(BOOK, ExcelPlan(action="query", sheet="OtherSheet"), source_id=source.id)
    with pytest.raises(InvalidRequestError):
        await service.plan(BOOK, ExcelPlan(action="clear_filter", sheet=SHEET), source_id=source.id)
    with pytest.raises(InvalidRequestError):
        await service.plan(
            BOOK,
            ExcelPlan(
                action="filter",
                sheet=SHEET,
                conditions=[Condition(column="Value", op="gt", value=0)],
            ),
            source_id=source.id,
        )
    assert fake.calls == calls_before_followup

    fake.identity = object()
    with pytest.raises(ConflictError):
        await service.plan(BOOK, query, source_id=source.id)
    assert fake.calls == calls_before_followup


async def test_grouping_keeps_booleans_distinct_from_numeric_values(
    excel: tuple[ExcelService, FakeExcel],
) -> None:
    service, fake = excel
    fake.data = [["Category"], [True], [1], [1.0], [False], [0]]
    grouped = await service.plan(
        BOOK, ExcelPlan(action="query", sheet=SHEET, group_by="Category", aggregate="count")
    )
    assert grouped.rows == [[True, 1], [1, 2], [False, 1], [0, 1]]
    assert [type(row[0]) for row in grouped.rows] == [bool, int, bool, int]


async def test_undo_is_single_use_and_lifo_per_workbook(
    excel: tuple[ExcelService, FakeExcel],
) -> None:
    service, fake = excel
    filter_plan = ExcelPlan(
        action="filter",
        sheet=SHEET,
        conditions=[Condition(column="Value", op="gt", value=0)],
    )
    chart_plan = ExcelPlan(
        action="chart", chart="bar", sheet=SHEET, group_by="Region", aggregate="count"
    )
    preview = await service.plan(BOOK, filter_plan)
    other = await service.plan(OTHER_BOOK, ExcelPlan(action="clear_filter", sheet=SHEET))
    chart = await service.plan(BOOK, chart_plan)
    assert await service.latest_undo(BOOK) is None
    assert await service.latest_undo(OTHER_BOOK) is None

    first = await service.apply(BOOK, preview.id, insert=False)
    other_change = await service.apply(OTHER_BOOK, other.id, insert=False)
    latest = await service.apply(BOOK, chart.id, insert=True)
    assert (first.book_id, first.sheet, first.action, first.result_id) == (
        BOOK,
        SHEET,
        "filter",
        preview.id,
    )
    assert other_change.action == "clear_filter"
    assert latest.action == "chart"
    assert await service.latest_undo(BOOK) == latest
    assert await service.latest_undo(OTHER_BOOK) == other_change

    for book_id, undo_id in (
        (BOOK, first.undo_id),
        (BOOK, other_change.undo_id),
        (BOOK, "missing"),
    ):
        with pytest.raises(ConflictError):
            await service.undo(book_id, undo_id)
    assert all(call[0] != "undo" for call in fake.calls)

    assert await service.undo(BOOK, latest.undo_id) == first
    assert fake.calls[-1] == ("undo", BOOK, SHEET, fake.changes[2], fake.identity)
    with pytest.raises(ConflictError):
        await service.undo(BOOK, latest.undo_id)
    with pytest.raises(ConflictError):
        await service.apply(BOOK, chart.id, insert=True)
    assert (await service.result(chart.id)).rows == chart.rows

    assert await service.undo(BOOK, first.undo_id) is None
    assert fake.calls[-1] == ("undo", BOOK, SHEET, fake.changes[0], fake.identity)
    assert await service.latest_undo(OTHER_BOOK) == other_change
    assert await service.undo(OTHER_BOOK, other_change.undo_id) is None
    assert fake.calls[-1] == ("undo", OTHER_BOOK, SHEET, fake.changes[1], fake.identity)


async def test_undo_survives_result_eviction(excel: tuple[ExcelService, FakeExcel]) -> None:
    service, fake = excel
    preview = await service.plan(BOOK, ExcelPlan(action="clear_filter", sheet=SHEET))
    change = await service.apply(BOOK, preview.id, insert=False)
    for _ in range(MAX_RESULTS):
        await service.plan(BOOK, ExcelPlan(action="query", sheet=SHEET))

    with pytest.raises(NotFoundError):
        await service.result(preview.id)
    assert await service.latest_undo(BOOK) == change
    assert await service.undo(BOOK, change.undo_id) is None
    assert fake.calls[-1] == ("undo", BOOK, SHEET, fake.changes[0], fake.identity)


async def test_undo_history_keeps_only_sixteen_changes_globally(
    excel: tuple[ExcelService, FakeExcel],
) -> None:
    service, _ = excel
    plan = ExcelPlan(action="clear_filter", sheet=SHEET)
    preview = await service.plan(OTHER_BOOK, plan)
    oldest = await service.apply(OTHER_BOOK, preview.id, insert=False)
    for _ in range(16):
        preview = await service.plan(BOOK, plan)
        await service.apply(BOOK, preview.id, insert=False)

    assert await service.latest_undo(OTHER_BOOK) is None
    with pytest.raises(ConflictError):
        await service.undo(OTHER_BOOK, oldest.undo_id)
    assert await service.latest_undo(BOOK) is not None


async def test_undo_rejects_replaced_sheet_and_reports_port_errors(
    excel: tuple[ExcelService, FakeExcel],
) -> None:
    service, fake = excel
    preview = await service.plan(BOOK, ExcelPlan(action="clear_filter", sheet=SHEET))
    change = await service.apply(BOOK, preview.id, insert=False)
    pinned_sheet = fake.identity
    fake.identity = object()

    with pytest.raises(ConflictError):
        await service.undo(BOOK, change.undo_id)

    second = await service.plan(BOOK, ExcelPlan(action="clear_filter", sheet=SHEET))
    second_change = await service.apply(BOOK, second.id, insert=False)
    fake.undo_error = RuntimeError("fake Excel restore failure")
    with pytest.raises(UnavailableError, match="fake Excel restore failure"):
        await service.undo(BOOK, second_change.undo_id)
    assert fake.calls[-1] == ("undo", BOOK, SHEET, fake.changes[1], fake.identity)
    assert fake.calls[-1][-1] is not pinned_sheet


async def test_auto_apply_requires_latest_change_and_matching_run(
    excel: tuple[ExcelService, FakeExcel],
) -> None:
    service, fake = excel
    run = ExcelRun("s1", "r1")
    plan = ExcelPlan(action="clear_filter", sheet=SHEET)
    unbound = await service.plan(BOOK, plan)
    with pytest.raises(ConflictError):
        await service.auto_apply(BOOK, unbound.id, run)
    first = await service.plan(BOOK, plan, run=run)
    await service.plan(BOOK, ExcelPlan(action="columns", sheet=SHEET), run=run)
    with pytest.raises(ConflictError):
        await service.auto_apply(BOOK, first.id, run)
    second = await service.plan(BOOK, plan, run=run)
    newer = ExcelRun("s1", "r2")
    last = await service.plan(BOOK, plan, run=newer)
    other = ExcelRun("s2", "r2")
    await service.plan(BOOK, plan, run=other)
    for book_id, result_id, origin in [
        (BOOK, second.id, run),
        (OTHER_BOOK, last.id, newer),
        (BOOK, last.id, run),
        (BOOK, last.id, other),
    ]:
        with pytest.raises(ConflictError):
            await service.auto_apply(book_id, result_id, origin)
    assert not fake.changes
    info = await service.auto_apply(BOOK, last.id, newer)
    assert info.action == "clear_filter"
    assert fake.calls[-1][:4] == ("filter", BOOK, SHEET, {})
    with pytest.raises(ConflictError):
        await service.apply(BOOK, last.id, insert=False)
    await service.undo(BOOK, info.undo_id)
    with pytest.raises(ConflictError):
        await service.auto_apply(BOOK, last.id, newer)
    assert len(fake.changes) == 1


async def test_auto_apply_chart_is_explicit_and_uses_undo(
    excel: tuple[ExcelService, FakeExcel],
) -> None:
    service, fake = excel
    run = ExcelRun("s1", "r1")
    plan = ExcelPlan(action="chart", sheet=SHEET, group_by="Region", aggregate="count", chart="bar")
    chart = await service.plan(BOOK, plan, run=run)
    with pytest.raises(ConflictError):
        await service.auto_apply(BOOK, chart.id, run)
    assert not fake.changes
    request = ExcelPlan(
        action="chart", sheet=SHEET, columns=[*chart.columns], chart="line", insert_chart=True
    )
    proposed = await service.plan(BOOK, request, run=run, source_id=chart.id)
    assert not fake.changes
    info = await service.auto_apply(BOOK, proposed.id, run)
    assert fake.calls[-1][:6] == ("insert", BOOK, SHEET, "line", ["East", "West"], [2.0, 2.0])
    assert info.action == "chart"
    assert await service.latest_undo(BOOK) == info
    assert await service.undo(BOOK, info.undo_id) is None
    assert fake.calls[-1][0] == "undo"


async def test_named_model_after_a_through_z_and_name_that_looks_like_an_address(
    excel: tuple[ExcelService, FakeExcel],
) -> None:
    service, fake = excel
    fake.data = [["AA", *[f"Field {n}" for n in range(2, 27)], "Model"], list(range(1, 28))]
    plan = ExcelPlan.model_validate(
        {
            "action": "query",
            "sheet": SHEET,
            "range": "a:z",
            "columns": ["Model"],
        }
    )
    result = await service.plan(BOOK, plan)
    assert result.column_addresses == [*[chr(code) for code in range(ord("A"), ord("Z") + 1)], "AA"]
    assert result.rows == [list(range(1, 28))]
    query = ExcelPlan.model_validate(
        {
            "action": "query",
            "sheet": SHEET,
            "columns": ["AA", {"address": "aA"}],
        }
    )
    distinct = await service.plan(BOOK, query)
    assert distinct.columns == ["AA", "Model"]
    assert distinct.column_addresses == ["A", "AA"]
    assert distinct.rows == [[1, 27]]
    chart = await service.plan(
        BOOK,
        ExcelPlan.model_validate(
            {
                "action": "chart",
                "chart": "bar",
                "sheet": SHEET,
                "range": "A",
                "columns": ["Model"],
            }
        ),
    )
    assert chart.chart == "bar"
    assert chart.column_addresses == ["A", "AA"]
    assert chart.rows == [[1, 27]]


async def test_range_and_names_mix_with_offset_and_address_conditions(
    excel: tuple[ExcelService, FakeExcel],
) -> None:
    service, fake = excel
    fake.top = 5
    fake.left = 4
    fake.header_row = 6
    fake.data = [
        ["Report", None, None, None, None, None],
        ["D1", "E1", "", "G1", "H1", "Model"],
        ["d", "e", "f", "g", "h", "m"],
        ["d", "e", "skip", "g", "h", "m"],
    ]
    plan = ExcelPlan.model_validate(
        {
            "action": "query",
            "sheet": SHEET,
            "range": "B:E,H",
            "columns": ["Model", {"address": "g"}],
            "header_row": 6,
            "conditions": [{"address": "f", "op": "eq", "value": "f"}],
        }
    )
    result = await service.plan(BOOK, plan)
    assert result.header_row == 6
    assert result.column_addresses == ["D", "E", "H", "I", "G"]
    assert result.rows == [["d", "e", "h", "m", "g"]]


async def test_aggregates_and_followup_use_absolute_original_addresses(
    excel: tuple[ExcelService, FakeExcel],
) -> None:
    service, fake = excel
    fake.left = 4
    original = await service.plan(
        BOOK, ExcelPlan.model_validate({"action": "query", "sheet": SHEET, "range": "D:E"})
    )
    assert original.column_addresses == ["D", "E"]
    calls = fake.calls[:]
    fake.data[1][1] = 999
    summary = await service.plan(
        BOOK,
        ExcelPlan.model_validate(
            {
                "action": "query",
                "sheet": SHEET,
                "group_by": {"address": "d"},
                "aggregate": "sum",
                "measure": {"address": "e"},
                "conditions": [{"address": "E", "op": "gte", "value": 0}],
            }
        ),
        source_id=original.id,
    )
    assert summary.rows == [["East", 14]]
    assert summary.column_addresses == ["D", None]
    assert summary.header_row == 1
    metadata = await service.plan(
        BOOK, ExcelPlan(action="columns", sheet=SHEET), source_id=summary.id
    )
    aggregate_name = summary.columns[1]
    assert metadata.rows == [["Region", "D"], [aggregate_name, None]]
    aggregate_values = await service.plan(
        BOOK, ExcelPlan(action="query", sheet=SHEET, columns=[aggregate_name]), source_id=summary.id
    )
    assert aggregate_values.rows == [[14]]
    assert aggregate_values.column_addresses == [None]
    with pytest.raises(InvalidRequestError):
        await service.plan(
            BOOK,
            ExcelPlan.model_validate({"action": "query", "sheet": SHEET, "range": "F"}),
            source_id=original.id,
        )
    with pytest.raises(InvalidRequestError):
        await service.plan(
            BOOK,
            ExcelPlan.model_validate({"action": "query", "sheet": SHEET, "header_row": 1}),
            source_id=original.id,
        )
    assert fake.calls == calls


async def test_headerless_data_keeps_first_row_and_cannot_be_filtered(
    excel: tuple[ExcelService, FakeExcel],
) -> None:
    service, fake = excel
    fake.top = 10
    fake.left = 24
    fake.data = [[5, 7], [8, 9]]
    plan = ExcelPlan.model_validate(
        {"action": "query", "sheet": SHEET, "range": "X:Y", "header_row": 0}
    )
    result = await service.plan(BOOK, plan)
    assert result.header_row == 0
    assert result.column_addresses == ["X", "Y"]
    assert result.rows == [[5, 7], [8, 9]]
    with pytest.raises((InvalidRequestError, ValidationError)):
        await service.plan(
            BOOK,
            ExcelPlan.model_validate(
                {
                    "action": "filter",
                    "sheet": SHEET,
                    "header_row": 0,
                    "conditions": [{"address": "X", "op": "gt", "value": 0}],
                }
            ),
        )
    assert all(call[0] != "filter" for call in fake.calls)


@pytest.mark.parametrize(
    "overrides",
    [
        {"range": "XFE"},
        {"range": "D:B"},
        {"range": "B,,C"},
        {"range": "A1"},
        {"range": "Sheet1!A:B"},
        {"range": "A:A,A"},
        {"range": "A:B", "columns": ["Value"]},
        {"columns": [{"address": "A:B"}]},
        {"conditions": [{"column": "Value", "address": "B", "op": "eq", "value": 4}]},
        {"conditions": [{"op": "eq", "value": 4}]},
        {"header_row": -1},
        {"header_row": True},
        {"action": "sheets", "sheet": None, "header_row": 1},
    ],
)
async def test_invalid_addresses_ranges_and_header_rows_are_rejected(
    excel: tuple[ExcelService, FakeExcel],
    overrides: dict[str, object],
) -> None:
    service, _ = excel
    with pytest.raises((InvalidRequestError, ValidationError)):
        await service.plan(
            BOOK, ExcelPlan.model_validate({"action": "query", "sheet": SHEET, **overrides})
        )


@pytest.mark.parametrize("insert", [False, True], ids=["filter", "insert"])
@pytest.mark.parametrize("changed_field", ["left", "bottom"])
async def test_mutations_require_the_same_source_offsets(
    excel: tuple[ExcelService, FakeExcel],
    insert: bool,
    changed_field: str,
) -> None:
    service, fake = excel
    fake.top = 4
    fake.left = 4
    fake.header_row = 4
    if insert:
        plan = ExcelPlan.model_validate(
            {
                "action": "chart",
                "sheet": SHEET,
                "chart": "bar",
                "group_by": {"address": "d"},
                "aggregate": "count",
            }
        )
    else:
        plan = ExcelPlan.model_validate(
            {
                "action": "filter",
                "sheet": SHEET,
                "conditions": [{"address": "E", "op": "gt", "value": 0}],
            }
        )
    preview = await service.plan(BOOK, plan)
    if changed_field == "left":
        fake.left += 1
    else:
        fake.data.append(["East", 15, "Added"])
    with pytest.raises(ConflictError):
        await service.apply(BOOK, preview.id, insert=insert)
    assert all(call[0] not in {"filter", "insert"} for call in fake.calls)

    if changed_field == "left":
        fake.left -= 1
    else:
        fake.data.pop()
    await service.apply(BOOK, preview.id, insert=insert)
    if not insert:
        assert fake.calls[-1] == ("filter", BOOK, SHEET, {2: ">0"})


async def test_pinned_header_applies_to_raw_query_and_scopes_sheet_list(
    excel: tuple[ExcelService, FakeExcel],
) -> None:
    service, fake = excel
    fake.header_row = 1
    fake.data = [["Title", "Unselected"], ["Part", "Cost"], ["P100", 12]]
    selected = await service.plan(BOOK, ExcelPlan(action="columns", sheet=SHEET, header_row=2))
    assert selected.header_row == 2
    preview = await service.plan(
        BOOK, ExcelPlan(action="query", sheet=SHEET, columns=["Cost"]), header_id=selected.id
    )
    assert preview.header_row == 2
    assert preview.rows == [[12]]
    assert preview.column_addresses == ["B"]
    sheets = await service.plan(BOOK, ExcelPlan(action="sheets"), header_id=selected.id)
    assert sheets.rows == [[SHEET]]
    assert not any(call[0] == "sheets" for call in fake.calls)


async def test_scoped_columns_restrict_metadata_query_and_conditions(
    excel: tuple[ExcelService, FakeExcel],
) -> None:
    service, fake = excel
    fake.left = 3
    fake.data = [["ID", "Private", "Amount"], [1, "secret", 7], [None, "other", None]]
    inspect = ExcelPlan(action="columns", sheet=SHEET)
    header = await service.plan(BOOK, inspect)

    async def scoped(plan: ExcelPlan):
        return await service.plan(BOOK, plan, header_id=header.id, column_scope=["E", "C"])

    assert (await scoped(inspect)).rows == [["ID", "C"], ["Amount", "E"]]
    assert (await scoped(ExcelPlan(action="sheets"))).rows == [[SHEET]]
    for span in (None, "A:Z"):
        result = await scoped(ExcelPlan(action="query", sheet=SHEET, range=span))
        assert result.rows == [[1, 7]] and result.column_addresses == ["C", "E"]
    assert (await scoped(ExcelPlan(action="query", sheet=SHEET, aggregate="count"))).rows == [[1]]
    secret = Condition(address="D", op="eq", value="secret")
    for plan in (
        ExcelPlan(action="query", sheet=SHEET, range="D"),
        ExcelPlan(action="query", sheet=SHEET, columns=["Private"]),
        ExcelPlan(action="query", sheet=SHEET, any_of=[[secret]]),
        ExcelPlan(action="query", sheet=SHEET, aggregate="count", group_by="Private"),
        ExcelPlan(action="chart", sheet=SHEET, chart="bar", columns=["Private", "Amount"]),
        ExcelPlan(action="filter", sheet=SHEET, conditions=[secret]),
    ):
        with pytest.raises(InvalidRequestError):
            await scoped(plan)
    with pytest.raises(InvalidRequestError):
        await service.plan(BOOK, inspect, column_scope=["C"])
    for invalid in ([], ["C", "c"], ["F"], ["XFE"]):
        with pytest.raises(InvalidRequestError):
            await service.plan(BOOK, inspect, header_id=header.id, column_scope=invalid)


@pytest.mark.parametrize("header_row", [0, 2])
async def test_pinned_header_requires_the_confirmed_row(
    excel: tuple[ExcelService, FakeExcel],
    header_row: int,
) -> None:
    service, fake = excel
    selected = await service.plan(BOOK, ExcelPlan(action="columns", sheet=SHEET, header_row=1))
    read_count = fake.calls.count(("read", BOOK, SHEET))
    with pytest.raises((InvalidRequestError, ConflictError)):
        await service.plan(
            BOOK,
            ExcelPlan(action="query", sheet=SHEET, header_row=header_row),
            header_id=selected.id,
        )
    assert fake.calls.count(("read", BOOK, SHEET)) == read_count


@pytest.mark.parametrize("change", ["sheet", "offset", "name", "book", "other_sheet"])
async def test_pinned_header_rejects_stale_target_or_layout(
    excel: tuple[ExcelService, FakeExcel],
    change: str,
) -> None:
    service, fake = excel
    selected = await service.plan(BOOK, ExcelPlan(action="columns", sheet=SHEET, header_row=1))
    book = BOOK
    sheet = SHEET
    if change == "sheet":
        fake.identity = object()
    elif change == "offset":
        fake.left += 1
    elif change == "name":
        fake.data[0][0] = "Changed"
    elif change == "book":
        book = OTHER_BOOK
    else:
        sheet = "OtherSheet"
    with pytest.raises((InvalidRequestError, ConflictError)):
        await service.plan(book, ExcelPlan(action="query", sheet=sheet), header_id=selected.id)
    assert all(call[0] != "read" for call in fake.calls)


async def test_only_current_original_column_metadata_can_pin_a_header(
    excel: tuple[ExcelService, FakeExcel],
) -> None:
    service, _ = excel
    query = ExcelPlan(action="query", sheet=SHEET)
    original_metadata = await service.plan(BOOK, ExcelPlan(action="columns", sheet=SHEET))
    original_query = await service.plan(BOOK, query)
    sheet_list = await service.plan(BOOK, ExcelPlan(action="sheets"))
    derived_metadata = await service.plan(
        BOOK, ExcelPlan(action="columns", sheet=SHEET), source_id=original_query.id
    )
    for result_id in (original_query.id, sheet_list.id, derived_metadata.id):
        with pytest.raises((InvalidRequestError, ConflictError, NotFoundError)):
            await service.plan(BOOK, query, header_id=result_id)

    for _ in range(MAX_RESULTS):
        await service.plan(BOOK, ExcelPlan(action="sheets"))
    with pytest.raises(NotFoundError):
        await service.plan(BOOK, query, header_id=original_metadata.id)


async def test_large_scope_survives_probes_and_rejects_unselected_inputs(
    excel: tuple[ExcelService, FakeExcel], monkeypatch: pytest.MonkeyPatch
) -> None:
    service, fake = excel
    names = [f"Year{i}" for i in range(520)]
    monkeypatch.setattr(fake, "sheets", lambda _: names)
    assert len((await service.plan(BOOK, ExcelPlan(action="sheets"))).rows) == 520
    picks = []
    for name in names[:30]:
        header = await service.plan(BOOK, ExcelPlan(action="columns", sheet=name))
        picks.append(SheetPick(sheet=name, header_id=header.id, columns=["B"]))
    scoped = await service.create_scope(BOOK, picks)
    for name in names[30:60]:
        await service.plan(BOOK, ExcelPlan(action="columns", sheet=name))
    result = await service.plan(BOOK, ExcelPlan(action="sheets"), scope_id=scoped)
    assert result.rows == [[s] for s in names[:30]]
    first = names[0]
    meta = await service.plan(BOOK, ExcelPlan(action="columns", sheet=first), scope_id=scoped)
    assert meta.rows == [["Value", "B"]] and meta.restricted_columns == 1
    for plan in [
        ExcelPlan(action="columns", sheet=names[-1]),
        ExcelPlan(action="query", sheet=names[-1]),
        ExcelPlan(action="query", sheets=[first, names[-1]], aggregate="count"),
        ExcelPlan(action="chart", sheets=[first, names[-1]], chart="bar", aggregate="count"),
        ExcelPlan(action="query", sheet=first, columns=["Label"]),
        ExcelPlan(
            action="query", sheet=first, any_of=[[Condition(address="A", op="eq", value="X")]]
        ),
        ExcelPlan(
            action="filter", sheet=first, conditions=[Condition(address="A", op="eq", value="X")]
        ),
        ExcelPlan(action="query", sheets=names[:2], aggregate="sum", measure="Label"),
        ExcelPlan(
            action="query",
            sheets=names[:2],
            conditions=[Condition(column="Region", op="eq", value="X")],
        ),
    ]:
        with pytest.raises(InvalidRequestError):
            await service.plan(BOOK, plan, scope_id=scoped)
    assert not any(call[0] == "read" and call[2] == names[-1] for call in fake.calls)
    for book, token in [(OTHER_BOOK, scoped), (BOOK, "expired")]:
        with pytest.raises(NotFoundError):
            await service.plan(book, ExcelPlan(action="sheets"), scope_id=token)
    fake.data[0][1] = "Changed"
    with pytest.raises(ConflictError):
        await service.plan(BOOK, ExcelPlan(action="columns", sheet=first), scope_id=scoped)
    with pytest.raises(ConflictError):
        await service.create_scope(BOOK, picks)


async def test_combined_snapshot_pages_chart_change_and_undo(
    excel: tuple[ExcelService, FakeExcel],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service, fake = excel
    names = [SHEET, "History"]
    fake.data = [["Region", "Value"], *[["East", i] for i in range(501)]]
    monkeypatch.setattr(fake, "sheets", lambda _: names)
    listing = await service.plan(BOOK, ExcelPlan(action="sheets"))
    picks = [
        SheetPick(sheet=name, catalog_id=listing.id, header_id=None, columns=None) for name in names
    ]
    scope = await service.create_scope(BOOK, picks)
    result = await service.plan(
        BOOK, ExcelPlan(action="query", sheets=names, document_title="Report"), scope_id=scope
    )
    assert result.source_sheets == names and result.total == 1002
    assert result.columns == ["원본 시트", "Region", "Value"]
    assert (await service.result(result.id, offset=500, limit=2)).rows == [
        [SHEET, "East", 500],
        ["History", "East", 0],
    ]
    follow = ExcelPlan(action="query", sheet=result.sheet, group_by="원본 시트", aggregate="count")
    counts = await service.plan(BOOK, follow, scope_id=scope, source_id=result.id)
    assert counts.rows == [[SHEET, 501], ["History", 501]]
    with pytest.raises(ConflictError):
        await service.plan(
            BOOK, follow, scope_id=await service.create_scope(BOOK, picks), source_id=result.id
        )
    compare = ExcelPlan(action="chart", sheets=names, chart="bar", aggregate="sum", measure="Value")
    chart = await service.plan(BOOK, compare, scope_id=scope)
    assert chart.rows == [[name, 125250] for name in names]
    with pytest.raises(InvalidRequestError):
        await service.apply(BOOK, chart.id, insert=True)
    for target in [None, "Other"]:
        with pytest.raises(InvalidRequestError):
            await service.plan(
                BOOK,
                compare.model_copy(update={"insert_chart": True, "target_sheet": target}),
                scope_id=scope,
            )
    run = ExcelRun("session", "run")
    derived = ExcelPlan(
        action="chart",
        sheet=counts.sheet,
        chart="bar",
        columns=[*counts.columns],
        insert_chart=True,
        target_sheet="History",
    )
    proposal = await service.plan(BOOK, derived, scope_id=scope, source_id=counts.id, run=run)
    assert proposal.source_sheets == names and proposal.target_sheet == "History"
    info = await service.auto_apply(BOOK, proposal.id, run)
    assert info.sheet == "History" and len(fake.changes) == 1
    assert await service.undo(BOOK, info.undo_id) is None
    with pytest.raises(ConflictError):
        await service.apply(BOOK, proposal.id, insert=True)
    for _ in range(MAX_RESULTS):
        await service.plan(
            BOOK, ExcelPlan(action="query", sheet=SHEET, aggregate="count"), scope_id=scope
        )
    with pytest.raises(NotFoundError):
        await service.plan(BOOK, follow, scope_id=scope, source_id=result.id)


def test_multi_sheet_plan_rejects_batch_mutations_and_positional_mapping() -> None:
    for fields in [
        {"action": "clear_filter"},
        {"action": "filter"},
        {"action": "query", "range": "B"},
        {"action": "query", "columns": [{"address": "C"}]},
        {"action": "query", "sheet": SHEET},
        {"action": "query", "header_row": 0},
        {"action": "chart", "chart": "bar", "columns": ["Region", "Value"]},
    ]:
        with pytest.raises(ValidationError):
            ExcelPlan.model_validate({"sheets": [SHEET, "History"], **fields})


async def test_scope_cancellation_and_schema_mismatch(
    excel: tuple[ExcelService, FakeExcel], monkeypatch: pytest.MonkeyPatch
) -> None:
    service, fake = excel
    names = [SHEET, "Archive"]
    monkeypatch.setattr(fake, "sheets", lambda _: names)
    listing = await service.plan(BOOK, ExcelPlan(action="sheets"))
    picks = [SheetPick(sheet=n, catalog_id=listing.id, header_id=None, columns=None) for n in names]

    async def disconnected() -> bool:
        return len(fake.calls) > 0

    with pytest.raises(UnavailableError, match="취소"):
        await service.create_scope(BOOK, picks, disconnected=disconnected)
    assert fake.calls == [("headers", BOOK, SHEET)]
    original = fake.headers

    def headers(book_id: str, sheet: str) -> ExcelLayout:
        if sheet == "Archive":
            return ExcelLayout(1, 1, 6, 1, ("Label", "Region", "Value"))
        return original(book_id, sheet)

    monkeypatch.setattr(fake, "headers", headers)
    token = await service.create_scope(BOOK, picks)
    with pytest.raises(InvalidRequestError, match="공통 열"):
        await service.plan(BOOK, ExcelPlan(action="query", sheets=names), scope_id=token)
    assert not any(call[0] == "read" for call in fake.calls)


@pytest.mark.parametrize("alternative", [False, True])
@pytest.mark.parametrize("operand", [1, "1"])
async def test_combined_count_rejects_mixed_condition_only_columns(
    excel: tuple[ExcelService, FakeExcel],
    monkeypatch: pytest.MonkeyPatch,
    alternative: bool,
    operand: int | str,
) -> None:
    service, fake = excel
    fake.data = [["Model", "Other"], [1, 42]]
    names = [SHEET, "History"]
    monkeypatch.setattr(fake, "sheets", lambda _: names)
    listing = await service.plan(BOOK, ExcelPlan(action="sheets"))
    picks = [SheetPick(sheet=n, catalog_id=listing.id, header_id=None, columns=None) for n in names]
    scope = await service.create_scope(BOOK, picks)

    def read(book_id: str, sheet: str, **kwargs: object) -> ExcelGrid:
        return ExcelGrid(fake.layout(None), [[1, 42] if sheet == SHEET else ["1", 43]])

    monkeypatch.setattr(fake, "read", read)
    condition = Condition(column="Model", op="eq", value=operand)
    plan = ExcelPlan(
        action="query",
        sheets=names,
        aggregate="count",
        conditions=[] if alternative else [condition],
        any_of=[[condition]] if alternative else [],
    )
    with pytest.raises(InvalidRequestError, match="형식"):
        await service.plan(BOOK, plan, scope_id=scope)
    count = ExcelPlan(action="query", sheets=names, aggregate="count")
    assert (await service.plan(BOOK, count, scope_id=scope)).rows == [[n, 1] for n in names]


@pytest.mark.parametrize(
    "args",
    [
        {"action": "query", "columns": []},
        {"action": "query", "terms": ["firmware"]},
        {"action": "query", "limit": True},
        {"action": "query", "limit": 0},
        {"action": "query", "limit": 1001},
        {"action": "query", "order": "desc"},
        {"action": "query", "aggregate": "sum"},
        {"action": "query", "aggregate": "count", "measure": "Cost"},
        {"action": "query", "aggregate": "count", "group_by": "Model", "order_by": "Cost"},
        {"action": "columns", "terms": [" "]},
        {"action": "columns", "order_by": "Model"},
        {"action": "filter", "conditions": [{"address": "A", "op": "eq", "value": "ok"}]},
        {"action": "clear_filter"},
        {"action": "clear_filter", "sheet": SHEET, "limit": 1},
        {"action": "chart", "chart": "bar", "columns": ["Region", "Value"], "insert_chart": True},
        {"action": "query", "sheets": ["A", "B"], "order_by": {"address": "A"}},
    ],
)
def test_plan_rejects_ambiguous_and_incompatible_options(args: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        ExcelPlan.model_validate(args)


async def test_scoped_search_hides_fields_even_in_corrections_and_cannot_rebind(
    excel: tuple[ExcelService, FakeExcel],
) -> None:
    service, fake = excel
    fake.data = [
        ["FirmwareVersion", "SecretFirmware", "Firmware", "FW_FIRMWARE", "Other"],
        ["a", "hidden", "b", "c", "d"],
    ]
    header = await service.plan(BOOK, ExcelPlan(action="columns", sheet=SHEET))
    pick = SheetPick(sheet=SHEET, header_id=header.id, columns=["A", "C", "D", "E"])
    scope = await service.create_scope(BOOK, [pick])
    plan = ExcelPlan(action="columns", terms=["firmware", "firmware version"])
    matched = await service.plan(BOOK, plan, scope_id=scope)
    assert matched.rows == [["Firmware", "C"], ["FirmwareVersion", "A"], ["FW_FIRMWARE", "D"]]
    assert matched.restricted_columns == 4 and matched.total == 3
    with pytest.raises(ColumnError) as error:
        await service.plan(BOOK, ExcelPlan(action="query", columns=["firmware"]), scope_id=scope)
    assert error.value.code == "unknown_column"
    assert error.value.candidates == ["Firmware", "FW_FIRMWARE", "FirmwareVersion"]
    with pytest.raises(InvalidRequestError):
        await service.plan(
            BOOK, ExcelPlan(action="query", order_by="SecretFirmware"), scope_id=scope
        )
    with pytest.raises(InvalidRequestError):
        await service.plan(BOOK, ExcelPlan(action="query"))
    legacy = await service.plan(BOOK, plan, header_id=header.id, column_scope=["C"])
    assert legacy.rows == [["Firmware", "C"]]
    for preview in (matched, legacy):
        with pytest.raises(ConflictError):
            await service.create_scope(
                BOOK, [SheetPick(sheet=SHEET, header_id=preview.id, columns=None)]
            )
        with pytest.raises(ConflictError):
            await service.plan(BOOK, ExcelPlan(action="query"), header_id=preview.id)
    previous = await service.plan(
        BOOK, ExcelPlan(action="query", columns=["Firmware"]), scope_id=scope
    )
    search = await service.plan(BOOK, plan, scope_id=scope, source_id=previous.id)
    assert search.rows == [["Firmware", "C"]]


async def test_common_columns_ignore_missing_duplicates_and_unselected_fields(
    excel: tuple[ExcelService, FakeExcel],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service, fake = excel
    names = ["Sales2025", "Sales"]
    monkeypatch.setattr(fake, "sheets", lambda _: [*names, "Unselected"])
    fake.data = [["Model", "Price", "Private", "Value", "Value", "Only"], [1, 2, 3, 4, 5, 6]]
    headers = fake.headers

    def layout(book: str, sheet: str, **kwargs: object) -> ExcelLayout:
        if sheet == "Sales":
            return ExcelLayout(1, 1, 2, 1, ("Price", "Model", "Private", "Value", "Other", ""))
        return headers(book, sheet)

    monkeypatch.setattr(fake, "headers", layout)
    picks = []
    for name in names:
        header = await service.plan(BOOK, ExcelPlan(action="columns", sheet=name))
        allowed = ["A", "B", "D", "E", "F"] if name == "Sales" else None
        picks.append(SheetPick(sheet=name, header_id=header.id, columns=allowed))
    token = await service.create_scope(BOOK, picks)
    search = ExcelPlan(action="sheets", terms=["sales", "unselected"])
    assert (await service.plan(BOOK, search, scope_id=token)).rows == [["Sales"], ["Sales2025"]]
    common = ExcelPlan(action="columns", sheets=names)
    result = await service.plan(BOOK, common, scope_id=token)
    assert result.rows == [["Model", None], ["Price", None]] and not result.can_reference
    ranked = ExcelPlan(action="columns", sheets=names, terms=["pri"])
    assert (await service.plan(BOOK, ranked, scope_id=token)).rows == [["Price", None]]
    for bad in [
        ExcelPlan(action="query"),
        ExcelPlan(action="columns"),
        ExcelPlan(action="columns", sheets=["Sales", "Unselected"]),
    ]:
        with pytest.raises(InvalidRequestError):
            await service.plan(BOOK, bad, scope_id=token)
    with pytest.raises(InvalidRequestError):
        await service.plan(BOOK, ExcelPlan(action="query"), scope_id=token, source_id=result.id)
    with pytest.raises(ConflictError):
        await service.create_scope(
            BOOK, [SheetPick(sheet=SHEET, header_id=result.id, columns=None)]
        )
    assert all(call[0] != "read" for call in fake.calls)
    fake.identity = object()
    with pytest.raises(ConflictError):
        await service.plan(BOOK, common, scope_id=token)


async def test_sort_and_limit_after_projection_grouping_and_combination(
    excel: tuple[ExcelService, FakeExcel],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service, fake = excel
    names = [SHEET, "Archive"]
    monkeypatch.setattr(fake, "sheets", lambda _: names)
    listing = await service.plan(BOOK, ExcelPlan(action="sheets"))
    picks = [
        SheetPick(sheet=name, catalog_id=listing.id, header_id=None, columns=None) for name in names
    ]
    token = await service.create_scope(BOOK, picks)
    top = ExcelPlan(
        action="query",
        sheets=names,
        columns=["Region", "Value"],
        order_by="Value",
        order="desc",
        limit=3,
    )
    result = await service.plan(BOOK, top, scope_id=token)
    assert result.rows == [[SHEET, "East", 10], ["Archive", "East", 10], [SHEET, "East", 4]]
    assert "내림차순" in result.query_description and "3행" in result.query_description
    follow = ExcelPlan(
        action="query",
        aggregate="sum",
        measure="Value",
        group_by="원본 시트",
        order="desc",
        limit=1,
    )
    assert (await service.plan(BOOK, follow, scope_id=token, source_id=result.id)).rows == [
        [SHEET, 14]
    ]
    chart = ExcelPlan(
        action="chart",
        chart="bar",
        sheets=names,
        aggregate="sum",
        measure="Value",
        order="desc",
        limit=1,
    )
    assert (await service.plan(BOOK, chart, scope_id=token)).rows == [[SHEET, 12]]
    address = ExcelPlan.model_validate(
        {"action": "query", "sheet": SHEET, "range": "B", "order_by": {"address": "B"}}
    )
    assert (await service.plan(BOOK, address, scope_id=token)).rows == [[-2], [4], [10], [None]]
    missing = ExcelPlan(action="query", sheet=SHEET, columns=["Region"], order_by="Value")
    with pytest.raises(InvalidRequestError):
        await service.plan(BOOK, missing, scope_id=token)


async def test_blank_comparison_sort_and_aggregate_on_numeric_columns(
    excel: tuple[ExcelService, FakeExcel],
) -> None:
    service, fake = excel
    fake.data = [["ID", "Amount"], ["A", ""], ["B", None], ["C", 0], ["D", 2]]
    for op, expected in [("eq", [["A", ""], ["B", None]]), ("ne", [["C", 0], ["D", 2]])]:
        plan = ExcelPlan.model_validate(
            {
                "action": "query",
                "sheet": SHEET,
                "conditions": [{"column": "Amount", "op": op, "value": ""}],
            }
        )
        assert (await service.plan(BOOK, plan)).rows == expected
    order = ExcelPlan(action="query", sheet=SHEET, order_by="Amount", limit=1)
    assert (await service.plan(BOOK, order)).rows == [["C", 0]]
    avg = ExcelPlan(action="query", sheet=SHEET, aggregate="avg", measure="Amount")
    assert (await service.plan(BOOK, avg)).rows == [[1]]


async def test_limit_and_short_circuit_do_not_hide_bad_condition_or_sort_types(
    excel: tuple[ExcelService, FakeExcel],
) -> None:
    service, fake = excel
    fake.data = [["Model", "Amount"], ["A", 5], ["A", "5"]]
    plans = [
        ExcelPlan(action="query", sheet=SHEET, order_by="Amount", limit=1),
        ExcelPlan(
            action="query",
            sheet=SHEET,
            limit=1,
            any_of=[
                [Condition(column="Model", op="eq", value="A")],
                [Condition(column="Amount", op="eq", value=5)],
            ],
        ),
    ]
    for plan in plans:
        with pytest.raises(InvalidRequestError, match="형식"):
            await service.plan(BOOK, plan)
