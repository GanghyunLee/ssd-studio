import { screen, within } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { bootstrapFixture, renderStudio } from "../../test/harness";
import { AboutSettings } from "./AboutSettings";

it("reports profile management separately from QEMU extension availability", () => {
  renderStudio(<AboutSettings />, { routes: {}, bootstrap: {
    ...bootstrapFixture, features: { ...bootstrapFixture.features, vm: true, freeze_dry: true },
  } });
  const stage = screen.getByText("SSD Freeze-Dry").closest("li");
  expect(stage).toHaveTextContent("일부 구현");
  expect(stage).toHaveTextContent("전용 QEMU");
  expect(screen.getByText("SSD 프로파일 (동결건조)").closest("li")).toHaveTextContent("사용 가능");
});

it("shows the first two stages as complete and Agent Integration as partly implemented", () => {
  renderStudio(<AboutSettings />, { routes: {} });

  const roadmap = within(screen.getByRole("region", { name: "로드맵" }));
  expect(roadmap.getByText("Foundation").closest("li")).toHaveTextContent("구현 완료");
  expect(roadmap.getByText("SSD Studio MVP").closest("li")).toHaveTextContent("구현 완료");
  const integration = roadmap.getByText("Agent Integration").closest("li");
  expect(integration).toHaveTextContent("일부 구현");
  expect(integration).toHaveTextContent("sds 조회, 공유 터미널 안정화");
  expect(integration).toHaveTextContent("남은 작업 · 실제 SSH·SSD 검증, OS 장치 접근 제어");
  expect(roadmap.getAllByText("예정 · 미구현")).toHaveLength(4);
});

it("shows persistent VMs, ISO management, and both consoles when available", () => {
  renderStudio(<AboutSettings />, { routes: {}, bootstrap: {
    ...bootstrapFixture, features: { ...bootstrapFixture.features, vm: true },
  } });

  const stage = screen.getByText("Virtual Machine Integration").closest("li");
  expect(stage).toHaveTextContent("일부 구현");
  expect(stage).toHaveTextContent("사용자 시리얼 콘솔");
  expect(stage).toHaveTextContent("Linux·Windows 호스트의 격리된 QEMU 영구 VM");
  expect(stage).toHaveTextContent("Linux·Windows Server 2025 게스트 프로필");
  expect(stage).toHaveTextContent("Linux 호스트의 임시 이미지, 설치 ISO 관리");
  expect(stage).toHaveTextContent("그래픽 콘솔");
  expect(stage).toHaveTextContent("남은 작업 · 게스트 에이전트 제어");
});

it("offers native display recovery only in the desktop shell", () => {
  const browser = renderStudio(<AboutSettings />, { routes: {} });
  expect(screen.queryByText("화면 복구 열기")).toBeNull();
  browser.unmount();
  const agent = vi.spyOn(navigator, "userAgent", "get").mockReturnValue("Edge SSDStudioDesktop");
  try {
    renderStudio(<AboutSettings />, { routes: {} });
    const link = screen.getByRole("link", { name: "화면 복구 열기" });
    expect(link).toHaveAttribute("href", "/_studio/display-recovery");
    expect(link).toHaveAttribute("target", "_blank");
  } finally {
    agent.mockRestore();
  }
});
