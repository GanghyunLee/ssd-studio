import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import type { DbFavorite } from "../../api/studio";
import { jsonResponse, renderStudio } from "../../test/harness";
import { DbLibrary } from "./DbLibrary";

const path = "/api/studio/db/sources/sales/favorites";
const sql = "SELECT * FROM orders WHERE id = :serial";
const first = { id: "1", name: "원본", folder: "주문", sql: "select 1" };
const props = { active: true, locked: false, sourceId: "sales", sql, history: [], onClearHistory: vi.fn() };

describe("SQL 이력과 즐겨찾기", () => {
  it("searches and opens history without calling the database, and asks before clearing", async () => {
    const user = userEvent.setup();
    const onOpen = vi.fn();
    const history = [{ at: 2, sql, success: true, rows: 3 }, { at: 1, sql: "select 1", success: false }];
    const { calls } = renderStudio(<DbLibrary {...props} history={history} onOpen={onOpen} />, { routes: {} });
    const button = screen.getByRole("button", { name: "SQL 이력" });
    await user.click(button);
    expect(screen.getByText("실패")).toBeVisible();
    await user.type(screen.getByLabelText("SQL 검색"), "ORDERS");
    expect(screen.queryByText("실패")).toBeNull();
    expect(screen.getByText("성공 · 3행")).toBeVisible();
    await user.click(screen.getByRole("button", { name: "새 탭에서 열기" }));
    expect(onOpen).toHaveBeenCalledWith(sql);
    await user.click(button);
    await user.click(screen.getByRole("button", { name: "이력 지우기" }));
    expect(props.onClearHistory).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "전체 지우기" }));
    expect(props.onClearHistory).toHaveBeenCalledOnce();
    expect(calls.filter((call) => call.path.includes("/db/"))).toHaveLength(0);
  });

  it("saves the SQL template, filters folders and opens it for review", async () => {
    const user = userEvent.setup();
    const onOpen = vi.fn();
    const items: DbFavorite[] = [first];
    const { calls } = renderStudio(<DbLibrary {...props} onOpen={onOpen} />, { routes: {
      [`GET ${path}`]: () => items,
      [`POST ${path}`]: ({ body }: { body: Omit<DbFavorite, "id"> }) => {
        const created = { ...body, id: "2" };
        items.push(created);
        return created;
      },
    } });
    await user.click(screen.getByRole("button", { name: "즐겨찾기" }));
    await user.click(await screen.findByRole("button", { name: "현재 SQL 추가" }));
    expect(screen.getByLabelText("저장할 SQL")).toHaveValue(sql);
    await user.type(screen.getByLabelText("이름"), "제품");
    await user.type(screen.getByLabelText("폴더"), "QA");
    await user.click(screen.getByRole("button", { name: "저장" }));
    await screen.findByText(sql);
    expect(items[1]).toEqual({ id: "2", name: "제품", folder: "QA", sql });
    await user.selectOptions(screen.getByLabelText("폴더 선택"), "QA");
    expect(screen.queryByText(first.sql)).toBeNull();
    await user.type(screen.getByLabelText("SQL 검색"), "제품");
    await user.click(screen.getByRole("button", { name: "새 탭에서 열기" }));
    expect(onOpen).toHaveBeenCalledWith(sql);
    expect(calls.every((call) => !call.path.includes("/db/") || call.path === path)).toBe(true);
  });

  it("preserves edits after conflicts, updates saved SQL and confirms deletion", async () => {
    const user = userEvent.setup();
    let items = [first];
    renderStudio(<DbLibrary {...props} onOpen={vi.fn()} />, { routes: {
      [`GET ${path}`]: () => items,
      [`PUT ${path}/1`]: ({ body }: { body: Omit<DbFavorite, "id"> }) => {
        if (body.name === first.name) return jsonResponse({ error: { code: "conflict", message: "중복" } }, 409);
        items = [{ ...body, id: first.id }];
        return items[0];
      },
      [`DELETE ${path}/1`]: () => { items = []; return jsonResponse(undefined, 204); },
    } });
    await user.click(screen.getByRole("button", { name: "즐겨찾기" }));
    await user.click(await screen.findByRole("button", { name: "원본 편집" }));
    const editor = screen.getByLabelText("저장할 SQL");
    await user.type(editor, "2");
    await user.click(screen.getByRole("button", { name: "저장" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("중복");
    expect(editor).toHaveValue("select 12");
    await user.type(screen.getByLabelText("이름"), "2");
    await user.click(screen.getByRole("button", { name: "저장" }));
    await user.click(await screen.findByRole("button", { name: "원본2 삭제" }));
    expect(items[0]?.sql).toBe("select 12");
    await user.click(within(screen.getByRole("dialog")).getByRole("button", { name: "삭제" }));
    expect(await screen.findByText(/저장한 즐겨찾기가 없습니다/)).toBeVisible();
  });
});
