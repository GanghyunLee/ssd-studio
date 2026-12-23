import { act, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { describe, expect, it, vi } from "vitest";
import { renderStudio } from "../../test/harness";
import { DbSchemaPanel } from "./DbSchemaPanel";

const schema = "/api/studio/db/schema";
const list = { engine: "mysql", tables: ["orders", "invoices"], columns: [], truncated: false };
const fields = { ...list, tables: [], columns: [{ name: "Order ID", type: "INT" }, { name: "qty", type: "INT" }] };
const search = () => screen.getByRole("searchbox", { name: "테이블 검색" });
const picker = () => screen.findByRole("combobox", { name: "테이블" });

function Harness({ onPreview }: { onPreview: (table: string) => void }) {
  const [source, setSource] = useState("s1");
  const [locked, setLocked] = useState(false);
  return <>
    <button onClick={() => setSource("s2")}>소스 변경</button>
    <button onClick={() => setLocked(true)}>잠금</button>
    <DbSchemaPanel sourceId={source} locked={locked} onPreview={onPreview} />
  </>;
}

describe("DB schema browser", () => {
  it("searches on the server with literal input and restores the default list when cleared", async () => {
    const user = userEvent.setup();
    const { calls } = renderStudio(<Harness onPreview={vi.fn()} />, { routes: {
      [`POST ${schema}`]: ({ body }: { body: { search?: string; table?: string } }) => {
        if (body.table) return fields;
        if (!body.search) return list;
        return body.search === "Sa%_" ? { ...list, tables: ["SA%_2026"], truncated: true } : { ...list, tables: [] };
      },
    } });
    await user.type(search(), "Sa%_");
    expect(screen.getByRole("status")).toHaveTextContent("테이블 검색 중");
    await user.selectOptions(await picker(), "SA%_2026");
    expect(await screen.findByText(/1,000개만/)).toBeVisible();
    expect(await screen.findByRole("table", { name: "SA%_2026 열" })).toBeVisible();
    expect(screen.getByRole("button", { name: "관계도 보기" })).toBeEnabled();
    await user.type(search(), "x");
    expect(screen.queryByRole("table")).toBeNull();
    expect(screen.queryByRole("button", { name: "관계도 보기" })).toBeNull();
    expect(screen.queryByRole("button", { name: "50행 미리보기" })).toBeNull();
    expect(await screen.findByText("검색 결과가 없습니다.")).toBeVisible();
    await user.clear(search());
    expect(await screen.findByRole("option", { name: "orders" })).toBeVisible();
    expect(await picker()).toHaveValue("");
    expect(calls.filter(({ path }) => path === schema).map(({ body }) => body)).toEqual([
      { source_id: "s1", search: "Sa%_" }, { source_id: "s1", table: "SA%_2026" },
      { source_id: "s1", search: "Sa%_x" }, { source_id: "s1" },
    ]);
  });

  it("discards late results after a new search or a source switch", async () => {
    const user = userEvent.setup();
    let release!: () => void;
    const delayed = new Promise<void>((resolve) => { release = resolve; });
    const { calls } = renderStudio(<Harness onPreview={vi.fn()} />, { routes: {
      [`POST ${schema}`]: async ({ body }: { body: { search?: string; source_id: string } }) => {
        if (body.search === "or") return list;
        if (body.source_id === "s2") return { ...list, tables: ["current"] };
        await delayed;
        return { ...list, tables: ["obsolete"] };
      },
    } });
    const requests = () => calls.filter(({ path }) => path === schema);
    await user.type(search(), "o");
    await waitFor(() => expect(requests()).toHaveLength(1));
    await user.type(search(), "r");
    expect(requests()[0]?.signal?.aborted).toBe(true);
    await user.selectOptions(await picker(), "orders");
    await user.click(screen.getByText("소스 변경"));
    expect(requests()[2]?.signal?.aborted).toBe(true);
    expect(search()).toHaveValue("");
    await user.click(screen.getByRole("button", { name: "테이블 불러오기" }));
    await act(async () => release());
    expect(await screen.findByRole("option", { name: "current" })).toBeVisible();
    expect(screen.queryByRole("option", { name: "obsolete" })).toBeNull();
    expect(screen.queryByRole("button", { name: "관계도 보기" })).toBeNull();
  });

  it("keeps columns and relations on the latest selection when earlier columns arrive late", async () => {
    const user = userEvent.setup();
    let release!: () => void;
    const delayed = new Promise<void>((resolve) => { release = resolve; });
    renderStudio(<Harness onPreview={vi.fn()} />, { routes: {
      [`POST ${schema}`]: async ({ body }: { body: { table?: string } }) => {
        if (!body.table) return list;
        if (body.table === "orders") await delayed;
        return { ...fields, columns: [{ name: `${body.table}_id`, type: "INT" }] };
      },
      "POST /api/studio/db/relations": {
        relations: [
          { table: "orders", column: "user_id", referenced_table: "users", referenced_column: "id" },
          { table: "invoices", column: "account_id", referenced_table: "accounts", referenced_column: "id" },
        ],
        truncated: false,
      },
    } });
    await user.click(screen.getByRole("button", { name: "테이블 불러오기" }));
    await user.selectOptions(await picker(), "orders");
    await user.selectOptions(await picker(), "invoices");
    expect(await screen.findByText("invoices_id")).toBeVisible();
    await act(async () => release());
    expect(screen.queryByText("orders_id")).toBeNull();
    await user.click(screen.getByRole("button", { name: "관계도 보기" }));
    expect(await screen.findByRole("list", { name: "invoices 외래 키" })).toHaveTextContent("accounts");
    expect(screen.queryByText("users")).toBeNull();
  });

  it("copies raw column names, reports clipboard failures and previews only the selected table", async () => {
    const user = userEvent.setup();
    const preview = vi.fn();
    renderStudio(<Harness onPreview={preview} />, { routes: {
      [`POST ${schema}`]: ({ body }: { body: { table?: string } }) => body.table ? fields : list,
    } });
    await user.click(screen.getByRole("button", { name: "테이블 불러오기" }));
    await user.selectOptions(await picker(), "invoices");
    await user.click(await screen.findByRole("button", { name: "Order ID 열 이름 복사" }));
    expect(await navigator.clipboard.readText()).toBe("Order ID");
    expect(await screen.findByText("열 이름을 복사했습니다.")).toBeVisible();
    const write = vi.spyOn(navigator.clipboard, "writeText").mockRejectedValueOnce(new Error("Denied"));
    try {
      await user.click(screen.getByRole("button", { name: "qty 열 이름 복사" }));
      expect(write).toHaveBeenCalledWith("qty");
      expect(await screen.findByRole("alert")).toHaveTextContent("복사하지 못했습니다");
    } finally {
      write.mockRestore();
    }
    const button = screen.getByRole("button", { name: "50행 미리보기" });
    await user.click(button);
    expect(preview).toHaveBeenCalledWith("invoices");
    await user.click(screen.getByText("잠금"));
    expect(button).toBeDisabled();
    expect(search()).toBeDisabled();
    expect(await picker()).toBeDisabled();
  });
});
