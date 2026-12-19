import { screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { renderStudio } from "../../test/harness";
import { AppShell } from "./AppShell";

describe("AppShell", () => {
  it("has the terminals only in the centre, no artifacts panel", async () => {
    renderStudio(<AppShell />, { routes: {} });
    expect(await screen.findByRole("region", { name: "터미널" })).toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "실행 파일" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /실행 파일 패널/ })).not.toBeInTheDocument();
    expect(document.getElementById("ssd-studio-centre")).toBeNull();
  });

  it("forgets the old centre split on start", () => {
    window.localStorage.setItem("ssd-studio.layout.centre", '{"terminals":68,"artifacts":32}');
    window.localStorage.setItem("react-resizable-panels:ssd-studio.layout.centre", '{"artifacts,terminals":{"layout":[68,32]}}');
    window.localStorage.setItem("ssd-studio.layout.columns", "kept");
    renderStudio(<AppShell />, { routes: {} });
    expect(window.localStorage.getItem("ssd-studio.layout.centre")).toBeNull();
    expect(window.localStorage.getItem("react-resizable-panels:ssd-studio.layout.centre")).toBeNull();
    expect(window.localStorage.getItem("ssd-studio.layout.columns")).toBe("kept");
  });
});
