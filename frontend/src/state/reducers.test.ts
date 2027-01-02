import { describe, expect, it } from "vitest";
import { environmentFixture, terminalFixture } from "../test/harness";
import { groupEnvironments } from "../components/terminal/environment";
import { parsePreferences } from "./preferences";
import {
  initialSelection,
  parseSelection,
  pickActiveTerminal,
  selectionReducer,
  terminalScope,
} from "./selectionReducer";
import { initialTerminalsState, terminalsForWorkspace, terminalsReducer } from "./terminalsReducer";

describe("terminalsReducer", () => {
  const a = terminalFixture({ id: "a" });
  const b = terminalFixture({ id: "b", title: "WSL" });

  it("shares unchanged snapshots across REST and socket updates without losing changes", () => {
    const current = { ...a, state_version: 3 };
    const loaded = terminalsReducer(initialTerminalsState, { type: "loaded", terminals: [current, b] });
    const reload = (terminals: typeof loaded.terminals) =>
      terminalsReducer(loaded, { type: "loaded", terminals: structuredClone(terminals) });
    expect(reload([current, b])).toBe(loaded);
    expect(reload([{ ...current, state_version: 2 }, b])).toBe(loaded);
    expect(reload([b, current]).terminals).toEqual([b, current]);
    const changed = { ...current, environment: { ...a.environment, label: "updated" } };
    const next = reload([changed, b]);
    expect(next.terminals[0]).toEqual(changed);
    expect(next.terminals[1]).toBe(b);
    expect(terminalsReducer(next, { type: "upserted", terminal: current }).terminals[0]).toBe(current);
    const failed = terminalsReducer(loaded, { type: "failed", error: "offline" });
    expect(terminalsReducer(failed, { type: "loaded", terminals: [current, b] }).error).toBeNull();
  });

  it("replaces the list on load and keeps it on a later failure", () => {
    const loaded = terminalsReducer(initialTerminalsState, { type: "loaded", terminals: [a, b] });
    expect(loaded).toMatchObject({ status: "ready", terminals: [a, b] });
    const failed = terminalsReducer(loaded, { type: "failed", error: new Error("x") });
    expect(failed.status).toBe("ready");
    expect(failed.terminals).toEqual([a, b]);
    expect(terminalsReducer(initialTerminalsState, { type: "failed", error: "x" }).status).toBe("error");
  });

  it("upserts state snapshots in place and appends new sessions", () => {
    const loaded = terminalsReducer(initialTerminalsState, { type: "loaded", terminals: [a, b] });
    const agent = { ...a, controller: "agent" as const, agent_command: "make test" };
    const updated = terminalsReducer(loaded, { type: "upserted", terminal: agent });
    expect(updated.terminals).toEqual([agent, b]);
    expect(terminalsReducer(updated, { type: "upserted", terminal: { ...agent } })).toBe(updated);
    const c = terminalFixture({ id: "c" });
    expect(terminalsReducer(updated, { type: "upserted", terminal: c }).terminals.map((t) => t.id)).toEqual(["a", "b", "c"]);
  });

  it("removes sessions", () => {
    const loaded = terminalsReducer(initialTerminalsState, { type: "loaded", terminals: [a, b] });
    expect(terminalsReducer(loaded, { type: "removed", terminalId: "a" }).terminals).toEqual([b]);
    expect(terminalsReducer(loaded, { type: "removed", terminalId: "zz" })).toBe(loaded);
  });

  it("shows a workspace's sessions plus sessions without a workspace", () => {
    const own = terminalFixture({ id: "own", workspace_id: "w1" });
    const other = terminalFixture({ id: "other", workspace_id: "w2" });
    const free = terminalFixture({ id: "free", workspace_id: null });
    expect(terminalsForWorkspace([own, other, free], "w1").map((t) => t.id)).toEqual(["own", "free"]);
    expect(terminalsForWorkspace([own, other, free], null).map((t) => t.id)).toEqual(["free"]);
    // Once every workspace list is known, sessions of a removed workspace stay reachable everywhere.
    const known = new Set(["w1"]);
    expect(terminalsForWorkspace([own, other, free], "w1", known).map((t) => t.id)).toEqual(["own", "other", "free"]);
    expect(terminalsForWorkspace([own, other, free], null, known).map((t) => t.id)).toEqual(["other", "free"]);
  });
});

describe("selectionReducer", () => {
  it("ignores delayed cleanup from a different project with the same workspace ID", () => {
    const current = selectionReducer(initialSelection, { type: "selectWorkspace", projectId: "p2", workspaceId: "w1" });
    expect(selectionReducer(current, { type: "clearWorkspace", projectId: "p1", workspaceId: "w1" })).toBe(current);
  });

  it("selects workspaces and remembers the terminal per workspace", () => {
    let state = selectionReducer(initialSelection, { type: "selectWorkspace", projectId: "p1", workspaceId: "w1" });
    state = selectionReducer(state, { type: "selectTerminal", scope: terminalScope("w1"), terminalId: "t1" });
    state = selectionReducer(state, { type: "selectTerminal", scope: terminalScope(null), terminalId: "t9" });
    expect(state).toMatchObject({ projectId: "p1", workspaceId: "w1", terminalByScope: { w1: "t1", "": "t9" } });
    expect(selectionReducer(state, { type: "selectWorkspace", projectId: "p1", workspaceId: "w1" })).toBe(state);
  });

  it("toggles and expands projects", () => {
    let state = selectionReducer(initialSelection, { type: "toggleProject", projectId: "p1" });
    expect(state.collapsedProjects).toEqual(["p1"]);
    state = selectionReducer(state, { type: "expandProject", projectId: "p1" });
    expect(state.collapsedProjects).toEqual([]);
  });

  it("forgets an unregistered project", () => {
    let state = selectionReducer(initialSelection, { type: "selectWorkspace", projectId: "p1", workspaceId: "w1" });
    state = selectionReducer(state, { type: "toggleProject", projectId: "p1" });
    state = selectionReducer(state, { type: "forgetProject", projectId: "p1" });
    expect(state).toMatchObject({ projectId: null, workspaceId: null, collapsedProjects: [] });
  });

  it("picks the remembered terminal or falls back to the first", () => {
    const one = terminalFixture({ id: "1" });
    const two = terminalFixture({ id: "2" });
    expect(pickActiveTerminal([one, two], "2")).toBe(two);
    expect(pickActiveTerminal([one, two], "gone")).toBe(one);
    expect(pickActiveTerminal([], "2")).toBeNull();
  });

  it("parses stored selections defensively", () => {
    expect(parseSelection(null)).toBeNull();
    expect(parseSelection({ projectId: "p1", workspaceId: 5, terminalByScope: { w1: "t", bad: 3 }, collapsedProjects: ["a", 1] })).toEqual({
      projectId: null,
      workspaceId: null,
      terminalByScope: { w1: "t" },
      collapsedProjects: ["a"],
    });
  });
});

describe("parsePreferences", () => {
  it("keeps valid values and defaults the rest", () => {
    const valid = { theme: "light", terminalFontSize: 15, mouseGestures: false, completionNotifications: false };
    expect(parsePreferences(valid)).toEqual(valid);
    expect(parsePreferences({ theme: "light", terminalFontSize: 15 }))
      .toEqual({ ...valid, mouseGestures: true, completionNotifications: true });
    expect(parsePreferences({ theme: "neon", terminalFontSize: 200, mouseGestures: "true" }))
      .toEqual({ theme: "dark", terminalFontSize: 13, mouseGestures: true, completionNotifications: true });
    expect(parsePreferences("x")).toBeNull();
  });
});

describe("groupEnvironments", () => {
  it("groups by location in local, WSL, remote order", () => {
    const groups = groupEnvironments([
      environmentFixture({ id: "ssh:lab", kind: "ssh", location: "remote", label: "lab" }),
      environmentFixture({ id: "cmd", kind: "cmd", label: "CMD" }),
      environmentFixture({ id: "wsl:Ubuntu", kind: "wsl", location: "wsl", label: "Ubuntu" }),
      environmentFixture({ id: "powershell" }),
    ]);
    expect(groups.map((group) => [group.location, group.environments.map((e) => e.id)])).toEqual([
      ["local", ["cmd", "powershell"]],
      ["wsl", ["wsl:Ubuntu"]],
      ["remote", ["ssh:lab"]],
    ]);
  });
});
