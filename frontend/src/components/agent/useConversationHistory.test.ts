import { act, renderHook } from "@testing-library/react";
import { expect, it } from "vitest";
import { useConversationHistory } from "./useConversationHistory";

it("keeps duplicate session IDs scoped and rejects lists older than a deletion", () => {
  const sessions = { "w/a": "id", "w/a/second": "id", "w/ab": "id", "p:w/a/first": "id" };
  const { result } = renderHook(() => useConversationHistory(sessions));
  expect(result.current.conversationInScope("w", "id")).toBe("w/a");
  expect(result.current.conversationInScope("p:w", "id")).toBe("p:w/a/first");
  const stale = result.current.beginHistoryLoad("w");
  const other = result.current.beginHistoryLoad("p:w");
  const list = [{ id: "id", title: "Title", created_at: "", updated_at: "", message_count: 1 }];
  act(() => {
    result.current.removeHistory("w", "id");
    stale(list);
    other(list);
  });
  expect(result.current.histories["w"]?.titles.has("id")).toBe(false);
  expect(result.current.savedTitle("p:w/a/first")).toBe("Title");
});
