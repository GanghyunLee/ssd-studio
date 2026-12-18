import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it } from "vitest";
import type { Artifact } from "../../api";
import { environmentFixture, projectFixture, renderStudio, terminalFixture, workspaceFixture } from "../../test/harness";
import { ArtifactsPanel } from "./ArtifactsPanel";

const artifact: Artifact = {
  id: "a1",
  project_id: "p1",
  name: "smart-log",
  path: "./out/smart-log",
  environment_id: "wsl:Ubuntu",
  args: [],
  cwd: null,
  description: null,
};
const worktree = workspaceFixture({
  id: "w2",
  path: "D:\\work\\firmware-x",
  kind: "worktree",
  branch: "feature/x",
  is_main: false,
});

function routes(run: (body: unknown) => unknown) {
  return {
    "GET /api/studio/projects": [projectFixture()],
    "GET /api/studio/projects/p1/workspaces": [workspaceFixture(), worktree],
    "GET /api/studio/environments": [environmentFixture({ id: "wsl:Ubuntu", kind: "wsl", location: "wsl", label: "Ubuntu" })],
    "GET /api/studio/projects/p1/artifacts": [artifact],
    "POST /api/studio/projects/p1/artifacts/a1/run": ({ body }: { body: unknown }) => run(body),
  };
}

describe("ArtifactsPanel", () => {
  beforeEach(() => {
    window.localStorage.setItem("ssd-studio.selection", JSON.stringify({ projectId: "p1", workspaceId: "w2" }));
  });

  it("runs in the active worktree: the server opens the terminal there", async () => {
    const user = userEvent.setup();
    const bodies: unknown[] = [];
    const { calls } = renderStudio(<ArtifactsPanel collapsed={false} onToggleCollapsed={() => {}} />, {
      routes: routes((body) => {
        bodies.push(body);
        return { terminal_id: "t7" };
      }),
    });

    await user.click(await screen.findByRole("button", { name: "터미널에서 실행" }));
    await waitFor(() => expect(bodies).toEqual([{ mode: "terminal", workspace_id: "w2" }]));
    expect(calls.some((call) => call.method === "POST" && call.path === "/api/studio/terminals")).toBe(false);
  });

  it("captures in the active worktree as well", async () => {
    const user = userEvent.setup();
    const bodies: unknown[] = [];
    renderStudio(<ArtifactsPanel collapsed={false} onToggleCollapsed={() => {}} />, {
      routes: {
        ...routes((body) => {
          bodies.push(body);
          return { exit_code: 0, stdout: "ok", stderr: "", duration_ms: 5, timed_out: false, truncated: false };
        }),
        "GET /api/studio/terminals": [terminalFixture({ id: "t1", workspace_id: "w2" })],
      },
    });

    await user.click(await screen.findByRole("button", { name: "결과 캡처" }));
    await waitFor(() => expect(bodies).toEqual([{ mode: "capture", workspace_id: "w2" }]));
  });
});
