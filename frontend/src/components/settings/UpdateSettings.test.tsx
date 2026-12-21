import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it, vi } from "vitest";
import type { UpdateStatus } from "../../api";
import { jsonResponse, renderStudio } from "../../test/harness";
import { AppShell } from "../layout/AppShell";

const available: UpdateStatus = {
  current_version: "0.0.2",
  update: {
    version: "0.0.10",
    release_url: "https://github.com/GanghyunLee/ssd-studio/releases/tag/v0.0.10",
    asset_name: "win-x64.zip",
    can_prepare: true,
  },
};
const executable = "C:\\SSDStudio\\updates\\0.0.10-42\\SSDStudio\\ssd-studio.exe";

it("links the startup notification to About and prepares the selected release", async () => {
  const user = userEvent.setup();
  const { calls } = renderStudio(<AppShell />, {
    routes: {
      "GET /api/studio/updates": available,
      "POST /api/studio/updates/prepare": { executable },
    },
  });

  await user.click(await screen.findByRole("button", { name: "v0.0.10 업데이트" }));
  const region = within(screen.getByRole("region", { name: "업데이트" }));
  expect(region.getByRole("link", { name: "GitHub 릴리스 보기" })).toHaveAttribute("href", available.update?.release_url);
  await user.click(region.getByRole("button", { name: "새 버전 준비" }));
  expect(await region.findByText(executable)).toBeVisible();
  expect(calls.find((call) => call.path === "/api/studio/updates/prepare")?.body).toEqual({ version: "0.0.10" });
});

it("shows a GitHub connection error and checks again from About", async () => {
  const user = userEvent.setup();
  const check = vi.fn()
    .mockReturnValueOnce(jsonResponse({ error: { code: "update_connection", message: "GitHub 연결 실패" } }, 503))
    .mockReturnValueOnce({ current_version: "0.0.2", update: null });
  renderStudio(<AppShell />, { routes: { "GET /api/studio/updates": check } });

  await user.click(await screen.findByRole("button", { name: "설정" }));
  await user.click(screen.getByRole("tab", { name: "정보" }));
  const region = within(screen.getByRole("region", { name: "업데이트" }));
  expect(await region.findByRole("alert")).toHaveTextContent("GitHub 연결 실패");
  expect(region.getByRole("link", { name: "GitHub 릴리스 보기" })).toHaveAttribute("href", "https://github.com/GanghyunLee/ssd-studio/releases");
  await user.click(region.getByRole("button", { name: "업데이트 확인" }));
  expect(await region.findByText("최신 버전입니다")).toBeVisible();
  expect(check).toHaveBeenCalledTimes(2);
});

it("keeps the release link when the public tag is known but asset information is unavailable", async () => {
  const user = userEvent.setup();
  renderStudio(<AppShell />, {
    routes: {
      "GET /api/studio/updates": {
        ...available,
        update: { ...available.update, asset_name: null, can_prepare: false },
      },
    },
  });

  await user.click(await screen.findByRole("button", { name: "v0.0.10 업데이트" }));
  const region = within(screen.getByRole("region", { name: "업데이트" }));
  expect(region.getByRole("link", { name: "GitHub 릴리스 보기" })).toHaveAttribute("href", available.update?.release_url);
  expect(region.getByText(/릴리스 페이지에서 배포 파일 확인/)).toBeVisible();
  expect(region.queryByRole("button", { name: "새 버전 준비" })).toBeNull();
});
