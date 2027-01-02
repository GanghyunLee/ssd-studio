import { fireEvent, render, screen, within } from "@testing-library/react";
import { useState } from "react";
import { describe, expect, it } from "vitest";
import { TeamMenu } from "./TeamMenu";

describe("TeamMenu", () => {
  it("replaces the selected workflow while preserving the editable request", () => {
    function Composer() {
      const [value, onChange] = useState("기존 요청");
      return <>
        <textarea aria-label="작성창" value={value} onChange={(event) => onChange(event.target.value)} />
        <TeamMenu planOnly={false} disabled={false} draft={{ value, onChange }} />
      </>;
    }
    render(<Composer />);
    fireEvent.click(screen.getByRole("button", { name: "팀" }));
    const menu = screen.getByRole("dialog");
    expect(within(menu).getByRole("button", { name: "조사 → 계획" })).toBeDefined();
    expect(within(menu).getByRole("button", { name: "구현 → 독립 리뷰 → 수정" })).toBeDefined();
    fireEvent.click(within(menu).getByRole("button", { name: "조사 → 계획 → 구현" }));

    const input = screen.getByRole<HTMLTextAreaElement>("textbox", { name: "작성창" });
    expect(input.value).toMatch(/^@team .*구현하고 검증.*\n\n기존 요청$/);
    fireEvent.click(screen.getByRole("button", { name: "팀" }));
    fireEvent.click(screen.getByRole("button", { name: "병렬 조사" }));
    expect(input.value).toMatch(/^@team .*독립적으로.*\n\n기존 요청$/);
    expect(input.value).not.toContain("구현");
    expect(screen.queryByRole("dialog")).toBeNull();
    fireEvent.change(input, { target: { value: "편집한 요청" } });
    expect(input.value).toBe("편집한 요청");
  });

  it("offers only a read-only Local plan in plan mode", () => {
    let value = "";
    render(<TeamMenu planOnly disabled={false}
      draft={{ value, onChange: (next) => { value = next; } }} />);
    fireEvent.click(screen.getByRole("button", { name: "팀" }));
    const menu = screen.getByRole("dialog");
    expect(within(menu).queryByRole("button", { name: "조사 → 계획 → 구현" })).toBeNull();
    expect(within(menu).queryByRole("button", { name: "구현 → 독립 리뷰 → 수정" })).toBeNull();
    fireEvent.click(within(menu).getByRole("button", { name: "조사 → 계획" }));
    expect(value).toMatch(/^@team /);
    expect(value).toContain("계획까지만");
  });
});
