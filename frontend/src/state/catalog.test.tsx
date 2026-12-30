import { act, waitFor } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { FakeWebSocket, renderStudio } from "../test/harness";
import { useAgentProviders, useBootstrap, useEnvironments, useRefreshEnvironments } from "./catalog";
import { useDiskLists } from "./disks";
import { useStudioEvents } from "./events";

it("updates only subscribers of the changed catalog and still delivers socket events", async () => {
  const boot = vi.fn(), environments = vi.fn(), providers = vi.fn(), listener = vi.fn();
  function Shell() {
    boot(useBootstrap());
    useStudioEvents(["environments_changed"], listener);
    return null;
  }
  function Environments() {
    environments(useEnvironments().status);
    return null;
  }
  function Providers() {
    providers(useAgentProviders().status);
    return null;
  }
  renderStudio(<><Shell /><Environments /><Providers /></>, { routes: {} });
  await waitFor(() => expect(providers).toHaveBeenCalledWith("ready"));
  const socket = FakeWebSocket.last();
  await act(async () => socket.open());
  expect(listener).toHaveBeenCalledWith(null);
  providers.mockClear();
  environments.mockClear();
  await act(async () => socket.receive({ type: "environments_changed" }));
  expect(listener).toHaveBeenCalledTimes(2);
  expect(environments).toHaveBeenCalledWith("ready");
  expect(providers).not.toHaveBeenCalled();
  expect(boot).toHaveBeenCalledTimes(1);
});

it("starts one lookup per PC in StrictMode and cancels all dashboard reads when closed", async () => {
  function Dashboard() {
    const { refresh } = useDiskLists(["a", "b", "a"], { compare: true });
    return <button onClick={() => refresh("a")}>Refresh</button>;
  }
  const pending = () => new Promise(() => {});
  const { calls, unmount, getByRole } = renderStudio(<Dashboard />, { reactStrictMode: true, routes: {
    "GET /api/studio/environments/a/disks": pending,
    "GET /api/studio/environments/b/disks": pending,
  } });
  await act(async () => {});
  const reads = () => calls.filter((call) => call.path.endsWith("/disks"));
  expect(reads()).toHaveLength(2);
  await act(async () => getByRole("button", { name: "Refresh" }).click());
  await act(async () => FakeWebSocket.last().receive({ type: "disks_changed", machine: "local" }));
  expect(reads()).toHaveLength(5);
  expect(reads().every((call) => call.signal?.aborted === false)).toBe(true);
  unmount();
  expect(reads().every((call) => call.signal?.aborted)).toBe(true);
});

it("shares concurrent detection and allows another refresh once it settles", async () => {
  let refresh!: () => Promise<void>;
  function Menu() {
    refresh = useRefreshEnvironments();
    return null;
  }
  const { calls } = renderStudio(<Menu />, { routes: {} });
  await act(async () => {});
  calls.length = 0;
  await act(async () => { await Promise.all([refresh(), refresh()]); });
  await act(async () => { await refresh(); });
  expect(calls.filter(c => c.path.endsWith("/environments")).map(c => c.search))
    .toEqual(["?refresh=true", "", "?refresh=true", ""]);
});
