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
    const task = "기존 요청\n\n로그인 흐름 확인\n관련 파일 목록";
    fireEvent.change(input, { target: {
      value: input.value.replace("계획에 따라 구현하고 검증해 주세요.", "즉시 구현해 주세요.")
        .replace("기존 요청", task),
    } });
    expect(input.value).toContain("즉시 구현");
    fireEvent.click(screen.getByRole("button", { name: "팀" }));
    fireEvent.click(screen.getByRole("button", { name: "병렬 조사" }));
    expect(input.value).toMatch(/^@team \[병렬 조사 · .*독립적으로/);
    expect(input.value.slice(input.value.indexOf("\n\n") + 2)).toBe(task);
    expect(input.value).not.toContain("구현");
    expect(screen.queryByRole("dialog")).toBeNull();
    fireEvent.change(input, { target: { value: "편집한 요청" } });
    expect(input.value).toBe("편집한 요청");
  });

  it.each([
    ["@team 직접 쓴 지시\n\n두 번째 문단", "직접 쓴 지시\n\n두 번째 문단"],
    ["@team\n    첫 줄\n    둘째 줄", "    첫 줄\n    둘째 줄"],
    ["@team     첫 줄", "    첫 줄"],
    ["@team [병렬 조사] 첫 요구\n\n본문", "[병렬 조사] 첫 요구\n\n본문"],
    ["@team [병렬 조사 · 안내]\n첫 요구\n\n본문", "[병렬 조사 · 안내]\n첫 요구\n\n본문"],
    ["@team\n\n[병렬 조사 · 안내]\n\n본문", "[병렬 조사 · 안내]\n\n본문"],
    ["@team [병렬 조사] 빈 줄 없이 수정한 요청", "[병렬 조사] 빈 줄 없이 수정한 요청"],
    ["[병렬 조사] 일반 요청\n\n본문", "[병렬 조사] 일반 요청\n\n본문"],
  ])("preserves the content of %s", (value, task) => {
    let next = "";
    render(<TeamMenu planOnly disabled={false} draft={{ value, onChange: (text) => { next = text; } }} />);
    fireEvent.click(screen.getByRole("button", { name: "팀" }));
    fireEvent.click(screen.getByRole("button", { name: "조사 → 계획" }));
    expect(next.slice(next.indexOf("\n\n") + 2)).toBe(task);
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
