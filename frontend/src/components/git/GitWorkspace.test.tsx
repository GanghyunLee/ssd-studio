import { StrictMode, useState } from "react";
import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, onTestFinished } from "vitest";
import type { GitRepository, GitStatus } from "../../api/git";
import { jsonResponse, renderStudio, workspaceFixture, type RouteHandler } from "../../test/harness";
import { GitWorkspace } from "./GitWorkspace";

const base = "/api/studio/projects/p1/workspaces/w1/git";
const status: GitStatus = {
  root: workspaceFixture().path, branch: "main", head: "abcd", version: "v1", upstream: "origin/main",
  upstream_remote: "origin", upstream_branch: "main",
  ahead: 1, behind: 0, operation: "", more: false, refs: [], stashes: [], remotes: ["origin"],
  remote_urls: { origin: ["(fetch) https://example.org/repo"] },
  files: [{ path: "notes", staged: "A", working: "M", conflict: false, deleted_side: "", sub: "" }],
  modules: [{ path: "lib/widget", branch: "main", head: "aaaa", index: "bbbb", dirty: false, error: "" }],
  commits: [{ subject: "First commit", author: "Author", date: "2026-01-11", oid: "abcd", parents: [], reachable_from_head: true }],
};

const root: GitRepository = {
  repo: [], initialized: true, error: "", index: "", branch: "main", head: "abcd",
  upstream: "origin/main", ahead: 0, behind: 0, staged: 0, working: 0, changed: 0, conflicts: 0, untracked: 0,
};

function setup(repositories: GitRepository[] = [root], details: GitStatus | RouteHandler = status,
  diff: RouteHandler = () => ({ patch: "+text", message: "", files: [] }),
  action: RouteHandler = () => ({ output: "done" })) {
  const host = document.createElement("aside");
  document.body.append(host);
  onTestFinished(() => host.remove());
  function Session() {
    const [active, setActive] = useState(true);
    return <>
      <button onClick={() => setActive(!active)}>Studio 전환</button>
      <GitWorkspace workspace={workspaceFixture()} active={active} host={host} isGit />
    </>;
  }
  const { calls } = renderStudio(<StrictMode><Session /></StrictMode>, {
    routes: {
      ["GET " + base + "/repositories"]: repositories,
      ["POST " + base + "/status"]: details,
      ["POST " + base + "/diff"]: diff,
      ["POST " + base + "/action"]: action,
    },
  });
  return { calls, panel: within(host), user: userEvent.setup() };
}

describe("Git Studio", () => {
  it("cannot continue or commit a merge whose result index was not installed", async () => {
    const { panel, user } = setup([root], { ...status, operation: "merge-recovery", more: true });
    expect(await screen.findByText(/병합 인덱스 복구 필요/)).toBeVisible();
    expect(panel.queryByRole("button", { name: "계속" })).toBeNull();
    expect(panel.queryByRole("button", { name: "중단" })).toBeNull();
    expect(panel.getByRole("button", { name: "Stash" })).toBeDisabled();
    expect(panel.getByRole("button", { name: "notes 변경 버리기" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Git 새로 고침" })).toBeEnabled();
    expect(await screen.findByText("+text")).toBeVisible();
    expect(screen.getByRole("button", { name: "이전 커밋 더 보기" })).toBeEnabled();
    await user.click(screen.getByRole("button", { name: /서브모듈/ }));
    expect(screen.getByRole("button", { name: "열기" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "전체 동기화" })).toBeDisabled();
    await user.type(screen.getByLabelText("커밋 메시지"), "unsafe");
    expect(screen.getByRole("button", { name: /커밋 · 1/ })).toBeDisabled();
  });

  it("retries only the failed patch and keeps the selected repository", async () => {
    let attempts = 0;
    const { calls, user } = setup([root], status, () => ++attempts === 1
      ? jsonResponse({ error: { code: "unavailable", message: "Git timeout" } }, 503)
      : { patch: "+retried", message: "", files: [] });
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Git timeout");
    await user.click(within(alert).getByRole("button", { name: "다시 시도" }));
    expect(await screen.findByText("+retried")).toBeVisible();
    expect(calls.filter((c) => c.path.endsWith("/status"))).toHaveLength(1);
    expect(calls.some((c) => c.path.endsWith("/action"))).toBe(false);
  });

  it("moves through matching commits with arrow keys and restores each repository filter", async () => {
    const first = status.commits[0]!;
    const { user } = setup([root, { ...root, repo: ["widget"] }], {
      ...status, commits: [first, { ...first, oid: "defa", subject: "skip" },
        { ...first, oid: "abdc", subject: "Third commit", reachable_from_head: false }],
    });
    fireEvent.change(await screen.findByLabelText("커밋 검색"), { target: { value: "commit" } });
    screen.getByText("First commit").focus();
    await user.keyboard("{ArrowDown}");
    expect(screen.getByText("Third commit")).toHaveFocus();
    expect(screen.getByText("Third commit")).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByText("First commit")).toHaveAttribute("data-reachable", "true");
    expect(screen.getByText("Third commit")).toHaveAttribute("data-reachable", "false");
    expect(screen.getByRole("button", { name: "Third commit" })).toHaveAccessibleDescription(/포함되지 않은 커밋/);
    await user.click(screen.getByRole("tab", { name: /^widget/ }));
    expect(await screen.findByLabelText("커밋 검색")).toHaveValue("");
    await user.click(screen.getByRole("tab", { name: /^firmware/ }));
    expect(await screen.findByLabelText("커밋 검색")).toHaveValue("commit");
    expect(screen.getByText("Third commit")).toHaveAttribute("aria-pressed", "true");
  });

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

  it("keeps the tab strip reachable when the selected module becomes unavailable", async () => {
    const module = { ...root, repo: ["widget"] };
    const { user } = setup([root, module]);
    await user.click(await screen.findByRole("tab", { name: /^widget/ }));
    module.initialized = false;
    await user.click(screen.getByLabelText("Git 새로 고침"));
    await waitFor(() => expect(screen.getByRole("tab", { name: /^widget/ })).toBeDisabled());
    expect(screen.getByRole("tab", { name: /^firmware/ })).toHaveAttribute("tabindex", "0");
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
    await waitFor(() => expect(calls.filter((c) => c.path.endsWith("/diff"))).toHaveLength(3));
    expect(calls.filter((c) => c.path.endsWith("/status")).map((c) => c.body)).toEqual(
      [[], ["lib/widget"], ["lib/widget", "sdk/core"]].map((repo) => ({ repo, limit: 150 })),
    );
    await user.click(screen.getByRole("button", { name: /전체 현황/ }));
    const overview = within(screen.getByRole("region", { name: "전체 저장소 현황" }));
    expect(overview.getByText(/충돌 1/)).toBeVisible();
    await user.click(overview.getByRole("checkbox"));
    expect(overview.queryByText("firmware")).toBeNull();
    expect(overview.queryByText("↳ lib/widget")).toBeNull();
    expect(overview.getByText("↳ lib/widget/sdk/core")).toBeVisible();
    expect(overview.getByText("↳ other/core")).toBeVisible();
    await user.click(tabs.getByRole("tab", { name: /sdk\/core/ }));
    expect(tabs.getByRole("tab", { selected: true })).toHaveTextContent("sdk/core");
    expect(screen.queryByRole("region", { name: "전체 저장소 현황" })).toBeNull();
    await user.click(tabs.getByRole("tab", { name: /firmware/ }));
    await screen.findByText("First commit");
    expect(calls.filter((c) => c.path.endsWith("/repositories"))).toHaveLength(1);
    expect(calls.filter((c) => c.path.endsWith("/status"))).toHaveLength(3);
    expect(calls.filter((c) => c.path.endsWith("/diff"))).toHaveLength(3);
    expect(calls.some((c) => c.path.endsWith("/action"))).toBe(false);
  });

  it("keeps the root and more than eight prepared modules ready on the first visit", async () => {
    const modules = Array.from({ length: 12 }, (_, i) => ({ ...root, repo: ["module-" + i] }));
    const { calls, user } = setup([root, ...modules], ({ body }) => {
      const { repo } = body as { repo: string[] };
      return { ...status, commits: [{ ...status.commits[0], subject: repo[0] ?? "Root" }] };
    }, ({ body }) => {
      const { repo } = body as { repo: string[] };
      return { patch: "+" + (repo[0] ?? "Root"), files: [], message: "" };
    });
    await screen.findByText("저장소 13");
    await waitFor(() => expect(calls.filter((c) => c.path.endsWith("/diff"))).toHaveLength(13));
    const count = calls.filter((c) => c.path.startsWith(base)).length;
    for (const name of ["module-0", "module-11", "firmware"]) {
      await user.click(screen.getByRole("tab", { name: new RegExp("^" + name + " ·") }));
      expect(screen.getByText(name === "firmware" ? "+Root" : "+" + name)).toBeVisible();
      expect(screen.queryByText("저장소 읽는 중…")).toBeNull();
    }
    expect(calls.filter((c) => c.path.startsWith(base))).toHaveLength(count);
  });

  it("shares pending status and diff requests, prioritizes selected tabs and cancels old work on refresh", async () => {
    const modules = ["one", "two", "three"].map((name) => ({ ...root, repo: [name] }));
    let resolveOne!: (data: GitStatus) => void;
    const one = new Promise<GitStatus>((resolve) => { resolveOne = resolve; });
    const pending = new Promise<never>(() => {});
    let refreshed = false;
    const { calls, user } = setup([root, ...modules], ({ body }) => {
      const name = (body as { repo: string[] }).repo[0];
      if (!refreshed && name === "one") return one;
      if (!refreshed && name === "two") return pending;
      return status;
    }, ({ body }) => !refreshed && (body as { repo: string[] }).repo[0] === "one"
      ? pending : { patch: "+ready", files: [], message: "" });
    const reads = (name: string, kind: string) => calls.filter((c) => c.path.endsWith("/" + kind)
      && (c.body as { repo: string[] }).repo[0] === name);
    await screen.findByText("+ready");
    await waitFor(() => expect(reads("two", "status")).toHaveLength(1));
    expect(reads("three", "status")).toHaveLength(0);
    await user.click(screen.getByRole("tab", { name: /^one / }));
    expect(reads("one", "status")).toHaveLength(1);
    await user.click(screen.getByRole("tab", { name: /^three / }));
    await screen.findByText("+ready");
    expect(reads("three", "status")).toHaveLength(1);
    resolveOne(status);
    await waitFor(() => expect(reads("one", "diff")).toHaveLength(1));
    await user.click(screen.getByRole("tab", { name: /^one / }));
    expect(reads("one", "diff")).toHaveLength(1);
    refreshed = true;
    await user.click(screen.getByLabelText("Git 새로 고침"));
    await screen.findByText("+ready");
    expect(reads("one", "diff")[0]?.signal?.aborted).toBe(true);
    expect(reads("two", "status")[0]?.signal?.aborted).toBe(true);
    expect(reads("one", "diff")).toHaveLength(2);
  });

  it("keeps the same two workers when switching studios after a preload fails", async () => {
    const modules = ["failed", "one", "two", "queued"].map((name) => ({ ...root, repo: [name] }));
    const pending = new Promise<never>(() => {});
    const { calls, user } = setup([root, ...modules], ({ body }) => {
      const name = (body as { repo: string[] }).repo[0];
      if (name === "failed") return jsonResponse({ error: { code: "unavailable", message: "읽기 실패" } }, 503);
      return name ? pending : status;
    });
    const reads = () => calls.filter((c) => c.path.endsWith("/status"));
    await waitFor(() => expect(reads()).toHaveLength(4));
    await user.click(screen.getByText("Studio 전환"));
    await user.click(screen.getByText("Studio 전환"));
    expect(reads()).toHaveLength(4);
  });

  it("skips unavailable checkouts and retries a failed preload only when selected", async () => {
    let attempts = 0;
    const { user, calls } = setup([root, { ...root, repo: ["broken"], error: "missing" },
      { ...root, repo: ["retry"] }], ({ body }) => {
      if ((body as { repo: string[] }).repo.length && ++attempts === 1) {
        return jsonResponse({ error: { code: "unavailable", message: "읽기 실패" } }, 503);
      }
      return status;
    });
    await waitFor(() => expect(attempts).toBe(1));
    expect(screen.queryByRole("alert")).toBeNull();
    expect(calls.filter((c) => c.path.endsWith("/status"))).toHaveLength(2);
    await user.click(screen.getByRole("tab", { name: /^retry / }));
    await screen.findByText("+text");
    expect(attempts).toBe(2);
  });

  it("keeps individual tab views and refreshes summaries after Git operations", async () => {
    const { calls, user, panel } = setup([root, { ...root, repo: ["lib/widget"] }]);
    const tabs = within(await screen.findByRole("tablist", { name: "Git 저장소" }));
    await user.click(screen.getByRole("button", { name: "태그", pressed: false }));
    await user.click(tabs.getByRole("tab", { name: /widget/ }));
    await screen.findByText("First commit");
    await user.click(panel.getByLabelText("notes 스테이징"));
    await waitFor(() => expect(calls.filter((c) => c.path.endsWith("/repositories"))).toHaveLength(2));
    expect(calls.find((c) => c.path.endsWith("/action"))?.body).toMatchObject({ repo: ["lib/widget"] });
    await user.click(tabs.getByRole("tab", { name: /firmware/ }));
    expect(await screen.findByLabelText("태그 검색")).toBeVisible();
    expect(calls.filter((c) => c.path.endsWith("/status"))).toHaveLength(4);
  });

  it("switches from history and searches branches outside the loaded graph without a second read", async () => {
    const refs = [
      { name: "refs/heads/main", oid: status.head },
      { name: "refs/heads/master", oid: "1234" },
      { name: "refs/heads/old/topic", oid: "5678" },
      { name: "refs/remotes/origin/old/topic", oid: "5678" },
      { name: "refs/tags/master", oid: "1234" },
    ];
    let reads = 0;
    const { user, calls, panel } = setup([root], () => ({
      ...status, refs, commits: [...status.commits, { ...status.commits[0], oid: "1234", subject: "Release" }],
      ...(++reads > 1 && { branch: "master", head: "1234", version: "v2" }),
    }));
    await user.click(await screen.findByRole("button", { name: "master 브랜치로 전환" }));
    expect(screen.getByRole("dialog")).toHaveTextContent("master");
    await user.click(screen.getByText("취소"));
    expect(panel.queryByRole("button", { name: "main 전환" })).toBeNull();
    panel.getByLabelText("브랜치 검색").focus();
    await user.keyboard("OLD");
    expect(panel.queryByRole("button", { name: "master 전환" })).toBeNull();
    await user.click(panel.getByText("old/topic"));
    await waitFor(() => expect(calls.findLast((c) => c.path.endsWith("/diff"))?.body).toMatchObject({ oid: "5678" }));
    await user.click(panel.getByRole("button", { name: "origin/old/topic 추적" }));
    expect(screen.getByLabelText("로컬 브랜치 이름")).toHaveValue("old/topic");
    await user.click(screen.getByText("취소"));
    await user.clear(panel.getByLabelText("브랜치 검색"));
    await user.click(panel.getByRole("button", { name: "master 전환" }));
    expect(reads).toBe(1);
    expect(calls.some((c) => c.path.endsWith("/action"))).toBe(false);
    await user.click(within(screen.getByRole("dialog")).getByRole("button", { name: "브랜치 전환" }));
    expect(calls.find((c) => c.path.endsWith("/action"))?.body).toMatchObject({
      repo: [], version: "v1", action: "switch", target: "master",
    });
    await panel.findByRole("button", { name: "main 전환" });
    expect(screen.getByRole("button", { name: "Release", pressed: true })).toBeVisible();
    expect(reads).toBe(2);
    await waitFor(() => expect(calls.filter((c) => c.path.endsWith("/diff")).map((c) => c.body))
      .toEqual(["abcd", "5678", "1234"].map((oid) => ({ repo: [], kind: "commit", oid }))));
  });

  it("reuses the summary, history and diff across menus and focus until explicitly refreshed", async () => {
    const { user, calls } = setup([root], { ...status, refs: [{ name: "refs/tags/v1", oid: status.head }] });
    await screen.findByText("+text");
    await user.click(screen.getByRole("button", { name: "태그", pressed: false }));
    await user.click(screen.getByText("v1"));
    expect(screen.getByText("+text")).toBeVisible();
    await user.click(screen.getByRole("button", { name: "이력" }));
    await user.click(screen.getByText("Studio 전환"));
    await user.click(screen.getByText("Studio 전환"));
    fireEvent.focus(window);
    const reads = () => calls.filter((c) => c.path.startsWith(base)).map((c) => c.path.slice(base.length));
    expect(reads().sort()).toEqual(["/diff", "/repositories", "/status"]);
    await user.click(screen.getByLabelText("Git 새로 고침"));
    await waitFor(() => expect(reads().sort()).toEqual(["/diff", "/diff", "/repositories", "/repositories", "/status", "/status"]));
  });

  it("keeps the initial read alive when switching studios and refreshes after a rejected stale action", async () => {
    let finish!: (data: GitStatus) => void;
    const pending = new Promise<GitStatus>((resolve) => { finish = resolve; });
    let reads = 0;
    const { calls, user, panel } = setup([root], () => ++reads === 1 ? pending : { ...status, version: "new", files: [] },
      undefined, () => jsonResponse({ error: { code: "conflict", message: "저장소가 변경되었습니다." } }, 409));
    await user.click(screen.getByText("Studio 전환"));
    await user.click(screen.getByText("Studio 전환"));
    expect(reads).toBe(1);
    expect(calls.find((c) => c.path.endsWith("/status"))?.signal?.aborted).toBe(false);
    finish(status);
    await user.click(await panel.findByLabelText("notes 스테이징"));
    expect(await screen.findByRole("alert")).toHaveTextContent("저장소가 변경되었습니다.");
    await panel.findByText("스테이징하지 않은 변경 사항이 없습니다");
    expect(reads).toBe(2);
    expect(calls.filter((c) => c.path.endsWith("/repositories"))).toHaveLength(2);
  });

  it("clears a failed diff when loading older commits retries the same selection", async () => {
    let attempts = 0;
    const { user } = setup([root], { ...status, more: true }, () => ++attempts === 1
      ? jsonResponse({ error: { code: "unavailable", message: "변경 조회 실패" } }, 503)
      : { patch: "+recovered", message: "", files: [] });
    expect(await screen.findByRole("alert")).toHaveTextContent("변경 조회 실패");
    await user.click(screen.getByRole("button", { name: "이전 커밋 더 보기" }));
    expect(await screen.findByText("+recovered")).toBeVisible();
    expect(screen.queryByRole("alert")).toBeNull();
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

  it("keeps a failed commit draft through refresh and clears it only on success", async () => {
    let failed = true;
    const { panel, user, calls } = setup([root], status, undefined, () => failed
      ? jsonResponse({ error: { code: "git_error", message: "hook rejected" } }, 409)
      : { output: "committed" });
    const input = await panel.findByLabelText("커밋 메시지");
    fireEvent.change(input, { target: { value: "keep draft" } });
    const submit = panel.getByRole("button", { name: "커밋 · 1" });
    await user.click(submit);
    await waitFor(() => expect(calls.filter((c) => c.path.endsWith("/status"))).toHaveLength(2));
    await waitFor(() => expect(submit).toBeEnabled());
    expect(input).toHaveValue("keep draft");
    failed = false;
    await user.click(submit);
    await waitFor(() => expect(input).toHaveValue(""));
    expect(calls.filter((c) => c.path.endsWith("/action")).map((c) => c.body))
      .toEqual(Array(2).fill(expect.objectContaining({ action: "commit", value: "keep draft" })));
  });

  it("clears only the amended branch draft when HEAD changes", async () => {
    let branch = "main";
    let head = status.head;
    const { panel, calls, user } = setup([root], () => ({ ...status, branch, head }), undefined, () => {
      head = "amended";
      return { output: "done" };
    });
    const input = () => panel.getByLabelText("커밋 메시지");
    const refresh = () => user.click(screen.getByRole("button", { name: "Git 새로 고침" }));
    fireEvent.change(await panel.findByLabelText("커밋 메시지"), { target: { value: "main draft" } });
    branch = "topic";
    await refresh();
    await waitFor(() => expect(input()).toHaveValue(""));
    fireEvent.change(input(), { target: { value: "topic draft" } });
    await user.click(panel.getByRole("checkbox", { name: "마지막 커밋 수정" }));
    await user.click(panel.getByRole("button", { name: "커밋 수정 · 1" }));
    await user.click(within(screen.getByRole("dialog")).getByRole("button", { name: "마지막 커밋 수정" }));
    await waitFor(() => expect(input()).toHaveValue(""));
    expect(calls.find((c) => c.path.endsWith("/action"))?.body).toMatchObject({ action: "amend", value: "topic draft" });
    await waitFor(() => expect(screen.getByRole("button", { name: "Git 새로 고침" })).toBeEnabled());
    branch = "main";
    head = status.head;
    await refresh();
    await waitFor(() => expect(input()).toHaveValue("main draft"));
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
