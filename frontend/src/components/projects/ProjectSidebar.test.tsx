import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useEffect } from "react";
import { describe, expect, it, vi } from "vitest";
import { useProjects } from "../../state/projects";
import { useReportAgentActivity } from "../../state/agentActivity";
import { jsonResponse, projectFixture, renderStudio, terminalFixture, workspaceFixture } from "../../test/harness";
import { initials, ProjectSidebar } from "./ProjectSidebar";

const gitProject = projectFixture();
const plainProject = projectFixture({ id: "p2", name: "scripts", path: "D:\\scripts", is_git: false });
const missingProject = projectFixture({ id: "p3", name: "old-fw", path: "D:\\gone", exists: false });
const main = workspaceFixture();
const worktree = workspaceFixture({
  id: "w2",
  path: "D:\\work\\firmware-x",
  kind: "worktree",
  branch: "feature/x",
  is_main: false,
});

function removal(leftover_path: string | null = null) {
  return { removed: true, already_removed: false, leftover_path };
}

function baseRoutes() {
  return {
    "GET /api/studio/projects": [gitProject, plainProject, missingProject],
    "GET /api/studio/projects/p1/workspaces": [main, worktree],
    "GET /api/studio/projects/p2/workspaces": [workspaceFixture({ id: "w9", project_id: "p2", path: "D:\\scripts", branch: null, head: null })],
  };
}

describe("ProjectSidebar", () => {
  it("stops a stalled check when an earlier refresh publishes a newer path for the same root", async () => {
    let reload!: ReturnType<typeof useProjects>["reloadWorkspaces"];
    function Probe() {
      const { reloadWorkspaces, workspaces } = useProjects();
      reload = reloadWorkspaces;
      return <span>{workspaces.p1?.status}</span>;
    }
    const target = { ...worktree, checkout_root_id: "root", path_revision: 1 };
    let finish!: () => void;
    let listed = false;
    const { calls } = renderStudio(<Probe />, { routes: {
      "GET /api/studio/projects": [gitProject],
      "GET /api/studio/projects/p1/workspaces": ({ url }: { url: URL }) => {
        if (url.searchParams.has("verify_checkout")) return new Promise(() => {});
        if (listed) return new Promise((resolve) => {
          finish = () => resolve([main, { ...target, id: "root", path_revision: 2 }]);
        });
        listed = true;
        return [main, target];
      },
    } });
    await screen.findByText("ready");
    await act(async () => {
      const refresh = reload("p1");
      const watch = { target, controller: new AbortController() };
      const check = reload("p1", { id: target.id, watch, signal: new AbortController().signal });
      finish();
      await refresh;
      await expect(check).rejects.toThrow("대상 워크트리가 바뀌었습니다.");
    });
    expect(calls.find((call) => call.search.includes("verify_checkout"))?.signal?.aborted).toBe(true);
  });

  it("does not follow a target absent from discovery even if a newer listing includes it", async () => {
    let reload!: ReturnType<typeof useProjects>["reloadWorkspaces"];
    function Probe() {
      const { reloadWorkspaces, workspaces } = useProjects();
      reload = reloadWorkspaces;
      return <span>{workspaces.p1?.status}</span>;
    }
    let finish!: () => void;
    renderStudio(<Probe />, { routes: {
      "GET /api/studio/projects": [gitProject],
      "GET /api/studio/projects/p1/workspaces": ({ url }: { url: URL }) =>
        url.searchParams.has("discover_checkout")
          ? new Promise((resolve) => { finish = () => resolve([main]); })
          : [main, worktree],
    } });
    await screen.findByText("ready");
    await act(async () => {
      const pending = reload("p1", { discover: worktree.id });
      expect(await reload("p1")).toHaveLength(2);
      finish();
      expect(await pending).toEqual([]);
    });
  });

  it("restarts target discovery after adding a sibling even when the full listing stalls", async () => {
    let context!: ReturnType<typeof useProjects>;
    function Probe() {
      context = useProjects();
      return <span>{context.workspaces.p1?.status}</span>;
    }
    const other = { ...worktree, id: "w3", branch: "other" };
    let initial = true;
    let discoveries = 0;
    const { calls } = renderStudio(<Probe />, { routes: {
      "GET /api/studio/projects": [gitProject],
      "POST /api/studio/projects/p1/worktrees": other,
      "GET /api/studio/projects/p1/workspaces": ({ url }: { url: URL }) => {
        if (initial) { initial = false; return [main]; }
        if (url.searchParams.get("discover_checkout") === "w2" && ++discoveries === 2) {
          return [main, worktree, other];
        }
        return new Promise(() => {});
      },
    } });
    await screen.findByText("ready");
    await act(async () => {
      const pending = context.reloadWorkspaces("p1", { discover: "w2" });
      await context.createWorktree("p1", { branch: "other", new_branch: true });
      expect((await pending).map((item) => item.id)).toEqual(["w1", "w2", "w3"]);
    });
    expect(discoveries).toBe(2);
    expect(calls.find((call) => call.search.includes("discover_checkout=w2"))?.signal?.aborted).toBe(true);
  });

  it("merges concurrent discoveries when the second response has a provisional first target", async () => {
    let reload!: ReturnType<typeof useProjects>["reloadWorkspaces"];
    function Probe() {
      const { reloadWorkspaces, workspaces } = useProjects();
      reload = reloadWorkspaces;
      return <span>{workspaces.p1?.data?.map((entry) => entry.id).join(",")}</span>;
    }
    const first = { ...worktree, checkout_root_id: "r2", path_revision: 3 };
    const second = { ...worktree, id: "w3", branch: "other", checkout_root_id: "r3", path_revision: 2 };
    let finish!: () => void;
    let initial = true;
    renderStudio(<Probe />, { routes: {
      "GET /api/studio/projects": [gitProject],
      "GET /api/studio/projects/p1/workspaces": ({ url }: { url: URL }) => {
        if (initial) { initial = false; return [main]; }
        switch (url.searchParams.get("discover_checkout")) {
          case "w2": return new Promise((resolve) => { finish = () => resolve([main, first]); });
          case "w3": return [main, { ...first, id: "r2", path_revision: 0 }, second];
          default: return new Promise(() => {});
        }
      },
    } });
    await screen.findByText("w1");
    await act(async () => {
      const pending = reload("p1", { discover: "w2" });
      const newer = await reload("p1", { discover: "w3" });
      expect(newer.map((item) => item.id)).toEqual(["w1", "w3"]);
      finish();
      expect((await pending).map((item) => item.id)).toEqual(["w1", "w2", "w3"]);
    });
    expect(screen.getByText("w1,w2,w3")).toBeVisible();
  });

  it("keeps provider icons and duplicate conversation numbers stable when collapsed", async () => {
    const user = userEvent.setup();
    function RunningTasks() {
      const report = useReportAgentActivity();
      useEffect(() => {
        for (const [index, kind] of ["codex", "claude", "local", "local"].entries()) {
          const workspaceId = index < 2 ? "w1" : "w2";
          report(`${workspaceId}/${kind}/${index}`, {
            projectId: "p1", workspaceId, title: "빌드", status: "running",
            provider: { id: kind, kind, label: kind === "local" ? "Qwen" : kind },
          });
        }
      }, [report]);
      return null;
    }
    renderStudio(<><RunningTasks /><ProjectSidebar hidden={false} /></>, { routes: baseRoutes() });
    const markers = () => screen.getAllByRole("button", { name: /^대화 열기 ·/ });
    await screen.findByRole("button", { name: /대화 열기 · .*codex/ });
    const labels = markers().map((button) => button.title);
    expect(labels).toHaveLength(4);
    expect(labels[2]).toContain("Local LLM (Qwen) · 빌드 (대화 1)");
    expect(labels[3]).toContain("Local LLM (Qwen) · 빌드 (대화 2)");
    expect(markers()[2]?.querySelector("svg.lucide-cpu")).toBeTruthy();
    await user.click(screen.getByRole("button", { name: "firmware", expanded: true }));
    expect(markers().map((button) => button.title)).toEqual(labels);
  });

  it("keeps known paths, discovers provisional siblings separately and preserves the list on an empty response", async () => {
    let reload!: ReturnType<typeof useProjects>["reloadWorkspaces"];
    function Probe() {
      const { reloadWorkspaces, workspaces } = useProjects();
      reload = reloadWorkspaces;
      const list = workspaces.p1;
      return <span>{list?.status} {list?.data?.map((entry) => entry.id).join(",")}</span>;
    }
    const known = { ...main, checkout_root_id: "r1", path_revision: 1 };
    const sibling = { ...worktree, id: "w3", checkout_root_id: "r3", path_revision: 2 };
    let listings = 0;
    renderStudio(<Probe />, { routes: {
      "GET /api/studio/projects": [gitProject],
      "GET /api/studio/projects/p1/workspaces": ({ url }: { url: URL }) => {
        if (url.searchParams.has("verify_checkout")) return [
          { ...known, id: "r1", path_revision: 0 }, worktree, { ...sibling, id: "r3", path_revision: 0 },
        ];
        listings++;
        if (listings === 1) return [known, worktree];
        if (listings === 2) return [known, worktree, sibling];
        return new Response("");
      },
    } });
    await screen.findByText("ready w1,w2");
    await act(async () => {
      const verified = await reload("p1", { id: "w2", signal: new AbortController().signal });
      expect(verified.map((entry) => entry.id)).toEqual(["w1", "w2"]);
    });
    await screen.findByText("ready w1,w2,w3");
    await act(async () => {
      await expect(reload("p1")).rejects.toThrow("워크트리 목록 응답을 해석할 수 없습니다.");
    });
    expect(screen.getByText("error w1,w2,w3")).toBeVisible();
  });

  it.each(["unchanged", "changed", "missing", "stale", "replacement"])("checks destinations independently with the earlier target %s", async (scenario) => {
    const changed = scenario === "changed";
    let reload!: ReturnType<typeof useProjects>["reloadWorkspaces"];
    let latest!: ReturnType<typeof useProjects>["latestWorkspaces"];
    function Probe() {
      const { reloadWorkspaces, latestWorkspaces, workspaces } = useProjects();
      latest = latestWorkspaces;
      reload = reloadWorkspaces;
      return <span>{workspaces.p1?.status}</span>;
    }
    const first = { ...worktree, branch: null, head: "before", checkout_available: scenario !== "missing" };
    const second = { ...worktree, id: "w3", branch: "other" };
    const reads: string[] = [];
    let listings = 0;
    let finishFirst!: () => void;
    renderStudio(<Probe />, { routes: {
      "GET /api/studio/projects": [gitProject],
      "GET /api/studio/projects/p1/workspaces": ({ url }: { url: URL }) => {
        const id = url.searchParams.get("verify_checkout");
        if (!id) {
          listings++;
          if (listings === 2) expect(url.searchParams.get("discovery")).toBe("true");
          const sibling = listings === 2
            ? { ...main, path_revision: 1, checkout_root_id: "root", id: "old" }
            : { ...main, path_revision: 2, checkout_root_id: "root" };
          return [sibling, { ...first, head: changed && listings > 1 ? "after" : "before", checkout_available: null,
            ...(scenario === "replacement" && listings > 1 && { checkout_root_id: "new-root", path_revision: 3 }) }, second];
        }
        reads.push(id);
        if (reads.length === 1) return new Promise((resolve) => {
          finishFirst = () => resolve([main, scenario === "stale" ? { ...first, head: "other" } : first, second]);
        });
        return [main, { ...first, head: changed ? "after" : "before", checkout_available: null,
          ...(scenario === "replacement" && { checkout_root_id: "new-root", path_revision: 3 }) },
          { ...second, checkout_available: id === "w3" ? true : null }];
      },
    } });
    await screen.findByText("ready");
    await act(async () => {
      const verify = (id: string) => reload("p1", { id, signal: new AbortController().signal });
      const pending = verify("w2");
      expect(reload("p1", "background")).toBe(pending);
      expect(reload("p1", "background")).toBe(pending);
      expect(listings).toBe(1);
      const discovered = await reload("p1", "discovery");
      expect(discovered[0]?.id).toBe("w1");
      expect(discovered[2]?.id).toBe("w3");
      expect(reads).toEqual(["w2"]);
      const b = await verify("w3");
      expect(b[2]).toMatchObject({ checkout_available: true });
      finishFirst();
      if (scenario === "unchanged") {
        expect((await pending)[1]).toMatchObject({ head: "before", checkout_available: true });
      } else {
        await expect(pending).rejects.toThrow("대상 워크트리가 바뀌었습니다.");
      }
    });
    expect(reads).toEqual(["w2", "w3"]);
    expect(listings).toBe(3);
    if (scenario === "missing") expect(latest("p1")?.[1]?.checkout_available).toBe(false);
  });

  it.each(["scripts", "firmware"])("distinguishes identical agent tasks in firmware and %s", async (name) => {
    const user = userEvent.setup();
    const second = projectFixture({ id: "p2", name, path: "D:\\second" });
    function RunningTasks() {
      const report = useReportAgentActivity();
      useEffect(() => {
        for (const [projectId, workspaceId] of [["p1", "w1"], ["p2", "w2"]] as const) {
          report(`${workspaceId}/claude`, { projectId, workspaceId, title: "빌드", status: "running",
            provider: { id: "claude", label: "Claude", kind: "claude" } });
        }
      }, [report]);
      return null;
    }
    renderStudio(<><RunningTasks /><ProjectSidebar hidden={false} /></>, { routes: {
      "GET /api/studio/projects": [gitProject, second],
      "GET /api/studio/projects/p1/workspaces": [main],
      "GET /api/studio/projects/p2/workspaces": [workspaceFixture({ project_id: "p2", id: "w2", path: second.path })],
    } });
    for (const project of [gitProject, second]) {
      const place = name === gitProject.name ? `${project.name} (${project.path})` : project.name;
      const label = `SSD Studio · ${place} · main · Claude · 빌드 · 실행 중`;
      const marker = () => screen.findByRole("button", { name: `대화 열기 · ${label}` });
      expect(await marker()).toHaveAttribute("title", label);
      await user.click(screen.getAllByRole("button", { name: project.name, expanded: true })[0]!);
      expect(await marker()).toHaveAttribute("title", label);
    }
  });

  it("does not repeat the empty action while adding and restores focus on Escape", async () => {
    const user = userEvent.setup();
    renderStudio(<ProjectSidebar hidden={false} />, { routes: { "GET /api/studio/projects": [] } });
    await user.click(await screen.findByText("프로젝트 추가"));
    expect(screen.queryByText("등록된 프로젝트 없음")).toBeNull();
    expect(screen.getByLabelText("폴더 경로")).toHaveFocus();
    await user.keyboard("{Escape}");
    expect(screen.getByLabelText("프로젝트 추가")).toHaveFocus();
  });

  it("supports keyboard project actions and returns focus after cancelling a rename", async () => {
    const user = userEvent.setup();
    renderStudio(<ProjectSidebar hidden={false} />, { routes: baseRoutes() });
    const project = await screen.findByRole("button", { name: "firmware" });
    project.focus();
    await user.keyboard("{ArrowLeft}");
    expect(project).toHaveAttribute("aria-expanded", "false");
    await user.keyboard("{ArrowRight}{F2}");
    expect(project.isConnected).toBe(false);
    expect(screen.getByLabelText("프로젝트 이름")).toHaveFocus();
    await user.keyboard("{Escape}");
    expect(screen.getByRole("button", { name: "firmware", expanded: true })).toHaveFocus();
    const actions = screen.getByRole("button", { name: "firmware 작업" });
    actions.focus();
    await user.keyboard("{ArrowUp}");
    expect(screen.getByRole("menuitem", { name: /등록 해제/ })).toHaveFocus();
    await user.keyboard("{Escape}");
    expect(actions).toHaveFocus();
    await user.keyboard("{ArrowDown}");
    expect(screen.getByRole("menuitem", { name: /새 Worktree/ })).toHaveFocus();
  });

  it("waits for IME completion and submits a rename only once on Enter followed by blur", async () => {
    const user = userEvent.setup();
    const { calls } = renderStudio(<ProjectSidebar hidden={false} />, { routes: {
      ...baseRoutes(), "PATCH /api/studio/projects/p1": () => new Promise(() => {}),
    } });
    await user.click(await screen.findByRole("button", { name: "firmware 작업" }));
    await user.click(screen.getByRole("menuitem", { name: /이름 변경/ }));
    const input = screen.getByLabelText("프로젝트 이름");
    fireEvent.change(input, { target: { value: "펌웨어" } });
    fireEvent.keyDown(input, { key: "Enter", isComposing: true });
    expect(input).not.toHaveAttribute("readonly");
    fireEvent.keyDown(input, { key: "Enter" });
    fireEvent.blur(input);
    await waitFor(() => expect(calls.filter((call) => call.method === "PATCH")).toHaveLength(1));
  });

  it("shows projects with their workspaces and status flags, and selects a workspace", async () => {
    const user = userEvent.setup();
    renderStudio(<ProjectSidebar hidden={false} />, { routes: baseRoutes() });

    const feature = await screen.findByRole("button", { name: "feature/x worktree" });
    expect(screen.getByRole("button", { name: "firmware" })).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByText("경로 없음")).toBeInTheDocument();
    expect(screen.getByText("Git 아님")).toBeInTheDocument();
    expect(screen.getByText("루트")).toBeInTheDocument();
    // p3's workspace request fails (no route): the row explains why.
    expect(await screen.findByText("폴더가 없어 Workspace를 확인할 수 없습니다")).toBeInTheDocument();

    await user.click(feature);
    expect(feature).toHaveAttribute("aria-current", "true");
    expect(JSON.parse(window.localStorage.getItem("ssd-studio.selection") ?? "{}")).toMatchObject({
      projectId: "p1",
      workspaceId: "w2",
    });
  });

  it.each([
    { row: "firmware", menu: "firmware 작업", path: gitProject.path },
    { row: "feature/x worktree", menu: "feature/x 작업", path: worktree.path },
  ])("copies the root and full path of $row from its context menu", async ({ row, menu, path }) => {
    const user = userEvent.setup();
    renderStudio(<ProjectSidebar hidden={false} />, { routes: baseRoutes() });
    const target = await screen.findByRole("button", { name: row });

    await user.pointer({ keys: "[MouseRight]", target, coords: { clientX: 80, clientY: 100 } });
    const contextMenu = screen.getByRole("menu", { name: menu });
    expect(contextMenu).toHaveStyle({ left: "80px", top: "100px" });
    await user.click(within(contextMenu).getByRole("menuitem", { name: "경로 복사" }));

    expect(await navigator.clipboard.readText()).toBe(".");
    expect(await screen.findByText("경로를 복사했습니다")).toBeInTheDocument();
    expect(contextMenu).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: menu })).toHaveFocus();

    await user.pointer({ keys: "[MouseRight]", target });
    await user.click(screen.getByRole("menuitem", { name: "전체 경로 복사" }));
    expect(await navigator.clipboard.readText()).toBe(path);
  });

  it("reports a clipboard failure from the project actions menu", async () => {
    const user = userEvent.setup();
    const writeText = vi.spyOn(navigator.clipboard, "writeText").mockRejectedValueOnce(new Error("Denied"));
    try {
      renderStudio(<ProjectSidebar hidden={false} />, { routes: baseRoutes() });

      await user.click(await screen.findByRole("button", { name: "firmware 작업" }));
      await user.click(screen.getByRole("menuitem", { name: "전체 경로 복사" }));

      expect(writeText).toHaveBeenCalledWith(gitProject.path);
      expect(await screen.findByRole("alert")).toHaveTextContent("경로를 복사하지 못했습니다");
    } finally {
      writeText.mockRestore();
    }
  });

  it("unregisters a project after a confirmation that files stay on disk", async () => {
    const user = userEvent.setup();
    const { calls } = renderStudio(<ProjectSidebar hidden={false} />, {
      routes: { ...baseRoutes(), "DELETE /api/studio/projects/p1": () => new Response(null, { status: 204 }) },
    });

    await user.click(await screen.findByRole("button", { name: "firmware 작업" }));
    await user.click(screen.getByRole("menuitem", { name: /등록 해제/ }));
    const dialog = screen.getByRole("dialog", { name: "프로젝트 등록 해제" });
    expect(within(dialog).getByText(/디스크의 파일과 Git Worktree는 삭제되지 않습니다/)).toBeInTheDocument();

    await user.click(within(dialog).getByRole("button", { name: "등록 해제" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(calls.some((call) => call.method === "DELETE" && call.path === "/api/studio/projects/p1")).toBe(true);
  });

  it("registers a pasted path and shows the server's validation error inline", async () => {
    const user = userEvent.setup();
    const { calls } = renderStudio(<ProjectSidebar hidden={false} />, {
      routes: {
        ...baseRoutes(),
        "POST /api/studio/projects": () =>
          jsonResponse({ error: { code: "invalid_request", message: "폴더가 존재하지 않습니다." } }, 422),
      },
    });

    await user.click(await screen.findByRole("button", { name: "프로젝트 추가" }));
    const path = screen.getByLabelText("폴더 경로");
    await user.type(path, '"D:\\work\\new fw"');
    await user.click(screen.getByRole("button", { name: "등록" }));

    expect(await screen.findByText("폴더가 존재하지 않습니다.")).toBeInTheDocument();
    expect(path).toHaveAttribute("aria-invalid", "true");
    const post = calls.find((call) => call.method === "POST");
    expect(post?.body).toEqual({ path: "D:\\work\\new fw" });
  });

  it("offers a forced removal after git refuses to remove a worktree", async () => {
    const user = userEvent.setup();
    const removals: string[] = [];
    renderStudio(<ProjectSidebar hidden={false} />, {
      routes: {
        ...baseRoutes(),
        "DELETE /api/studio/projects/p1/worktrees/w2": ({ url }: { url: URL }) => {
          removals.push(url.search);
          return url.search.includes("force=true")
            ? removal()
            : jsonResponse({ error: { code: "git_error", message: "수정된 파일이 있습니다." } }, 409);
        },
      },
    });

    await user.click(await screen.findByRole("button", { name: "feature/x 작업" }));
    await user.click(screen.getByRole("menuitem", { name: /Worktree 제거/ }));
    const dialog = screen.getByRole("dialog", { name: "Worktree 제거" });
    await user.click(within(dialog).getByRole("button", { name: "제거" }));

    expect(await within(dialog).findByText("수정된 파일이 있습니다.")).toBeInTheDocument();
    await user.click(within(dialog).getByRole("checkbox", { name: /강제로 제거/ }));
    await user.click(within(dialog).getByRole("button", { name: "강제로 제거" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(removals).toEqual(["", "?force=true"]);
  });

  it("selects a newly created worktree even before the refreshed list arrives", async () => {
    const user = userEvent.setup();
    const created = workspaceFixture({
      id: "w3",
      path: "D:\\work\\firmware-y",
      kind: "worktree",
      branch: "feature/y",
      is_main: false,
    });
    let posted = false;
    let releaseList: () => void = () => {};
    renderStudio(<ProjectSidebar hidden={false} />, {
      routes: {
        ...baseRoutes(),
        "GET /api/studio/projects/p1/workspaces": () => {
          if (!posted) return [main, worktree];
          // The refetch after creation stays pending until released.
          const body = new ReadableStream({
            start(controller) {
              releaseList = () => {
                controller.enqueue(new TextEncoder().encode(JSON.stringify([main, worktree, created])));
                controller.close();
              };
            },
          });
          return new Response(body, { headers: { "Content-Type": "application/json" } });
        },
        "POST /api/studio/projects/p1/worktrees": () => {
          posted = true;
          return created;
        },
      },
    });

    await user.click(await screen.findByRole("button", { name: "firmware에 새 Worktree" }));
    const dialog = screen.getByRole("dialog", { name: "새 Worktree" });
    await user.type(within(dialog).getByLabelText("새 브랜치 이름"), "feature/y");
    await user.click(within(dialog).getByRole("button", { name: "만들기" }));

    const row = await screen.findByRole("button", { name: "feature/y worktree" });
    await waitFor(() => expect(row).toHaveAttribute("aria-current", "true"));
    releaseList();
    await waitFor(() => expect(screen.getAllByRole("button", { name: /worktree$/ })).toHaveLength(2));
    expect(screen.getByRole("button", { name: "feature/y worktree" })).toHaveAttribute("aria-current", "true");
  });

  it("has the server close the worktree's terminals and reports a folder left behind", async () => {
    const user = userEvent.setup();
    const { calls } = renderStudio(<ProjectSidebar hidden={false} />, {
      routes: {
        ...baseRoutes(),
        "GET /api/studio/terminals": [terminalFixture({ id: "t2", workspace_id: "w2", cwd: worktree.path })],
        "DELETE /api/studio/projects/p1/worktrees/w2": () => removal(worktree.path),
      },
    });

    // Wait for the terminal list (the row shows its running-terminal count).
    await screen.findByRole("button", { name: "feature/x worktree 1" });
    await user.click(screen.getByRole("button", { name: "feature/x 작업" }));
    await user.click(screen.getByRole("menuitem", { name: /Worktree 제거/ }));
    const dialog = screen.getByRole("dialog", { name: "Worktree 제거" });
    expect(within(dialog).getByText(/실행 중인 터미널 1개를 함께 닫습니다/)).toBeInTheDocument();
    await user.click(within(dialog).getByRole("button", { name: "터미널을 닫고 제거" }));

    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(
      await screen.findByText(`Worktree를 제거했지만 폴더가 남아 있습니다: ${worktree.path}`),
    ).toBeInTheDocument();
    const deletes = calls.filter((call) => call.method === "DELETE");
    expect(deletes.map((call) => `${call.path}${call.search}`)).toEqual([
      "/api/studio/projects/p1/worktrees/w2?close_terminals=true",
    ]);
  });

  it("offers closing the terminals (not forcing) when the server reports the worktree in use", async () => {
    const user = userEvent.setup();
    const removals: string[] = [];
    renderStudio(<ProjectSidebar hidden={false} />, {
      routes: {
        ...baseRoutes(),
        "DELETE /api/studio/projects/p1/worktrees/w2": ({ url }: { url: URL }) => {
          removals.push(url.search);
          return url.search.includes("close_terminals=true")
            ? removal()
            : jsonResponse(
                {
                  error: {
                    code: "worktree_in_use",
                    message: "이 Worktree에서 실행 중인 터미널이 2개 있다. 터미널을 닫거나 close_terminals=true로 다시 요청한다.",
                  },
                },
                409,
              );
        },
      },
    });

    await user.click(await screen.findByRole("button", { name: "feature/x 작업" }));
    await user.click(screen.getByRole("menuitem", { name: /Worktree 제거/ }));
    const dialog = screen.getByRole("dialog", { name: "Worktree 제거" });
    await user.click(within(dialog).getByRole("button", { name: "제거" }));

    expect(await within(dialog).findByRole("alert")).toHaveTextContent(
      "이 Worktree에서 실행 중인 터미널이 2개 있어 제거하지 않았습니다.",
    );
    expect(within(dialog).queryByRole("checkbox", { name: /강제로 제거/ })).not.toBeInTheDocument();
    await user.click(within(dialog).getByRole("button", { name: "터미널을 닫고 제거" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(removals).toEqual(["", "?close_terminals=true"]);
  });

});

describe("initials", () => {
  it("derives avatar initials", () => {
    expect(initials("Alex Kim")).toBe("AK");
    expect(initials("alex.kim")).toBe("AK");
    expect(initials("홍길동")).toBe("홍");
    expect(initials("  ")).toBe("?");
  });
});
