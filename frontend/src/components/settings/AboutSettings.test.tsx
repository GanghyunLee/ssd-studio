import { screen, within } from "@testing-library/react";
import { expect, it } from "vitest";
import { renderStudio } from "../../test/harness";
import { AboutSettings } from "./AboutSettings";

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
