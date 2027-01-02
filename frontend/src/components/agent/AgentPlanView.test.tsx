import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { AgentPlanView } from "./AgentPlanView";

it("keeps the plan open when Escape cancels IME composition", () => {
  const onClose = vi.fn();
  render(<AgentPlanView ref={null} hidden={false} theme="dark" onClose={onClose} preview={{
    target: { source: "call", title: "계획", markdown: "검증", status: "success", sessionId: null, callId: null },
    openedBy: null,
  }} />);
  const body = screen.getByRole("region", { name: "계획 본문" });
  fireEvent.keyDown(body, { key: "Escape", isComposing: true });
  fireEvent.keyDown(body, { key: "Escape", isComposing: false, keyCode: 229 });
  expect(onClose).not.toHaveBeenCalled();
  fireEvent.keyDown(body, { key: "Escape" });
  expect(onClose).toHaveBeenCalledOnce();
});
