import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, onTestFinished } from "vitest";
import type { GitRepository, GitStatus } from "../../api/git";
import { renderStudio, workspaceFixture, type RouteHandler } from "../../test/harness";
import { GitWorkspace } from "./GitWorkspace";

const base = "/api/studio/projects/p1/workspaces/w1/git";
const status: GitStatus = {
  root: workspaceFixture().path, branch: "main", head: "abcd", version: "v1", upstream: "origin/main",
  upstream_remote: "origin", upstream_branch: "main",
  ahead: 1, behind: 0, operation: "", more: false, refs: [], stashes: [], remotes: ["origin"],
  remote_urls: { origin: ["(fetch) https://example.org/repo"] },
  files: [{ path: "notes", staged: "A", working: "M", conflict: false, deleted_side: "", sub: "" }],
  modules: [{ path: "lib/widget", branch: "main", head: "aaaa", index: "bbbb", dirty: false, error: "" }],
  commits: [{ subject: "First commit", author: "Author", date: "2026-01-11", oid: "abcd", parents: [] }],
};

const root: GitRepository = {
  repo: [], initialized: true, error: "", index: "", branch: "main", head: "abcd",
  upstream: "origin/main", ahead: 0, behind: 0, staged: 0, working: 0, changed: 0, conflicts: 0, untracked: 0,
};

function setup(repositories: GitRepository[] = [root], details: GitStatus = status,
  diff: RouteHandler = () => ({ patch: "+text", message: "", files: [] })) {
  const host = document.createElement("aside");
  document.body.append(host);
  onTestFinished(() => host.remove());
  const { calls } = renderStudio(<GitWorkspace workspace={workspaceFixture()} active host={host} isGit />, {
    routes: {
      ["GET " + base + "/repositories"]: repositories,
      ["POST " + base + "/status"]: details,
      ["POST " + base + "/diff"]: diff,
      ["POST " + base + "/action"]: { output: "done" },
    },
  });
  return { calls, panel: within(host), user: userEvent.setup() };
}

describe("Git Studio", () => {
  it("uses the configured remote and branch even when both names contain slashes", async () => {
    const { user } = setup([root], {
      ...status, upstream: "team/origin/topic/one", upstream_remote: "team/origin",
      upstream_branch: "topic/one", remotes: ["team", "team/origin"],
    });
    await user.click(await screen.findByRole("button", { name: "Push" }));
    const dialog = within(screen.getByRole("dialog"));
    expect(dialog.getByRole("combobox")).toHaveValue("team/origin");
    expect(dialog.getByLabelText("원격 브랜치")).toHaveValue("topic/one");
  });

  it("loads nested repositories once, filters the overview and switches directly by full path", async () => {
    const { calls, user } = setup([
      root, { ...root, repo: ["lib/widget"] },
      { ...root, repo: ["lib/widget", "sdk/core"], branch: "topic", changed: 2, untracked: 1, conflicts: 1, behind: 3 },
      { ...root, repo: ["other/core"], initialized: false },
    ]);
    const tabs = within(await screen.findByRole("tablist", { name: "Git 저장소" }));
    expect(tabs.getAllByRole("tab")).toHaveLength(4);
    expect(tabs.getByRole("tab", { name: /other\/core.*미초기화/ })).toBeDisabled();
    expect(tabs.getByRole("tab", { name: /sdk\/core/ })).toHaveTextContent("↓3");
    expect(calls.filter((c) => c.path.endsWith("/status"))).toHaveLength(1);
    await user.click(screen.getByRole("button", { name: /전체 현황/ }));
    const overview = within(screen.getByRole("region", { name: "전체 저장소 현황" }));
    expect(overview.getByText(/충돌 1/)).toBeVisible();
    await user.click(overview.getByRole("checkbox"));
    expect(overview.queryByText("firmware")).toBeNull();
    expect(overview.queryByText("↳ lib/widget")).toBeNull();
    expect(overview.getByText("↳ lib/widget/sdk/core")).toBeVisible();
    expect(overview.getByText("↳ other/core")).toBeVisible();
    await user.click(tabs.getByRole("tab", { name: /sdk\/core/ }));
    expect(calls.filter((c) => c.path.endsWith("/status")).at(-1)?.body).toMatchObject({ repo: ["lib/widget", "sdk/core"] });
    expect(tabs.getByRole("tab", { selected: true })).toHaveTextContent("sdk/core");
    expect(screen.queryByRole("region", { name: "전체 저장소 현황" })).toBeNull();
    await user.click(tabs.getByRole("tab", { name: /firmware/ }));
    await screen.findByText("First commit");
    expect(calls.filter((c) => c.path.endsWith("/repositories"))).toHaveLength(1);
    expect(calls.some((c) => c.path.endsWith("/action"))).toBe(false);
  });

  it("keeps individual tab views and refreshes summaries after Git operations", async () => {
    const { calls, user, panel } = setup([root, { ...root, repo: ["lib/widget"] }]);
    const tabs = within(await screen.findByRole("tablist", { name: "Git 저장소" }));
    await user.click(screen.getByRole("button", { name: /브랜치·태그/ }));
    await user.click(tabs.getByRole("tab", { name: /widget/ }));
    await screen.findByText("First commit");
    await user.click(panel.getByLabelText("notes 스테이징"));
    await waitFor(() => expect(calls.filter((c) => c.path.endsWith("/repositories"))).toHaveLength(2));
    expect(calls.find((c) => c.path.endsWith("/action"))?.body).toMatchObject({ repo: ["lib/widget"] });
    await user.click(tabs.getByRole("tab", { name: /firmware/ }));
    expect(await screen.findByLabelText("참조 검색")).toBeVisible();
  });

  it("separates index from worktree and confirms discarding a file", async () => {
    const { panel, calls, user } = setup();
    await screen.findByText("First commit");
    await user.click(panel.getAllByText("notes")[1]!);
    await waitFor(() => expect(calls.some((call) => call.path.endsWith("/diff") &&
      (call.body as { kind: string }).kind === "staged")).toBe(true));
    await user.click(panel.getByLabelText("notes 변경 버리기"));
    await user.click(screen.getByText("취소"));
    expect(calls.some((call) => call.path.endsWith("/action"))).toBe(false);
    await user.click(panel.getByLabelText("notes 스테이징"));
    expect(calls.find((call) => call.path.endsWith("/action"))?.body).toMatchObject({
      repo: [], version: "v1", action: "stage", target: "notes",
    });
  });

  it("confirms a selected commit and reset mode before refreshing the checkout", async () => {
    const previous = { ...status.commits[0]!, oid: "1234", subject: "Previous commit" };
    const { calls, user } = setup([root], { ...status, commits: [...status.commits, previous] });
    await user.click(await screen.findByText("Previous commit"));
    await user.click(screen.getByRole("button", { name: "리셋" }));
    await user.click(within(screen.getByRole("dialog")).getByRole("button", { name: "취소" }));
    expect(calls.some((call) => call.path.endsWith("/action"))).toBe(false);

    await user.click(screen.getByRole("button", { name: "리셋" }));
    const dialog = within(screen.getByRole("dialog"));
    expect(dialog.getByText(/abcd → 1234/)).toBeVisible();
    const mode = dialog.getByRole("combobox", { name: "리셋 방식" });
    expect(mode).toHaveValue("mixed");
    await user.selectOptions(mode, "hard");
    expect(mode).toHaveAccessibleDescription(/커밋하지 않은 변경은 사라집니다/);
    await user.click(dialog.getByRole("button", { name: "리셋" }));
    expect(calls.find((call) => call.path.endsWith("/action"))?.body).toMatchObject({
      repo: [], version: "v1", action: "reset", target: "1234", value: "hard",
    });
    await waitFor(() => expect(calls.filter((call) => call.path.endsWith("/status"))).toHaveLength(2));
  });

  it("previews incoming commits and file changes before merging the selected commit from History", async () => {
    const target = { ...status.commits[0]!, oid: "1234", subject: "Finish topic" };
    const { calls, user } = setup([root], {
      ...status, commits: [...status.commits, target], refs: [{ name: "refs/heads/topic", oid: target.oid }],
    }, ({ body }) => {
      const query = body as { kind: string; path?: string };
      return query.kind === "merge" && !query.path
        ? { message: "1234\tFinish topic\n0123\tAdd feature", files: ["feature.txt"], patch: "" }
        : { message: "", files: [], patch: query.path ? "+incoming change" : "+selected commit" };
    });
    await user.click(await screen.findByText("Finish topic"));
    await user.click(screen.getByRole("button", { name: "병합" }));
    const dialog = within(screen.getByRole("dialog", { name: "병합 미리보기" }));
    expect(await dialog.findByText("Add feature")).toBeVisible();
    expect(dialog.getByText("topic")).toBeVisible();
    await user.selectOptions(dialog.getByRole("combobox", { name: /변경 파일/ }), "feature.txt");
    expect(await dialog.findByText("+incoming change")).toBeVisible();
    expect(calls.findLast((call) => call.path.endsWith("/diff"))?.body).toMatchObject({
      kind: "merge", base: "abcd", oid: "1234", path: "feature.txt",
    });
    expect(calls.some((call) => call.path.endsWith("/action"))).toBe(false);
    await user.click(dialog.getByRole("button", { name: "병합" }));
    expect(calls.find((call) => call.path.endsWith("/action"))?.body).toMatchObject({
      repo: [], version: "v1", action: "merge", target: "1234",
    });
  });

  it("keeps drafts separate and stages a changed module from its parent", async () => {
    const { panel, calls, user } = setup();
    await screen.findByText("First commit");
    const input = panel.getByLabelText("커밋 메시지");
    expect(input).toBeEnabled();
    // All bounding boxes overlap at (0,0) in jsdom, including the resize handle.
    input.focus();
    expect(input).toHaveFocus();
    await user.keyboard("parent");
    expect(panel.getByLabelText("커밋 메시지")).toHaveValue("parent");
    await user.click(screen.getByRole("button", { name: /서브모듈/ }));
    await user.click(screen.getByRole("button", { name: "열기" }));
    await screen.findByText("First commit");
    expect(panel.getByLabelText("커밋 메시지")).toHaveValue("");
    expect(calls.filter((c) => c.path.endsWith("/status")).at(-1)?.body).toMatchObject({ repo: ["lib/widget"] });
    await user.click(screen.getByRole("button", { name: "firmware" }));
    await user.click(await screen.findByText("포인터 스테이징"));
    expect(calls.find((c) => c.path.endsWith("/action"))?.body).toMatchObject({ repo: [], action: "stage", target: "lib/widget" });
    expect(panel.getByLabelText("커밋 메시지")).toHaveValue("parent");
  });
});
