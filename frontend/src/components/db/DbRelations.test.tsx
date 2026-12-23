import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it } from "vitest";
import { renderStudio } from "../../test/harness";
import { DbRelations } from "./DbRelations";

it("loads only on demand and shows both directions for the selected table", async () => {
  const user = userEvent.setup();
  const path = "/api/studio/db/relations";
  const { calls } = renderStudio(<DbRelations sourceId="s1" table="orders" locked={false} />, {
    routes: {
      [`POST ${path}`]: {
        relations: [
          { table: "orders", column: "buyer", referenced_table: "customers", referenced_column: "id" },
          { table: "items", column: "order_id", referenced_table: "orders", referenced_column: "id" },
          { table: "unrelated", column: "k", referenced_table: "other", referenced_column: "id" },
        ],
        truncated: true,
      },
    },
  });
  expect(calls.some((c) => c.path === path)).toBe(false);
  await user.click(screen.getByRole("button", { name: "관계도 보기" }));
  expect(await screen.findByText("customers")).toBeVisible();
  expect(screen.getByText("items")).toBeVisible();
  expect(screen.queryByText("unrelated")).toBeNull();
  expect(screen.getByRole("img", { name: "참조함" })).toBeVisible();
  expect(screen.getByRole("img", { name: "참조됨" })).toBeVisible();
  expect(screen.getByText(/일부 관계/)).toBeVisible();
  expect(calls.find((c) => c.path === path)?.body).toEqual({ source_id: "s1" });
});
