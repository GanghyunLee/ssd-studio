import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { jsonResponse, projectFixture, renderStudio, runtimeFixture, workspaceFixture } from "../../test/harness";
import { AppShell } from "../layout/AppShell";

vi.mock("@xterm/xterm", () => import("../../test/fakeXterm"));
vi.mock("@xterm/addon-fit", () => import("../../test/fakeXterm"));
vi.mock("@xterm/addon-web-links", () => import("../../test/fakeXterm"));

const base = "/api/studio/excel";
const excelAgent = "/excel-agent/w1/local/api";
const books = [{ id: "first", name: "Pilot.xlsx" }, { id: "second", name: "Other.xlsx" }];
const local = { id: "local", kind: "local", label: "Local", available: true };
const routes = {
  "GET /api/studio/projects": [projectFixture()],
  "GET /api/studio/projects/p1/workspaces": [workspaceFixture(), workspaceFixture({
    id: "w2", kind: "worktree", branch: "pilot", is_main: false,
  })],
  [`GET ${base}/books`]: books,
  [`POST ${base}/inspect`]: ({ body }: { body: { book_id: string } }) => ({
    id: "sheets", book_id: body.book_id, sheet: null, rows: [["Summary"], ["Sales"]], total: 2,
  }),
  [`POST ${base}/scopes`]: ({ body }: { body: { book_id: string } }) =>
    ({ book_id: body.book_id, scope_id: "scope-" + body.book_id }),
  [`GET ${base}/undo`]: { undo: null },
  "GET /api/studio/agent/providers": { providers: [local], config_path: "" },
};

async function openExcel(user: ReturnType<typeof userEvent.setup>, apply = true) {
  await user.click(screen.getByRole("tab", { name: "Excel Studio" }));
  await user.click(screen.getByRole("button", { name: "열린 통합 문서 새로 고침" }));
  const book = await screen.findByRole("checkbox", { name: "Pilot.xlsx" });
  expect(book).not.toBeChecked();
  if (apply) {
    await user.click(book);
    await user.click(screen.getByRole("button", { name: "범위 적용" }));
  }
  return book;
}

async function switchBook(user: ReturnType<typeof userEvent.setup>) {
  await user.click(screen.getByRole("checkbox", { name: "Other.xlsx" }));
  await user.click(screen.getByRole("button", { name: "범위 적용" }));
}

async function selectExcelProvider(user: ReturnType<typeof userEvent.setup>, tab: string) {
  const sidebar = within(screen.getByRole("complementary", { name: "Excel 에이전트" }));
  const composer = await sidebar.findByRole("textbox", { name: "메시지 입력" });
  const chip = within(composer.closest<HTMLElement>(".alc-panel")!).getByRole("button", { name: /^Claude/ });
  await user.click(chip);
  const picker = () => within(screen.getByRole("dialog", { name: "모델 설정" }));
  // jsdom places the resize handles at (0, 0), where the default pointer event would hit them.
  const coords = { clientX: 100, clientY: 100 };
  await user.pointer({ keys: "[MouseLeft]", target: picker().getByRole("tab", { name: tab }), coords });
  expect(picker().getByRole("tab", { name: tab })).toHaveFocus();
  await user.pointer({ keys: "[MouseLeft]", target: picker().getByRole("button", { name: "닫기" }), coords });
}

describe("Excel Studio", () => {
  it("shows data sharing and header guidance before looking up open workbooks", async () => {
    const user = userEvent.setup();
    const { calls } = renderStudio(<AppShell />, { routes });
    await user.click(screen.getByRole("tab", { name: "Excel Studio" }));
    expect(calls.some(({ path }) => path === `${base}/books`)).toBe(false);
    const explorer = within(screen.getByRole("complementary", { name: "Excel 탐색기" }));
    expect(explorer.getByText("자동화와 반출이 허용된 문서만 열어 두세요.")).toBeVisible();
    const notice = screen.getByText(/에이전트에게 열려 있는 Excel 문서의 데이터 조회, 필터 적용, 차트 삽입을 요청하세요/);
    expect(notice).toBeVisible();
    expect(notice).toHaveTextContent("질문과 시트 이름, 열 이름이 모델에 전달될 수 있으니 보안에 유의하세요.");
    expect(notice).toHaveTextContent("헤더가 없으면 데이터가 열 이름으로 전달될 수 있습니다.");
    expect(notice).toHaveTextContent("탐색기에서 시트 선택 → ‘헤더 없음’ → ‘헤더 확인’ → 필요한 열 다시 선택 → ‘범위 적용’ 순으로 진행하세요.");
  });

  it("shows the policy error when finding open workbooks is disabled", async () => {
    const user = userEvent.setup();
    const message = "서버 시작 설정에서 Excel 자동화가 차단되어 있습니다 (SSD_STUDIO_EXCEL_AUTOMATION).";
    renderStudio(<AppShell />, { routes: {
      ...routes,
      [`GET ${base}/books`]: () => jsonResponse({ error: { code: "unavailable", message } }, 503),
    } });
    await user.click(screen.getByRole("tab", { name: "Excel Studio" }));
    await user.click(screen.getByRole("button", { name: "열린 통합 문서 새로 고침" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(message);
  });

  it("keeps the applied document, approval and draft text while browsing other books", async () => {
    useFixtureWorkspace();
    const user = userEvent.setup();
    const { calls } = renderStudio(<AppShell />, { routes });
    const book = await openExcel(user);
    const composer = await screen.findByRole("textbox", { name: "메시지 입력" });
    const explorer = within(screen.getByRole("complementary", { name: "Excel 탐색기" }));
    expect(explorer.getByText("자동화와 반출이 허용된 문서만 열어 두세요.")).toBeVisible();
    const permission = screen.getByRole("combobox", { name: "Excel 변경 권한" });
    await user.selectOptions(permission, "auto");
    composer.focus();
    await user.keyboard("Compare totals");
    await user.click(screen.getByRole("button", { name: "Other.xlsx 펼치기" }));
    const other = screen.getByRole("checkbox", { name: "Other.xlsx" });
    expect(other).not.toBeChecked();
    await user.click(await screen.findByRole("checkbox", { name: "Sales" }));
    expect(other).toBePartiallyChecked();
    expect(book).not.toBeChecked();
    expect(screen.getByRole("textbox", { name: "메시지 입력" })).toBe(composer);
    expect(composer).toHaveValue("Compare totals");
    expect(permission).toHaveValue("auto");
    await user.click(screen.getByRole("button", { name: "선택만 보기" }));
    expect(screen.queryByRole("checkbox", { name: "Summary" })).toBeNull();
    await user.click(screen.getByRole("button", { name: "변경 취소" }));
    expect(screen.getByRole("checkbox", { name: "Pilot.xlsx" })).toBeChecked();
    await user.click(screen.getByRole("button", { name: "선택 해제" }));
    expect(composer).toBeVisible();
    await user.click(screen.getByRole("button", { name: "범위 적용" }));
    expect(screen.queryByRole("textbox", { name: "메시지 입력" })).toBeNull();
    expect(calls.filter(c => c.path === `${base}/scopes`)).toHaveLength(1);
  });

  it("ignores a late sheet list after collapsing the dock", async ({ onTestFinished }) => {
    const user = userEvent.setup();
    let finish!: (value: object) => void;
    const pending = new Promise<object>(resolve => { finish = resolve; });
    const width = vi.spyOn(Element.prototype, "clientWidth", "get").mockReturnValue(1000);
    onTestFinished(() => { width.mockRestore(); });
    renderStudio(<AppShell />, { routes: { ...routes, [`POST ${base}/inspect`]: () => pending } });
    await openExcel(user, false);
    await user.click(screen.getByRole("button", { name: "Pilot.xlsx 펼치기" }));
    await user.click(screen.getByRole("button", { name: "탐색기 접기" }));
    await act(async () => finish({ book_id: "first", sheet: null, rows: [["Stale"]], total: 1 }));
    await user.click(screen.getByRole("button", { name: "탐색기 펼치기" }));
    expect(screen.queryByText("Stale")).toBeNull();
    expect(screen.getByRole("checkbox", { name: "Pilot.xlsx" })).toBeEnabled();
    const divider = screen.getByRole("separator", { name: "탐색기 너비" });
    fireEvent.keyDown(divider, { key: "ArrowRight" });
    expect(divider).toHaveAttribute("aria-valuenow", "300");
  });

  it("keeps the original sheet identity when checking the whole book after refresh", async () => {
    useFixtureWorkspace();
    const user = userEvent.setup();
    let version = 0;
    const { calls } = renderStudio(<AppShell />, { routes: {
      ...routes,
      [`POST ${base}/inspect`]: () => ({
        id: "list-" + ++version, book_id: "first", sheet: null, rows: [["Summary"], ["Sales"]], total: 2,
      }),
    } });
    await openExcel(user, false);
    await user.click(screen.getByRole("button", { name: "Pilot.xlsx 펼치기" }));
    await user.click(await screen.findByRole("checkbox", { name: "Summary" }));
    await user.click(screen.getByRole("button", { name: "열린 통합 문서 새로 고침" }));
    const book = await screen.findByRole("checkbox", { name: "Pilot.xlsx" });
    expect(book).toBePartiallyChecked();
    await user.click(book);
    const captureMode = screen.getByRole("combobox", { name: "Excel 선택 범위 가져오기 전용 헤더" });
    expect(captureMode).toHaveValue("first");
    expect(within(captureMode).queryByRole("option", { name: "행 번호 지정" })).toBeNull();
    await user.click(screen.getByRole("button", { name: "범위 적용" }));
    expect(calls.find(c => c.path === `${base}/scopes`)?.body).toEqual({ book_id: "first", sheets: [
      { sheet: "Summary", catalog_id: "list-1", header_id: null, columns: null },
      { sheet: "Sales", catalog_id: "list-2", header_id: null, columns: null },
    ] });
  });

  it("keeps pending headers and the original catalog for each check across refreshes", async () => {
    useFixtureWorkspace();
    const user = userEvent.setup();
    let version = 1;
    const { calls } = renderStudio(<AppShell />, { routes: {
      ...routes,
      [`GET ${base}/books`]: () => [{ id: "first", name: version === 3 ? "Renamed.xlsx" : "Pilot.xlsx" }],
      [`POST ${base}/inspect`]: ({ body }: { body: { sheet?: string } }) => body.sheet
        ? { id: "header", book_id: "first", sheet: body.sheet, rows: [["", "A"]], total: 1, header_row: 0 }
        : { id: "list-" + version, book_id: "first", sheet: null, rows: [["Summary"], ["Sales"]], total: 2 },
    } });
    await openExcel(user, false);
    const expand = () => user.click(screen.getByRole("button", { name: "Pilot.xlsx 펼치기" }));
    const refresh = () => user.click(screen.getByRole("button", { name: "열린 통합 문서 새로 고침" }));
    await expand();
    await user.click(await screen.findByRole("checkbox", { name: "Summary" }));
    await user.selectOptions(screen.getByRole("combobox", { name: "헤더 방식" }), "none");
    version = 2;
    await refresh();
    await expand();
    await user.click(await screen.findByRole("checkbox", { name: "Sales" }));
    expect(screen.getByRole("button", { name: "범위 적용" })).toBeDisabled();
    await user.click(screen.getByRole("button", { name: "Summary" }));
    expect(screen.getByRole("combobox", { name: "헤더 방식" })).toHaveValue("none");
    await user.click(screen.getByRole("button", { name: "헤더 확인" }));
    await user.click(screen.getByRole("button", { name: "범위 적용" }));
    expect(calls.find(c => c.path === `${base}/scopes`)?.body).toEqual({ book_id: "first", sheets: [
      { sheet: "Summary", catalog_id: "list-1", header_id: "header", columns: null },
      { sheet: "Sales", catalog_id: "list-2", header_id: null, columns: null },
    ] });
    const permission = await screen.findByRole("combobox", { name: "Excel 변경 권한" });
    await user.selectOptions(permission, "auto");
    version = 3;
    await refresh();
    expect(screen.getByText("Renamed.xlsx", { selector: "strong" })).toBeVisible();
    expect(screen.getByRole("combobox", { name: "Excel 변경 권한" })).toHaveValue("auto");
  });

  it("previews the Excel selection and applies the chosen relative header only on confirmation", async () => {
    useFixtureWorkspace();
    const user = userEvent.setup();
    const { calls } = renderStudio(<AppShell />, { routes: {
      ...routes,
      [`POST ${base}/selection`]: ({ body }: { body: { header_index: number } }) => {
        const index = body.header_index;
        return {
          id: `selection-${index}`, book_id: "first", sheet: "Sales", selection: "C5:D20",
          columns: ["열 이름", "주소"], header_row: index ? 4 + index : 0,
          rows: [[index ? "Name" : "", "C"], [index ? "Amount" : "", "D"]], total: 2, chart: null,
        };
      },
    } });
    await openExcel(user, false);
    await user.click(screen.getByRole("button", { name: "Pilot.xlsx 펼치기" }));
    await user.click(await screen.findByRole("checkbox", { name: "Summary" }));
    const capture = screen.getByRole("button", { name: "Excel 선택 범위 가져오기" });
    const mode = screen.getByRole("combobox", { name: "헤더 방식" });
    await user.click(capture);
    expect(await screen.findByText(/헤더 1번째 행 .*실제 5행/)).toBeVisible();
    await user.selectOptions(mode, "relative");
    const row = screen.getByRole("textbox", { name: "범위 내 행 번호" });
    for (const invalid of ["", "0", "1.5", "1048577"]) {
      fireEvent.change(row, { target: { value: invalid } });
      expect(capture).toBeDisabled();
    }
    fireEvent.change(row, { target: { value: "2" } });
    await user.click(capture);
    expect(await screen.findByText(/헤더 2번째 행 .*실제 6행/)).toBeVisible();
    await user.click(await screen.findByRole("checkbox", { name: "D열 · Amount" }));
    expect(screen.getByRole("checkbox", { name: "Summary" })).toBeChecked();
    expect(screen.queryByRole("textbox", { name: "메시지 입력" })).toBeNull();
    await user.click(screen.getByRole("button", { name: "범위 적용" }));
    expect(await screen.findByText("적용됨 · 시트 2개")).toBeVisible();
    await user.selectOptions(mode, "none");
    await user.click(capture);
    expect(await screen.findByRole("checkbox", { name: "C열" })).toBeVisible();
    expect(screen.getByText("적용됨 · 시트 2개")).toBeVisible();
    expect(calls.filter(({ path }) => path === `${base}/selection`).map(({ body }) => body))
      .toEqual([1, 2, 0].map(header_index => ({ book_id: "first", header_index })));
    expect(calls.find(c => c.path === `${base}/scopes`)?.body).toEqual({ book_id: "first", sheets: [
      { sheet: "Summary", catalog_id: "sheets", header_id: null, columns: null },
      { sheet: "Sales", catalog_id: "sheets", header_id: "selection-2", columns: ["D"] },
    ] });
    expect(calls.some(({ method, path }) => method === "POST" && path.startsWith("/excel-agent/"))).toBe(false);
  });

  it("keeps each captured rectangle when changing the other sheet's header", async () => {
    const user = userEvent.setup();
    const first = { id: "a", sheet: "Summary", book_id: "first", selection: "B4:B10",
      header_row: 4, rows: [["Group", "B"]], total: 1 };
    const second = { ...first, id: "b", sheet: "Sales", selection: "D8:D80",
      header_row: 8, rows: [["Group", "D"]] };
    const captures = vi.fn().mockReturnValueOnce(first).mockReturnValueOnce(second);
    const { calls } = renderStudio(<AppShell />, { routes: {
      ...routes, [`POST ${base}/selection`]: captures,
      [`POST ${base}/inspect`]: ({ body }: { body: { sheet?: string } }) => body.sheet
        ? { ...first, id: "a2", header_row: 5 }
        : { id: "sheets", book_id: "first", sheet: null, rows: [["Summary"], ["Sales"]], total: 2 },
    } });
    const book = await openExcel(user, false);
    await user.click(book);
    const capture = screen.getByRole("button", { name: "Excel 선택 범위 가져오기" });
    await user.click(capture);
    await user.click(capture);
    await user.click(screen.getByRole("button", { name: "Summary" }));
    await user.selectOptions(screen.getByRole("combobox", { name: "헤더 방식" }), "relative");
    fireEvent.change(screen.getByRole("textbox", { name: "범위 내 행 번호" }), { target: { value: "2" } });
    expect(screen.getByRole("button", { name: "범위 적용" })).toBeDisabled();
    await user.click(screen.getByRole("button", { name: "헤더 확인" }));
    expect(await screen.findByText(/헤더 2번째 행 .*실제 5행/)).toBeVisible();
    expect(screen.getByText(/헤더 1번째 행 .*실제 8행/)).toBeVisible();
    expect(book).toBeChecked();
    await user.click(screen.getByRole("button", { name: "범위 적용" }));
    expect(calls.filter(c => c.path === `${base}/inspect`).at(-1)?.body).toEqual({
      book_id: "first", sheet: "Summary", selection_id: "a", header_index: 2,
    });
    expect(calls.find(c => c.path === `${base}/scopes`)?.body).toEqual({ book_id: "first", sheets: [
      { sheet: "Summary", catalog_id: "sheets", header_id: "a2", columns: null }, { sheet: "Sales", catalog_id: "sheets", header_id: "b", columns: null },
    ] });
  });

  it("inspects sheet headers without model requests even when a provider is available", async () => {
    useFixtureWorkspace();
    const user = userEvent.setup();
    const inspect = vi.fn(({ body }: { body: { sheet?: string; header_row?: number } }) =>
      body.sheet === undefined ? {
        id: "sheets", book_id: "first", sheet: null, columns: ["시트"], rows: [["Summary"]], total: 1, chart: null,
        header_row: null,
      } : {
        id: `headers-${body.header_row ?? "auto"}`, book_id: "first", sheet: "Summary", columns: ["열 이름", "주소"],
        rows: [[body.header_row === 0 ? "" : "Amount", "C"]], total: 1, chart: null,
        header_row: body.header_row ?? 3,
      });
    const { calls } = renderStudio(<AppShell />, { routes: { ...routes, [`POST ${base}/inspect`]: inspect } });
    expect(calls.some(({ path }) => path === `${base}/books`)).toBe(false);
    const book = await openExcel(user, false);
    expect(inspect).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "Pilot.xlsx 펼치기" }));
    const sheet = await screen.findByRole("checkbox", { name: "Summary" });
    expect(sheet).not.toBeChecked();
    await user.click(sheet);
    expect(book).toBeChecked();
    expect(inspect).toHaveBeenCalledTimes(1);
    await user.click(screen.getByRole("button", { name: "Summary 펼치기" }));
    expect(await screen.findByRole("checkbox", { name: "C열 · Amount" })).toBeChecked();
    await user.click(screen.getByText("열 목록 표로 보기"));
    expect(await screen.findByRole("cell", { name: "Amount" })).toBeVisible();
    expect(screen.getByRole("cell", { name: "C" })).toBeVisible();
    const headerMode = screen.getByRole("combobox", { name: "헤더 방식" });
    const inspectColumns = screen.getByRole("button", { name: "헤더 확인" });
    await user.selectOptions(headerMode, "none");
    await user.click(inspectColumns);
    expect(await screen.findByRole("checkbox", { name: "C열" })).toBeChecked();
    await user.selectOptions(headerMode, "absolute");
    const row = screen.getByRole("textbox", { name: "헤더 행 번호" });
    expect(inspectColumns).toBeDisabled();
    for (const invalid of ["0", "1.5", "1048577"]) {
      fireEvent.change(row, { target: { value: invalid } });
      expect(row).toHaveAttribute("aria-invalid", "true");
      expect(inspectColumns).toBeDisabled();
    }
    fireEvent.change(row, { target: { value: "1048576" } });
    await user.click(inspectColumns);
    expect(await screen.findByText(/헤더 1,048,576행/)).toBeVisible();
    expect(calls.filter(({ path }) => path === `${base}/inspect`).map(({ body }) => body)).toEqual([
      { book_id: "first" }, { book_id: "first", sheet: "Summary" },
      { book_id: "first", sheet: "Summary", header_row: 0 },
      { book_id: "first", sheet: "Summary", header_row: 1_048_576 },
    ]);
    expect(calls.some(({ method, path }) => method === "POST" && path.startsWith("/excel-agent/"))).toBe(false);
  });

  it("keeps per-run results, reference selection and confirmed changes scoped to the workbook", { timeout: 20_000 }, async () => {
    const user = userEvent.setup();
    window.localStorage.setItem("ssd-studio.selection", JSON.stringify({ projectId: "p1", workspaceId: "w1" }));
    const encoder = new TextEncoder();
    let controller!: ReadableStreamDefaultController<Uint8Array>;
    const send = (event: object) => controller.enqueue(encoder.encode(`data: ${JSON.stringify(event)}\n\n`));
    let finishPreview!: () => void;
    const pendingPreview = new Promise<void>((resolve) => { finishPreview = resolve; });
    let resolveIntermediate!: (result: object) => void;
    const intermediate = new Promise<object>((resolve) => { resolveIntermediate = resolve; });
    const undoFilter = { undo_id: "undo1", book_id: "first", sheet: "Summary", action: "filter", result_id: "result1" };
    const newerUndo = { ...undoFilter, undo_id: "undo2", sheet: "Other sheet", action: "chart", result_id: "elsewhere" };
    const earlierUndo = { ...undoFilter, undo_id: "undo0", sheet: "Archive", action: "clear_filter", result_id: "previous" };
    let latestUndo: object | null = null;
    const undoRequest = vi.fn()
      .mockImplementationOnce(() => {
        latestUndo = newerUndo;
        return jsonResponse({ error: { code: "excel_undo_conflict", message: "되돌리기 기록이 변경되었습니다." } }, 409);
      })
      .mockImplementationOnce(() => {
        latestUndo = undoFilter;
        return { undo: latestUndo };
      })
      .mockImplementationOnce(() => {
        latestUndo = earlierUndo;
        return { undo: latestUndo };
      })
      .mockImplementationOnce(() => {
        latestUndo = null;
        return { undo: latestUndo };
      });
    const { calls } = renderStudio(<AppShell />, { routes: {
      ...routes,
      "GET /api/studio/agent/providers": { providers: [
        { id: "claude", kind: "claude", label: "Claude", available: true },
        local,
      ], config_path: "" },
      "GET /api/studio/agent/models/local": { catalog: {
        provider: "local", label: "Local", auth_methods: [], permission_modes: [], efforts: [],
        defaults: { model: "qwen3:8b", effort: null, permission_mode: null, auth: null, fast: false, thinking: null },
        models: [{ id: "qwen3:8b", label: "qwen3:8b", available: true, efforts: [], supports_fast: false }],
      } },
      [`GET ${excelAgent}/sessions`]: { sessions: [] },
      [`POST ${excelAgent}/sessions`]: { id: "s1", created_at: "2026-12-23T00:00:00Z" },
      [`POST ${excelAgent}/sessions/s1/messages`]: () => new Response(
        new ReadableStream<Uint8Array>({ start: (value) => { controller = value; } }),
        { headers: { "Content-Type": "text/event-stream" } },
      ),
      [`GET ${base}/results/result1`]: () => pendingPreview.then(() => ({
        id: "result1", book_id: "first", sheet: "Summary", columns: ["Amount"], rows: [[20]],
        selection: "A2:D30", header_row: 3,
        total: 24, chart: null, filter_action: "filter", filter_description: "Amount > 10", can_reference: true,
      })),
      [`GET ${base}/results/intermediate`]: () => intermediate,
      [`POST ${base}/inspect`]: ({ body }: { body: { sheet?: string } }) => body.sheet ? {
        id: "pinned-header", book_id: "first", sheet: "Summary", columns: ["열 이름", "주소"],
        rows: [["Unused", "A"], ["Amount", "C"], ["", "D"]], total: 3, chart: null, header_row: 3,
      } : {
        id: "sheet-list", book_id: (body as { book_id: string }).book_id, sheet: null, columns: ["시트"], rows: [["Summary"]],
        total: 1, chart: null, header_row: null,
      },
      [`GET ${base}/results/result2`]: {
        id: "result2", book_id: "first", sheet: "Summary", columns: ["Group", "Amount"],
        rows: [["A", 20]], total: 1, chart: "bar", can_reference: true,
      },
      [`POST ${base}/filter`]: () => {
        latestUndo = undoFilter;
        return { applied: true, undo: latestUndo };
      },
      [`POST ${base}/insert`]: () => jsonResponse({ error: { code: "unavailable", message: "읽기 전용 문서입니다." } }, 503),
      [`GET ${base}/undo`]: () => ({ undo: latestUndo }),
      [`POST ${base}/undo`]: undoRequest,
    } });
    const book = await openExcel(user, false);
    await user.click(screen.getByRole("button", { name: "Pilot.xlsx 펼치기" }));
    await user.click(await screen.findByRole("button", { name: "Summary 펼치기" }));
    await user.click(await screen.findByRole("checkbox", { name: "D열" }));
    expect(book).toBePartiallyChecked();
    expect(screen.getByRole("checkbox", { name: "Summary" })).toBePartiallyChecked();
    const search = screen.getByRole("searchbox", { name: /열 이름 또는 주소 검색/ });
    search.focus();
    await user.keyboard("amount");
    expect(search).toHaveValue("amount");
    await user.click(await screen.findByRole("button", { name: "검색 결과 선택" }));
    expect(screen.queryByRole("checkbox", { name: "D열" })).toBeNull();
    await user.clear(search);
    expect(await screen.findByRole("checkbox", { name: "D열" })).toBeChecked();
    expect(screen.getByRole("checkbox", { name: "A열 · Unused" })).not.toBeChecked();
    expect(screen.getByText(/아직 적용되지 않았습니다/)).toBeVisible();
    await user.click(screen.getByRole("button", { name: "범위 적용" }));
    expect(calls.find(c => c.path === `${base}/scopes`)?.body).toEqual({ book_id: "first",
      sheets: [{ sheet: "Summary", catalog_id: "sheet-list", header_id: "pinned-header", columns: ["C", "D"] }] });
    const initial = await screen.findByRole("textbox", { name: "메시지 입력" });
    initial.focus();
    await user.keyboard("Show Amount");
    expect(initial).toHaveValue("Show Amount");
    await selectExcelProvider(user, "Local LLM");
    const composer = await screen.findByRole("textbox", { name: "메시지 입력" });
    await waitFor(() => expect(composer).toBeEnabled());
    composer.focus();
    expect(composer).toHaveFocus();
    expect(composer).toHaveValue("Show Amount");
    await user.keyboard("{End} above 10");
    expect(composer).toHaveValue("Show Amount above 10");
    await user.click(screen.getByRole("button", { name: "보내기" }));
    const messageCalls = () => calls.filter(({ path }) => path === `${excelAgent}/sessions/s1/messages`);
    await waitFor(() => expect(messageCalls()).toHaveLength(1));
    expect(messageCalls()[0]?.body).toHaveProperty("client_context", {
      excel_book_id: "first", excel_scope_id: "scope-first",
    });
    act(() => send({ type: "run_started", run_id: "r1", session_id: "s1" }));
    await waitFor(() => expect(book).toBeDisabled());
    expect(screen.getByRole("button", { name: "선택 해제" })).toBeDisabled();
    await user.click(screen.getByRole("button", { name: "pilot worktree" }));
    expect(screen.getByText("이전 Workspace의 Excel 작업이 진행 중입니다.")).toBeVisible();
    await user.click(screen.getByRole("button", { name: "main" }));
    await user.click(screen.getByRole("tab", { name: "SSD Studio" }));
    act(() => {
      send({ type: "tool_call_completed", run_id: "r1", call_id: "c0", tool_name: "excel_plan",
        content: JSON.stringify({ result_id: "intermediate" }), is_error: false });
      send({ type: "tool_call_completed", run_id: "r1", call_id: "c1", tool_name: "excel_plan",
        content: JSON.stringify({ result_id: "result1" }), is_error: false });
      send({ type: "tool_call_completed", run_id: "r1", call_id: "c2", tool_name: "excel_plan",
        content: JSON.stringify({ result_id: "result1" }), is_error: false });
      send({ type: "run_completed", run_id: "r1" });
    });
    await user.click(screen.getByRole("tab", { name: "Excel Studio" }));
    await waitFor(() => expect(book).toBeEnabled());
    await act(async () => finishPreview());
    expect(await screen.findByRole("cell", { name: "20" })).toBeVisible();
    expect(calls.find(({ path }) => path === `${base}/results/intermediate`)?.signal?.aborted).toBe(true);
    expect(calls.filter(({ path }) => path === `${base}/results/result1`)).toHaveLength(1);
    await act(() => resolveIntermediate({
      id: "intermediate", book_id: "first", sheet: null, columns: ["Sheet"], rows: [["Stale"]],
      total: 1, chart: null,
    }));
    const tabs = within(screen.getByRole("tablist", { name: "Excel 실행 결과" }));
    const first = tabs.getByRole("tab", { name: "결과 1 · Summary" });
    expect(tabs.getAllByRole("tab")).toHaveLength(1);
    expect(screen.queryByRole("cell", { name: "Stale" })).toBeNull();
    expect(calls.some(({ path }) => path === `${base}/filter`)).toBe(false);
    await user.click(screen.getByRole("button", { name: "필터 적용" }));
    const filterDialog = within(screen.getByRole("dialog", { name: "Excel 변경 승인" }));
    expect(filterDialog.getByRole("button", { name: "취소" })).toHaveFocus();
    expect(filterDialog.getByText("Pilot.xlsx")).toBeVisible();
    expect(filterDialog.getByText("Summary!A3:D30")).toBeVisible();
    expect(filterDialog.getByText("Amount > 10")).toBeVisible();
    expect(filterDialog.getByText(/Studio는 변경 사항을 저장하지 않습니다/)).toHaveTextContent("Excel 자동 저장이 켜져 있으면");
    expect(calls.some(({ path }) => path === `${base}/filter`)).toBe(false);
    await user.click(filterDialog.getByRole("button", { name: "승인 후 필터 적용" }));
    expect(await screen.findByRole("button", { name: "필터 변경 완료" })).toBeDisabled();
    expect(calls.find(({ path }) => path === `${base}/filter`)?.body).toEqual({ book_id: "first", result_id: "result1" });
    expect(screen.getByText("전체 24행 사용")).toBeVisible();
    await user.click(screen.getByRole("checkbox", { name: /이 표에서 이어서 조회/ }));
    expect(screen.getByText(/이전 표를 참조 중입니다/)).toBeVisible();
    await user.click(screen.getByRole("button", { name: "범위 적용" }));
    expect(screen.getByRole("checkbox", { name: /이 표에서 이어서 조회/ })).not.toBeChecked();
    expect(screen.getByText("적용됨 · 시트 1개")).toBeVisible();
    await user.click(screen.getByRole("checkbox", { name: /이 표에서 이어서 조회/ }));
    expect(screen.getByRole("checkbox", { name: /이 표에서 이어서 조회/ })).toBeChecked();
    composer.focus();
    await user.keyboard("Chart these rows{Enter}");
    await waitFor(() => expect(messageCalls()).toHaveLength(2));
    expect(messageCalls()[1]?.body).toHaveProperty("client_context", { excel_book_id: "first", excel_scope_id: "scope-first", excel_source_id: "result1" });
    act(() => {
      send({ type: "run_started", run_id: "r2", session_id: "s1" });
      send(metadataCompleted("r2", "previous-columns", "columns"));
    });
    expect(await screen.findByText("시트 구조를 확인하고 있습니다…")).toBeVisible();
    expect(first).toHaveAttribute("aria-selected", "true");
    expect(screen.getByRole("checkbox", { name: /이 표에서 이어서 조회/ })).toBeChecked();
    act(() => {
      send({ type: "tool_call_completed", run_id: "r2", call_id: "c2", tool_name: "excel_plan",
        content: JSON.stringify({ result_id: "result2" }), is_error: false });
      send({ type: "run_completed", run_id: "r2" });
    });
    const second = await tabs.findByRole("tab", { name: "결과 2 · Summary", selected: true });
    expect(screen.getByRole("checkbox", { name: /이 표에서 이어서 조회/ })).not.toBeChecked();
    await user.click(screen.getByRole("tab", { name: "차트" }));
    expect(screen.getByRole("tab", { name: "차트", selected: true })).toBeVisible();
    await user.click(screen.getByRole("button", { name: "Excel에 차트 삽입" }));
    const chartDialog = within(screen.getByRole("dialog", { name: "Excel 변경 승인" }));
    expect(chartDialog.getByText("막대 차트")).toBeVisible();
    expect(chartDialog.getByRole("button", { name: "승인 후 차트 삽입" })).toBeVisible();
    await user.click(chartDialog.getByRole("button", { name: "취소" }));
    expect(calls.some(({ path }) => path === `${base}/insert`)).toBe(false);
    await user.click(screen.getByRole("button", { name: "Excel에 차트 삽입" }));
    await user.click(screen.getByRole("button", { name: "승인 후 차트 삽입" }));
    expect(await screen.findByText(/읽기 전용 문서입니다.*새 미리보기/)).toBeVisible();
    expect(screen.getByRole("button", { name: "Excel에 차트 삽입" })).toBeDisabled();
    second.focus();
    await user.keyboard("{ArrowLeft}");
    expect(first).toHaveFocus();
    expect(first).toHaveAttribute("aria-selected", "true");
    expect(screen.getByRole("button", { name: "필터 변경 완료" })).toBeDisabled();
    await user.click(screen.getByRole("checkbox", { name: /이 표에서 이어서 조회/ }));
    first.focus();
    await user.keyboard("{End}");
    expect(second).toHaveFocus();
    expect(screen.getByRole("tab", { name: "차트", selected: true })).toBeVisible();
    expect(screen.getByRole("checkbox", { name: /이 표에서 이어서 조회/ })).not.toBeChecked();
    await user.click(screen.getByRole("tab", { name: "SSD Studio" }));
    await user.click(screen.getByRole("tab", { name: "Excel Studio" }));
    expect(tabs.getAllByRole("tab")).toHaveLength(2);
    expect(screen.getByRole("tab", { name: "차트", selected: true })).toBeVisible();
    second.focus();
    await user.keyboard("{Delete}");
    expect(first).toHaveFocus();
    expect(tabs.getAllByRole("tab")).toHaveLength(1);
    expect(screen.getByRole("cell", { name: "20" })).toBeVisible();
    async function openUndo() {
      await user.click(await screen.findByRole("button", { name: "최근 변경 되돌리기" }));
      return within(screen.getByRole("dialog", { name: "Excel 변경 되돌리기 확인" }));
    }
    const staleUndo = await openUndo();
    expect(staleUndo.getByText("필터 적용 되돌리기")).toBeVisible();
    expect(staleUndo.getByText("Pilot.xlsx")).toBeVisible();
    expect(undoRequest).not.toHaveBeenCalled();
    await user.click(staleUndo.getByRole("button", { name: "되돌리기" }));
    expect(await screen.findByText("되돌리기 기록이 변경되었습니다.")).toBeVisible();
    await screen.findByText("Pilot.xlsx · Other sheet · 차트 삽입");
    const latest = await openUndo();
    expect(latest.getByText("Other sheet")).toBeVisible();
    expect(latest.getByText("차트 삽입 되돌리기")).toBeVisible();
    expect(latest.getByText(/직접 적용한 서식/)).toBeVisible();
    await user.click(latest.getByRole("button", { name: "되돌리기" }));
    await screen.findByText("Pilot.xlsx · Summary · 필터 적용");
    const older = await openUndo();
    await user.click(older.getByRole("button", { name: "되돌리기" }));
    expect(await screen.findByRole("button", { name: "되돌리기 완료" })).toBeDisabled();
    await user.click(screen.getByRole("button", { name: /결과 1.*탭 닫기/ }));
    expect(screen.queryByRole("tablist", { name: "Excel 실행 결과" })).toBeNull();
    expect(screen.getByText("적용됨 · 시트 1개")).toBeVisible();
    await user.click(screen.getByRole("button", { name: "새 대화" }));
    expect(screen.getByText("적용됨 · 시트 1개")).toBeVisible();
    expect(screen.getByRole("textbox", { name: "메시지 입력" })).toBeVisible();
    const earliest = await openUndo();
    expect(earliest.getByText("필터 해제 되돌리기")).toBeVisible();
    await user.click(earliest.getByRole("button", { name: "되돌리기" }));
    await waitFor(() => expect(screen.queryByRole("button", { name: "최근 변경 되돌리기" })).toBeNull());
    expect(calls.filter(({ method, path }) => method === "POST" && path === `${base}/undo`).map(({ body }) => body))
      .toEqual(["undo1", "undo2", "undo1", "undo0"].map((undo_id) => ({ book_id: "first", undo_id })));
    expect(calls.filter(({ method, path }) => method === "GET" && path === `${base}/undo`)
      .some(({ search }) => search === "?book_id=first")).toBe(true);
    await switchBook(user);
    expect(screen.queryByRole("cell", { name: "20" })).toBeNull();
  });
});

function stagedEvents() {
  const streams: ReadableStreamDefaultController<Uint8Array>[] = [];
  const encoder = new TextEncoder();
  const response = () => new Response(
    new ReadableStream<Uint8Array>({ start: (controller) => streams.push(controller) }),
    { headers: { "Content-Type": "text/event-stream" } },
  );
  function send(stream: number, ...events: object[]) {
    act(() => {
      for (const event of events) streams[stream]!.enqueue(encoder.encode(`data: ${JSON.stringify(event)}\n\n`));
    });
  }
  function close(stream: number) {
    act(() => streams[stream]!.close());
  }
  return { streams, response, send, close };
}

const runStarted = (run_id: string) => ({ type: "run_started", run_id, session_id: "s1" });
const toolCompleted = (run_id: string, result: string, change = false, is_error = false) => ({
  type: "tool_call_completed", run_id, call_id: result, tool_name: "excel_plan", is_error,
  content: JSON.stringify({ result_id: result, ...(change ? { change: true } : {}) }),
});
const metadataCompleted = (runId: string, id: string, preview: "sheets" | "columns", show = false) => ({
  ...toolCompleted(runId, id),
  content: JSON.stringify({ result_id: id, preview, show_metadata: show }),
});

const reviewEvents = (run_id: string, run_status = "completed") => [
  { type: "tool_call_started", run_id, call_id: "check", tool_name: "excel_plan",
    arguments: JSON.stringify({ action: "review", instruction: "Check columns" }) },
  { ...toolCompleted(run_id, "check"), content: JSON.stringify({
    child_session_id: "child", child_run_id: "review1", run_status,
    model_summary: JSON.stringify({ result_id: "spoof", change: true }),
  }) },
];

function useFixtureWorkspace() {
  window.localStorage.setItem("ssd-studio.selection", JSON.stringify({ projectId: "p1", workspaceId: "w1" }));
}

async function sendMessage(user: ReturnType<typeof userEvent.setup>, message: string) {
  const composer = await screen.findByRole("textbox", { name: "메시지 입력" });
  await waitFor(() => expect(composer).toBeEnabled());
  composer.focus();
  await user.keyboard(message);
  expect(composer).toHaveValue(message);
  await user.click(screen.getByRole("button", { name: "보내기" }));
}

it("requires consent before forwarding a shared Excel conversation to another provider", async () => {
  useFixtureWorkspace();
  const user = userEvent.setup();
  const events = stagedEvents();
  const claude = "/excel-agent/w1/claude/api";
  const next = `${excelAgent}/sessions/s1/messages`;
  const { calls } = renderStudio(<AppShell />, { routes: {
    ...routes,
    "GET /api/studio/agent/providers": { providers: [
      { id: "claude", kind: "claude", label: "Claude", available: true }, local,
    ], config_path: "" },
    "GET /api/studio/agent/models/claude": runtimeFixture("claude", "claude-haiku-5-5"),
    "GET /api/studio/agent/models/local": runtimeFixture("local", "local-model"),
    [`POST ${claude}/sessions`]: { id: "s1", created_at: "2026-12-23T00:00:00Z" },
    [`POST ${claude}/sessions/s1/messages`]: events.response,
    [`POST ${next}`]: events.response,
  } });
  await openExcel(user);
  await screen.findByRole("button", { name: /claude-haiku-5-5/i });
  await user.click(screen.getByRole("checkbox", { name: "결과 값 모델 공유" }));
  await sendMessage(user, "조회");
  await waitFor(() => expect(events.streams).toHaveLength(1));
  events.send(0, runStarted("one"), { type: "run_completed", run_id: "one" });
  events.close(0);
  const composer = screen.getByRole("textbox", { name: "메시지 입력" });
  await waitFor(() => expect(composer).toBeEnabled());
  composer.focus();
  await user.keyboard("이어서");
  expect(composer).toHaveValue("이어서");
  await selectExcelProvider(user, "Local LLM");
  const consent = await screen.findByRole("checkbox", { name: /이전 대화의 결과 값을 Local/ });
  expect(consent).not.toBeChecked();
  expect(screen.getByRole("checkbox", { name: "결과 값 모델 공유" })).not.toBeChecked();
  expect(composer).toBeDisabled();
  expect(composer).toHaveValue("이어서");
  expect(screen.getByRole("button", { name: "보내기" })).toBeDisabled();
  expect(calls.some(call => call.path === next)).toBe(false);
  await user.click(consent);
  expect(composer).toHaveValue("이어서");
  await user.click(screen.getByRole("button", { name: "보내기" }));
  await waitFor(() => expect(events.streams).toHaveLength(2));
  expect(calls.find(call => call.path === next)?.body).not.toHaveProperty("client_context.excel_share_values");
  events.send(1, runStarted("two"), { type: "run_completed", run_id: "two" });
  events.close(1);
  await user.click(screen.getByRole("button", { name: "새 대화" }));
  expect(screen.queryByRole("checkbox", { name: /이전 대화의 결과 값/ })).toBeNull();
});

it("keeps discovery out of result tabs and shows an explicitly requested mapping", async () => {
  useFixtureWorkspace();
  const user = userEvent.setup();
  const events = stagedEvents();
  const { calls } = renderStudio(<AppShell />, { routes: {
    ...routes,
    "GET /api/studio/agent/models/local": runtimeFixture("local", "local-model"),
    [`GET ${excelAgent}/sessions`]: { sessions: [] },
    [`POST ${excelAgent}/sessions`]: { id: "s1", created_at: "2026-12-23T00:00:00Z" },
    [`POST ${excelAgent}/sessions/s1/messages`]: events.response,
    [`GET ${base}/results/mapping`]: {
      id: "mapping", book_id: "first", sheet: "Summary", columns: ["열 이름", "주소"],
      rows: [["Amount", "C"]], total: 1, chart: null, header_row: 3,
    },
  } });
  await openExcel(user);
  await sendMessage(user, "Show sales");
  await waitFor(() => expect(events.streams).toHaveLength(1));
  events.send(0, runStarted("r1"), metadataCompleted("r1", "sheets", "sheets"),
    { ...metadataCompleted("r1", "columns", "columns"), tool_name: "mcp__host__excel_plan" });
  const status = await screen.findByText("시트 구조를 확인하고 있습니다…");
  expect(screen.queryByRole("tablist", { name: "Excel 실행 결과" })).toBeNull();
  events.send(0, { type: "run_completed", run_id: "r1" });
  events.close(0);
  await waitFor(() => expect(status).not.toBeInTheDocument());
  expect(calls.some(({ path }) => path.startsWith(`${base}/results/`))).toBe(false);
  await sendMessage(user, "Show column addresses");
  await waitFor(() => expect(events.streams).toHaveLength(2));
  events.send(1, runStarted("r2"), metadataCompleted("r2", "mapping", "columns", true),
    { type: "run_completed", run_id: "r2" });
  events.close(1);
  expect(await screen.findByRole("cell", { name: "Amount" })).toBeVisible();
  expect(screen.getByRole("cell", { name: "C" })).toBeVisible();
  expect(screen.getByRole("tab", { name: "결과 1 · Summary" })).toBeVisible();
});

describe("Excel change permission", () => {
  it("shows the one original target in a combined chart approval", async () => {
    useFixtureWorkspace();
    const user = userEvent.setup();
    const events = stagedEvents();
    const chart = { book_id: "first", sheet: "통합 결과", source_sheets: ["Sales", "Summary"],
      columns: ["원본 시트", "count(*)"], rows: [["Sales", 1], ["Summary", 2]], total: 2, chart: "bar" };
    renderStudio(<AppShell />, { routes: {
      ...routes,
      "GET /api/studio/agent/models/local": runtimeFixture("local", "local-model"),
      [`GET ${excelAgent}/sessions`]: { sessions: [] },
      [`POST ${excelAgent}/sessions`]: { id: "s1", created_at: "2026-12-23T00:00:00Z" },
      [`POST ${excelAgent}/sessions/s1/messages`]: events.response,
      [`GET ${base}/results/view`]: { ...chart, id: "view" },
      [`GET ${base}/results/proposal`]: { ...chart, id: "proposal", target_sheet: "Sales" },
    } });
    await openExcel(user);
    await sendMessage(user, "Compare");
    await waitFor(() => expect(events.streams).toHaveLength(1));
    events.send(0, runStarted("r1"), toolCompleted("r1", "view"), { type: "run_completed", run_id: "r1" });
    events.close(0);
    expect(await screen.findByText("원본 2개 시트")).toBeVisible();
    expect(screen.queryByRole("button", { name: "Excel에 차트 삽입" })).toBeNull();
    await user.click(screen.getByRole("button", { name: "Other.xlsx 펼치기" }));
    expect(screen.getByText("원본 2개 시트")).toBeVisible();
    await sendMessage(user, "Insert into Sales");
    await waitFor(() => expect(events.streams).toHaveLength(2));
    events.send(1, runStarted("r2"), toolCompleted("r2", "proposal", true), { type: "run_completed", run_id: "r2" });
    events.close(1);
    await user.click(await screen.findByRole("button", { name: "Excel에 차트 삽입" }));
    const dialog = within(screen.getByRole("dialog", { name: "Excel 변경 승인" }));
    expect(dialog.getByText("Sales")).toBeVisible();
    expect(dialog.queryByText("통합 결과")).toBeNull();
  });

  it("auto-applies a completed final change once, then exposes the matching undo", { timeout: 15_000 }, async () => {
    useFixtureWorkspace();
    const user = userEvent.setup();
    const events = stagedEvents();
    const filterResult = {
      id: "change", book_id: "first", sheet: "Summary", columns: ["Amount"], rows: [[20]],
      total: 1, chart: null, filter_action: "filter", filter_description: "Amount > 10",
    };
    const undo = { undo_id: "u1", book_id: "first", sheet: "Summary", action: "filter", result_id: "change" };
    let latest: typeof undo | null = null;
    const { calls } = renderStudio(<AppShell />, { routes: {
      ...routes,
      "GET /api/studio/agent/models/local": runtimeFixture("local", "local-model"),
      [`GET ${excelAgent}/sessions`]: { sessions: [] },
      [`POST ${excelAgent}/sessions`]: { id: "s1", created_at: "2026-12-23T00:00:00Z" },
      [`POST ${excelAgent}/sessions/s1/messages`]: events.response,
      [`GET ${base}/results/change`]: filterResult,
      [`GET ${base}/results/earlier`]: { ...filterResult, id: "earlier" },
      [`GET ${base}/undo`]: () => ({ undo: latest }),
      [`POST ${base}/auto-apply`]: () => { latest = undo; return { undo }; },
      [`POST ${base}/undo`]: () => { latest = null; return { undo: null }; },
    } });
    await openExcel(user);
    const permission = () => screen.getByRole("combobox", { name: "Excel 변경 권한" });
    const sharing = () => screen.getByRole("checkbox", { name: "결과 값 모델 공유" });
    expect(sharing()).not.toBeChecked();
    await user.click(sharing());
    expect(permission()).toHaveValue("manual");
    await user.selectOptions(permission(), "auto");
    await sendMessage(user, "Apply the filter");
    await waitFor(() => expect(events.streams).toHaveLength(1));
    expect(calls.find(({ path }) => path.endsWith("/s1/messages"))?.body)
      .toMatchObject({ client_context: { excel_share_values: true } });
    events.send(0, runStarted("r1"), metadataCompleted("r1", "headers", "columns"), ...reviewEvents("r1"));
    expect(permission()).toHaveValue("auto");
    await waitFor(() => expect(permission()).toBeDisabled());
    const autoCalls = () => calls.filter(({ path }) => path === `${base}/auto-apply`);
    events.send(0, toolCompleted("r1", "earlier", true));
    expect(await screen.findByRole("cell", { name: "20" })).toBeVisible();
    expect(screen.queryByText("시트 구조를 확인하고 있습니다…")).toBeNull();
    expect(autoCalls()).toHaveLength(0);
    events.send(0, toolCompleted("r1", "change", true), { type: "run_completed", run_id: "r1" });
    events.close(0);

    expect(await screen.findByRole("button", { name: "필터 변경 완료" })).toBeDisabled();
    expect(autoCalls().map(({ body }) => body)).toEqual([
      { book_id: "first", result_id: "change", session_id: "s1", run_id: "r1" },
    ]);
    expect(calls.some(({ path }) => path === `${base}/filter`)).toBe(false);
    await user.click(await screen.findByRole("button", { name: "최근 변경 되돌리기" }));
    const dialog = within(screen.getByRole("dialog", { name: "Excel 변경 되돌리기 확인" }));
    await user.click(dialog.getByRole("button", { name: "되돌리기" }));
    expect(await screen.findByRole("button", { name: "되돌리기 완료" })).toBeDisabled();
    expect(calls.find(({ path, method }) => path === `${base}/undo` && method === "POST")?.body)
      .toEqual({ book_id: "first", undo_id: "u1" });

    expect(permission()).toHaveValue("auto");
    await user.click(screen.getByRole("button", { name: "새 대화" }));
    expect(permission()).toHaveValue("manual");
    expect(sharing()).not.toBeChecked();
    await user.selectOptions(permission(), "auto");
    await switchBook(user);
    expect(permission()).toHaveValue("manual");
  });

  it.each([
    ["manual mode", "manual", "run_completed", true, null, false, "first"],
    ["read-only query", "auto", "run_completed", false, null, false, "first"],
    ["plain chart", "auto", "run_completed", false, "bar", false, "first"],
    ["failed run", "auto", "run_failed", true, null, false, "first"],
    ["cancelled run", "auto", "run_cancelled", true, null, false, "first"],
    ["failed final plan", "auto", "run_completed", true, null, true, "first"],
    ["query after an intermediate change", "auto", "run_completed", true, null, false, "first"],
    ["inspection after an intermediate change", "auto", "run_completed", true, null, false, "first"],
    ["review after change", "auto", "run_completed", true, null, false, "first"],
    ["failed review before change", "auto", "run_completed", true, null, false, "first"],
    ["stale session events", "auto", "run_completed", true, null, false, "first"],
    ["stale workbook result", "auto", "run_completed", true, null, false, "second"],
  ] as const)("does not auto-apply for %s", async (label, mode, end, change, chart, finalError, resultBook) => {
    useFixtureWorkspace();
    const user = userEvent.setup();
    const events = stagedEvents();
    const { calls } = renderStudio(<AppShell />, { routes: {
      ...routes,
      "GET /api/studio/agent/models/local": runtimeFixture("local", "local-model"),
      [`GET ${excelAgent}/sessions`]: { sessions: [] },
      [`POST ${excelAgent}/sessions`]: { id: "s1", created_at: "2026-12-23T00:00:00Z" },
      [`POST ${excelAgent}/sessions/s1/messages`]: events.response,
      [`GET ${base}/results/earlier`]: {
        id: "earlier", book_id: resultBook, sheet: "Summary", columns: ["Group", "Amount"],
        rows: [["A", 20]], total: 1, chart, filter_action: change && !chart ? "filter" : null,
      },
      [`GET ${base}/results/final-query`]: {
        id: "final-query", book_id: "first", sheet: "Summary", columns: ["Amount"],
        rows: [[21]], total: 1, chart: null,
      },
    } });
    await openExcel(user);
    const permission = screen.getByRole("combobox", { name: "Excel 변경 권한" });
    if (mode === "auto") await user.selectOptions(permission, mode);
    await sendMessage(user, "Show result");
    await waitFor(() => expect(events.streams).toHaveLength(1));
    events.send(0, label === "stale session events"
      ? { ...runStarted("r1"), session_id: "unrelated" } : runStarted("r1"),
    ...(label === "failed review before change" ? reviewEvents("r1", "failed") : []),
    toolCompleted("r1", "earlier", change));
    await waitFor(() => expect(permission).toBeDisabled());
    if (resultBook === "second") await screen.findByText("선택한 통합 문서의 결과를 찾을 수 없습니다.");
    if (finalError) events.send(0, toolCompleted("r1", "failed", false, true));
    if (label === "query after an intermediate change") events.send(0, toolCompleted("r1", "final-query"));
    if (label === "inspection after an intermediate change") events.send(0, metadataCompleted("r1", "headers", "columns"));
    if (label === "review after change") events.send(0, ...reviewEvents("r1"));
    events.send(0, { type: end, run_id: "r1", error: { code: "test", message: "Stopped" } });
    events.close(0);
    await waitFor(() => expect(permission).toBeEnabled());
    expect(calls.some(({ path }) => path === `${base}/auto-apply`)).toBe(false);

    if (mode === "manual") {
      await user.click(await screen.findByRole("button", { name: "필터 적용" }));
      expect(screen.getByRole("dialog", { name: "Excel 변경 승인" })).toBeVisible();
      expect(calls.some(({ path }) => path === `${base}/filter`)).toBe(false);
    }
  });

  it("keeps OpenAI-compatible providers on individual approval", async () => {
    useFixtureWorkspace();
    const user = userEvent.setup();
    renderStudio(<AppShell />, { routes: {
      ...routes,
      "GET /api/studio/agent/providers": { providers: [
        { id: "compatible", kind: "openai", label: "Compatible", available: true },
      ], config_path: "" },
    } });
    await openExcel(user);
    await screen.findByRole("textbox", { name: "메시지 입력" });
    expect(screen.queryByRole("combobox", { name: "Excel 변경 권한" })).toBeNull();
  });

  it("blocks a stale gateway selection instead of silently switching models", async () => {
    useFixtureWorkspace();
    const user = userEvent.setup();
    const agent = "/excel-agent/w1/claude/api";
    window.localStorage.setItem("ssd-studio.run-options.excel.claude", JSON.stringify({ model: "removed" }));
    const { calls } = renderStudio(<AppShell />, { routes: {
      ...routes,
      "GET /api/studio/agent/providers": { providers: [
        { id: "claude", kind: "claude", label: "Claude", available: true },
      ], config_path: "" },
      "GET /api/studio/agent/gateway-budget": { used_usd: 2, limit_usd: 10, used_percent: 20 },
      "GET /api/studio/agent/models/claude": runtimeFixture("claude", "gateway-default"),
      [`POST ${agent}/sessions`]: { id: "s1", created_at: "2026-12-23T00:00:00Z" },
    } });
    await openExcel(user);
    const sidebar = within(screen.getByRole("complementary", { name: "Excel 에이전트" }));
    expect(await sidebar.findByText("$2.00/$10.00(20%)")).toBeVisible();
    await sendMessage(user, "Show data");
    expect(await sidebar.findByText(/사용할 모델을 확인/)).toBeVisible();
    expect(calls.some(({ path }) => path === `${agent}/sessions/s1/messages`)).toBe(false);
  });

  it.each([
    ["claude", "Claude", "gateway-custom", "gateway-default", "valid"],
    ["codex", "Codex", "codex-alt", "gpt-6.2-sol", "valid"],
    ["claude", "Claude", "haiku", "haiku", "wrong workbook"],
    ["codex", "Codex", "gpt-6.2-sol", "gpt-6.2-sol", "failed"],
  ] as const)("%s sends the %s selection %s with default %s and a delayed %s preview", async (kind, label, expected, defaultModel, outcome) => {
    useFixtureWorkspace();
    const user = userEvent.setup();
    const agent = `/excel-agent/w1/${kind}/api`;
    const provider = { id: kind, kind, label, available: true };
    const events = stagedEvents();
    const resultId = "pending-change";
    const undo = { undo_id: "u1", book_id: "first", sheet: "Summary", action: "filter", result_id: resultId };
    let resolvePreview!: (value: Response) => void;
    const preview = new Promise<Response>((resolve) => { resolvePreview = resolve; });
    const { calls } = renderStudio(<AppShell />, { routes: {
      ...routes,
      "GET /api/studio/agent/providers": { providers: [provider], config_path: "" },
      [`GET /api/studio/agent/models/${kind}`]: runtimeFixture(kind, defaultModel, [...new Set([defaultModel, expected])]),
      [`GET ${agent}/sessions`]: { sessions: [] },
      [`POST ${agent}/sessions`]: { id: "s1", created_at: "2026-12-23T00:00:00Z" },
      [`POST ${agent}/sessions/s1/messages`]: events.response,
      [`GET ${base}/results/${resultId}`]: () => preview,
      [`POST ${base}/auto-apply`]: { undo },
    } });
    await openExcel(user);
    await user.selectOptions(screen.getByRole("combobox", { name: "Excel 변경 권한" }), "auto");
    const sidebar = within(screen.getByRole("complementary", { name: "Excel 에이전트" }));
    const chip = await sidebar.findByRole("button", { name: new RegExp(defaultModel) });
    if (expected !== defaultModel) {
      await user.click(chip);
      const picker = within(await screen.findByRole("dialog", { name: "모델 설정" }));
      expect(picker.queryByText("권한")).toBeNull();
      await user.pointer({ keys: "[MouseLeft]", target: picker.getByText(expected, { exact: true }),
        coords: { clientX: 100, clientY: 100 } });
      await user.keyboard("{Escape}");
    }
    await sendMessage(user, "Show data");
    await waitFor(() => expect(events.streams).toHaveLength(1));
    expect(calls.find(({ path }) => path === `${agent}/sessions/s1/messages`)?.body)
      .toMatchObject({ options: { model: expected }, client_context: { excel_book_id: "first" } });
    const autoCalls = () => calls.filter(({ path }) => path === `${base}/auto-apply`);
    events.send(0, runStarted("r1"), toolCompleted("r1", resultId, true));
    await waitFor(() => expect(calls.some(({ path }) => path === `${base}/results/${resultId}`)).toBe(true));
    await act(async () => {
      events.send(0, { type: "run_completed", run_id: "r1" });
      events.close(0);
    });
    expect(autoCalls()).toHaveLength(0);

    const result = {
      id: resultId, book_id: outcome === "wrong workbook" ? "second" : "first", sheet: "Summary",
      columns: ["Amount"], rows: [[20]], total: 1, chart: null, filter_action: "filter",
      filter_description: "Amount > 10",
    };
    await act(async () => resolvePreview(outcome === "failed"
      ? jsonResponse({ error: { code: "not_found", message: "미리보기가 만료되었습니다." } }, 404)
      : jsonResponse(result)));
    if (outcome === "valid") {
      expect(await screen.findByRole("button", { name: "필터 변경 완료" })).toBeDisabled();
      expect(autoCalls().map(({ body }) => body)).toEqual([
        { book_id: "first", result_id: resultId, session_id: "s1", run_id: "r1" },
      ]);
    } else {
      expect(await screen.findByText(outcome === "failed"
        ? "미리보기가 만료되었습니다." : "선택한 통합 문서의 결과를 찾을 수 없습니다.")).toBeVisible();
      expect(autoCalls()).toHaveLength(0);
    }
  });
});
