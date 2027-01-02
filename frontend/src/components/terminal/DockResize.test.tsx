import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useDockResize } from "./DockResize";

function Dock({ pcList = false }: { pcList?: boolean }) {
  const { style, handle, buttons, collapsed, expand } = useDockResize();
  return <div>
    <div className="ss-tabs"><button onClick={expand}>디스크</button></div>
    {pcList && <nav className="ss-pcs" style={{ position: "static" }} />}
    <section aria-label="하단 패널" style={style}>
      {handle}
      <header>{buttons}</header>
      {!collapsed && <div>패널 내용</div>}
    </section>
  </div>;
}

beforeEach(() => {
  vi.spyOn(Element.prototype, "clientHeight", "get").mockReturnValue(540);
  vi.spyOn(Element.prototype, "getBoundingClientRect").mockImplementation(function (this: Element) {
    return new DOMRect(0, 0, 300, this.classList.contains("ss-tabs") ? 40 : 150);
  });
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe("useDockResize", () => {
  it("resizes with the keyboard and preserves the chosen height across panel modes", () => {
    render(<Dock />);
    const dock = screen.getByRole("region", { name: "하단 패널" });
    expect(dock.style.flexBasis).toBe("auto");
    expect(screen.queryByText("패널 내용")).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: "하단 패널 펼치기" }));
    const separator = screen.getByRole("separator", { name: "하단 패널 높이" });
    expect(dock.style.flexBasis).toBe("150px");
    fireEvent.keyDown(separator, { key: "ArrowUp" });
    expect(dock.style.flexBasis).toBe("170px");

    fireEvent.click(screen.getByRole("button", { name: "하단 패널 최대화" }));
    expect(dock.style.flexBasis).toBe("500px");
    fireEvent.click(screen.getByRole("button", { name: "하단 패널 크기 복원" }));
    expect(dock.style.flexBasis).toBe("170px");

    fireEvent.click(screen.getByRole("button", { name: "하단 패널 접기" }));
    expect(dock.style.flexBasis).toBe("auto");
    fireEvent.click(screen.getByRole("button", { name: "디스크" }));
    expect(dock.style.flexBasis).toBe("170px");
    fireEvent.keyDown(separator, { key: "End" });
    expect(dock.style.flexBasis).toBe("380px");
  });

  it("reserves space for the PC list above the terminal at high zoom", () => {
    render(<Dock pcList />);
    fireEvent.click(screen.getByRole("button", { name: "하단 패널 최대화" }));
    expect(screen.getByRole("region", { name: "하단 패널" }).style.flexBasis).toBe("350px");
  });

  it("keeps the terminal visible during pointer resizing and clears capture", () => {
    render(<Dock />);
    fireEvent.click(screen.getByRole("button", { name: "디스크" }));
    const dock = screen.getByRole("region", { name: "하단 패널" });
    const separator = screen.getByRole("separator", { name: "하단 패널 높이" });
    separator.setPointerCapture = vi.fn();
    fireEvent.pointerDown(separator, { clientY: 200, button: 0, pointerId: 1 });
    expect(separator.setPointerCapture).toHaveBeenCalledWith(1);
    fireEvent.pointerMove(separator, { clientY: 290, pointerId: 1 });
    expect(dock.style.flexBasis).toBe("120px");
    fireEvent.pointerMove(separator, { clientY: -300, pointerId: 1 });
    expect(dock.style.flexBasis).toBe("380px");
    fireEvent.lostPointerCapture(separator, { pointerId: 1 });
    fireEvent.pointerMove(separator, { clientY: 290, pointerId: 1 });
    expect(dock.style.flexBasis).toBe("380px");
  });
});
