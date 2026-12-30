import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { StudioDraftProvider, useStudioDraft } from "./StudioAgentPanel";

it("updates only the composer and keeps its text across provider switches within one scope", () => {
  const Results = vi.fn(() => <table />);
  function Composer() {
    const draft = useStudioDraft()!;
    return <input value={draft.value} onChange={(event) => draft.onChange(event.target.value)} />;
  }
  const panel = (scope: string, provider: string) => (
    <StudioDraftProvider scope={scope}>
      <Results />
      <Composer key={provider} />
    </StudioDraftProvider>
  );
  const { rerender } = render(panel("one", "a"));
  Results.mockClear();
  fireEvent.change(screen.getByRole("textbox"), { target: { value: "hello" } });
  expect(Results).not.toHaveBeenCalled();
  rerender(panel("one", "b"));
  expect(screen.getByRole("textbox")).toHaveValue("hello");
  rerender(panel("two", "b"));
  expect(screen.getByRole("textbox")).toHaveValue("");
});
