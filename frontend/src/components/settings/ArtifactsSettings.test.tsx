import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it } from "vitest";
import type { Artifact } from "../../api";
import { FakeWebSocket, environmentFixture, projectFixture, renderStudio, workspaceFixture } from "../../test/harness";
import { ArtifactsSettings } from "./ArtifactsSettings";
import { SettingsDialog } from "./SettingsDialog";

const wsl = environmentFixture({ id: "wsl:Ubuntu", kind: "wsl", location: "wsl", label: "Ubuntu" });
const smart: Artifact = {
  id: "a1",
  project_id: "p1",
  name: "smart-log",
  kind: "program",
  path: "./out/smart-log",
  command: null,
  environment_id: "wsl:Ubuntu",
  args: ["-H", "/dev/nvme0"],
  cwd: null,
  description: "SMART 로그를 읽습니다",
};
const build: Artifact = {
  id: "a2",
  project_id: "p1",
  name: "build",
  kind: "command",
  path: null,
  command: "cd build\nmake -j8",
  environment_id: "gitbash",
  args: [],
  cwd: null,
  description: null,
};

function routes(overrides: Record<string, unknown> = {}) {
  return {
    "GET /api/studio/projects": [projectFixture()],
    "GET /api/studio/projects/p1/workspaces": [workspaceFixture()],
    "GET /api/studio/environments": [environmentFixture(), wsl],
    "GET /api/studio/projects/p1/artifacts": [smart, build],
    ...overrides,
  };
}

describe("ArtifactsSettings", () => {
  beforeEach(() => {
    window.localStorage.setItem("ssd-studio.selection", JSON.stringify({ projectId: "p1", workspaceId: "w1" }));
  });

  it("is the section after 실행 환경", () => {
    renderStudio(<SettingsDialog initialTarget="artifacts" onClose={() => {}} />, { routes: routes() });
    const tabs = screen.getAllByRole("tab").map((tab) => tab.textContent);
    expect(tabs.slice(tabs.indexOf("실행 환경"), tabs.indexOf("실행 환경") + 2)).toEqual(["실행 환경", "실행 파일"]);
    expect(screen.getByRole("tab", { name: "실행 파일" })).toHaveAttribute("aria-selected", "true");
  });

  it("lists the active project's artifacts without a run button", async () => {
    renderStudio(<ArtifactsSettings />, { routes: routes() });
    expect(await screen.findByText("firmware")).toBeInTheDocument();
    const list = await screen.findByRole("list", { name: "실행 파일 목록" });
    const [first, second] = within(list).getAllByRole("listitem");
    expect(first).toHaveTextContent("smart-log");
    expect(first).toHaveTextContent("Ubuntu");
    expect(first).toHaveTextContent("./out/smart-log -H /dev/nvme0");
    expect(first).toHaveTextContent("SMART 로그를 읽습니다");
    expect(second).toHaveTextContent("build");
    // Environment not listed: its id.
    expect(second).toHaveTextContent("gitbash");
    expect(second).toHaveTextContent("cd build …");
    expect(screen.queryByRole("button", { name: /실행$/ })).not.toBeInTheDocument();
  });

  it.each(["click", "resync"])("keeps focus inside settings while retrying a failed list request (%s)", async (mode) => {
    const user = userEvent.setup();
    let finish!: (items: Artifact[]) => void;
    let failed = true;
    renderStudio(<SettingsDialog initialTarget="artifacts" onClose={() => {}} />, {
      routes: routes({ "GET /api/studio/projects/p1/artifacts": () => {
        if (failed) throw new Error("offline");
        return new Promise<Artifact[]>(resolve => { finish = resolve; });
      } }),
    });
    const retry = await screen.findByRole("button", { name: "다시 시도" });
    failed = false;
    if (mode === "click") await user.click(retry);
    else {
      retry.focus();
      await act(async () => FakeWebSocket.last().open());
    }
    expect(screen.getByRole("button", { name: "실행 파일 추가" })).toHaveFocus();
    finish([smart]);
    await screen.findByRole("button", { name: "smart-log 편집" });
  });

  it("adds, edits and deletes", async () => {
    const user = userEvent.setup();
    const requests: { method: string; body: unknown }[] = [];
    const record =
      (method: string) =>
      ({ body }: { body: unknown }) => {
        requests.push({ method, body });
        return method === "DELETE" ? new Response(null, { status: 204 }) : { ...smart, ...(body as object) };
      };
    const { calls } = renderStudio(<ArtifactsSettings />, {
      routes: routes({
        "POST /api/studio/projects/p1/artifacts": record("POST"),
        "PUT /api/studio/projects/p1/artifacts/a1": record("PUT"),
        "DELETE /api/studio/projects/p1/artifacts/a2": record("DELETE"),
      }),
    });
    await screen.findByRole("list", { name: "실행 파일 목록" });
    const listCalls = () => calls.filter((call) => call.method === "GET" && call.path.endsWith("/artifacts")).length;

    await user.click(screen.getByRole("button", { name: "실행 파일 추가" }));
    let dialog = screen.getByRole("dialog", { name: "실행 파일 추가" });
    expect(dialog).toHaveTextContent("프로젝트 firmware");
    await user.type(within(dialog).getByLabelText("이름"), "log");
    await user.click(within(dialog).getByRole("radio", { name: "명령 줄" }));
    await user.type(within(dialog).getByRole("textbox", { name: "명령 줄" }), "dmesg | tail");
    await user.click(within(dialog).getByRole("button", { name: "등록" }));
    await waitFor(() =>
      expect(requests).toEqual([
        {
          method: "POST",
          body: { name: "log", kind: "command", command: "dmesg | tail", environment_id: "powershell", cwd: null, description: null },
        },
      ]),
    );
    await waitFor(() => expect(listCalls()).toBe(2));

    await user.click(screen.getByRole("button", { name: "smart-log 편집" }));
    dialog = screen.getByRole("dialog", { name: "실행 파일 편집" });
    await user.clear(within(dialog).getByLabelText("이름"));
    await user.type(within(dialog).getByLabelText("이름"), "smart");
    await user.click(within(dialog).getByRole("button", { name: "저장" }));
    await waitFor(() => expect(requests[1]).toEqual({ method: "PUT", body: expect.objectContaining({ name: "smart", kind: "program" }) }));

    await user.click(screen.getByRole("button", { name: "build 삭제" }));
    dialog = screen.getByRole("dialog", { name: "실행 파일 삭제" });
    expect(dialog).toHaveTextContent("build 등록을 삭제합니다. 디스크의 실행 파일은 삭제되지 않습니다.");
    await user.click(within(dialog).getByRole("button", { name: "삭제" }));
    await waitFor(() => expect(requests[2]).toEqual({ method: "DELETE", body: undefined }));
  });

  it("only explains itself without an active project", () => {
    window.localStorage.removeItem("ssd-studio.selection");
    const { calls } = renderStudio(<ArtifactsSettings />, { routes: routes() });
    expect(screen.getByText("선택된 프로젝트가 없습니다")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "실행 파일 추가" })).not.toBeInTheDocument();
    expect(calls.some((call) => call.path.endsWith("/artifacts"))).toBe(false);
  });
});
