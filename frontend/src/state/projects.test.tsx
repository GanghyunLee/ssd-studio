import { act, waitFor } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { projectFixture, renderStudio, workspaceFixture } from "../test/harness";
import { useProjects } from "./projects";

it("keeps unchanged workspace refreshes out of subscribers but publishes a new revision", async () => {
  const rendered = vi.fn();
  let reload!: ReturnType<typeof useProjects>["reloadWorkspaces"];
  let revision = 1;
  function Tree() {
    const { workspaces, reloadWorkspaces } = useProjects();
    reload = reloadWorkspaces;
    rendered(workspaces.p1?.data?.[0]?.path_revision);
    return null;
  }
  renderStudio(<Tree />, { routes: {
    "GET /api/studio/projects": [projectFixture()],
    "GET /api/studio/projects/p1/workspaces": () => [workspaceFixture({ path_revision: revision })],
  } });
  await waitFor(() => expect(rendered).toHaveBeenCalledWith(1));
  rendered.mockClear();
  await act(async () => { await reload("p1", "background"); });
  expect(rendered).not.toHaveBeenCalled();
  revision++;
  await act(async () => { await reload("p1", "background"); });
  expect(rendered).toHaveBeenCalledWith(2);
});
