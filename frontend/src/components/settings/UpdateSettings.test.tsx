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

it("shows the API retry time without blocking preparation from a verified public release", async () => {
  const user = userEvent.setup();
  const notice = "GitHub API 요청 한도에 도달했습니다. 14:20:00부터 API를 다시 요청할 수 있습니다. 공개 릴리스에서 ZIP과 SHA-256을 확인했습니다.";
  renderStudio(<AppShell />, {
    routes: {
      "GET /api/studio/updates": { ...available, update: { ...available.update, notice } },
      "GET /api/studio/updates/local": { can_restart: true, prepared: null, failure: null },
      "POST /api/studio/updates/prepare": { executable },
    },
  });

  await user.click(await screen.findByRole("button", { name: "v0.0.10 업데이트" }));
  const region = within(screen.getByRole("region", { name: "업데이트" }));
  expect(region.getByText(notice)).toBeVisible();
  await user.click(region.getByRole("button", { name: "새 버전 준비" }));
  expect(await region.findByRole("button", { name: "업데이트 후 재시작" })).toBeEnabled();
});

it("keeps the release link when the public tag is known but asset information is unavailable", async () => {
  const user = userEvent.setup();
  renderStudio(<AppShell />, {
    routes: {
      "GET /api/studio/updates": {
        ...available,
        update: { ...available.update, asset_name: null, can_prepare: false, notice: "공개 배포 파일 목록 조회 실패 (HTTP 503)." },
      },
    },
  });

  await user.click(await screen.findByRole("button", { name: "v0.0.10 업데이트" }));
  const region = within(screen.getByRole("region", { name: "업데이트" }));
  expect(region.getByRole("link", { name: "GitHub 릴리스 보기" })).toHaveAttribute("href", available.update?.release_url);
  expect(region.getByText(/릴리스 페이지에서 배포 파일 확인/)).toBeVisible();
  expect(region.getByText(/공개 배포 파일 목록 조회 실패/)).toBeVisible();
  expect(region.queryByRole("button", { name: "새 버전 준비" })).toBeNull();
});

it("restores a prepared update and confirms closing active work before restarting", async () => {
  const user = userEvent.setup();
  const apply = vi.fn()
    .mockReturnValueOnce(jsonResponse({ error: { code: "update_work_active", message: "실행 중인 작업" } }, 409))
    .mockReturnValueOnce(jsonResponse(null, 202));
  const local = vi.fn()
    .mockReturnValueOnce({ can_restart: true, prepared: null, failure: null })
    .mockReturnValue({
      can_restart: true,
      prepared: { version: "0.0.10", executable },
      failure: { reason: "이전 버전으로 돌아왔습니다.", log_path: "C:\\SSDStudio\\logs\\update.log" },
    });
  const { calls } = renderStudio(<AppShell />, {
    routes: {
      "GET /api/studio/updates": available,
      "GET /api/studio/updates/local": local,
      "POST /api/studio/updates/apply": apply,
    },
  });

  await user.click(await screen.findByRole("button", { name: "v0.0.10 업데이트" }));
  const region = within(screen.getByRole("region", { name: "업데이트" }));
  expect(await region.findByRole("alert")).toHaveTextContent("update.log");
  await user.click(region.getByRole("button", { name: "업데이트 후 재시작" }));
  const dialog = within(await screen.findByRole("dialog", { name: "실행 중인 작업을 종료하시겠습니까?" }));
  await user.click(dialog.getByRole("button", { name: "종료하고 재시작" }));
  expect(await region.findByText("SSD Studio를 종료하고 새 버전을 시작합니다…")).toBeVisible();
  expect(region.getByRole("button", { name: "업데이트 후 재시작" })).toBeDisabled();
  expect(calls.filter((call) => call.path === "/api/studio/updates/apply").map((call) => call.body)).toEqual([
    { version: "0.0.10", confirm_stop: false },
    { version: "0.0.10", confirm_stop: true },
  ]);
});
