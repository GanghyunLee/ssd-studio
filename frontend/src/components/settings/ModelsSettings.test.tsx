import { fireEvent, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it } from "vitest";
import type { ModelEdit } from "../../api";
import { jsonResponse, renderStudio, runtimeFixture, type RouteHandler } from "../../test/harness";
import { SettingsDialog } from "./SettingsDialog";

it("prefetches available providers once and keeps edits through failed refresh and tab changes", async () => {
  const user = userEvent.setup();
  const path = "/api/studio/agent/models/lab";
  const info = (models: ModelEdit[]) => {
    const { catalog } = runtimeFixture("openai", "base", ["base", ...models.filter((m) => m.added).map((m) => m.id)]);
    for (const item of catalog.models) item.label = models.find((m) => m.id === item.id)?.label ?? item.id;
    return { catalog, models, revision: "version1" };
  };
  const save: RouteHandler = ({ body }) => info((body as { models: ModelEdit[] }).models);
  const { calls } = renderStudio(<SettingsDialog onClose={() => {}} />, {
    routes: {
      "GET /api/studio/agent/providers": { providers: [
        { id: "lab", label: "Lab", kind: "openai", available: true },
        { id: "second", label: "Other", kind: "local", available: true },
        { id: "off", label: "Off", kind: "local", available: false },
      ] },
      [`GET ${path}`]: info([]),
      "GET /api/studio/agent/models/second": runtimeFixture("local", "local"),
      [`PUT ${path}`]: save,
      [`POST ${path}`]: () => jsonResponse({ error: { code: "unavailable", message: "연결 실패" } }, 503),
    },
  });
  const reads = () => calls.filter((c) => c.method === "GET" && c.path.includes("/agent/models/")).map((c) => c.path);
  await waitFor(() => expect(reads()).toEqual([path, "/api/studio/agent/models/second"]));
  await user.click(screen.getByRole("tab", { name: "모델" }));
  await user.click(await screen.findByRole("button", { name: "base 수정" }));
  const label = screen.getByLabelText("표시 이름");
  await user.clear(label);
  await user.type(label, "Main");
  await user.click(screen.getByRole("button", { name: "저장" }));
  await user.click(await screen.findByRole("button", { name: "모델 추가" }));
  const id = screen.getByLabelText("모델 ID");
  await user.type(id, "base");
  expect(screen.getByRole("button", { name: "저장" })).toBeDisabled();
  await user.type(id, "-mini");
  await user.click(screen.getByRole("button", { name: "저장" }));
  await screen.findByText("base-mini");
  expect(calls.filter((c) => c.method === "PUT").at(-1)?.body).toEqual({
    kind: "openai", revision: "version1", expected: [{ id: "base", label: "Main", added: false }], models: [
      { id: "base", label: "Main", added: false },
      { id: "base-mini", label: "base-mini", added: true },
    ],
  });
  await user.click(screen.getByRole("button", { name: "새로고침" }));
  await screen.findByText("연결 실패");
  await user.click(screen.getByRole("tab", { name: "일반" }));
  fireEvent.focus(window);
  await user.click(screen.getByRole("tab", { name: "모델" }));
  expect(screen.getByText("Main")).toBeVisible();
  expect(screen.getByText("base-mini")).toBeVisible();
  expect(reads()).toHaveLength(2);
});

it("edits a managed Local LLM in place and shows the saved model IDs", async () => {
  const user = userEvent.setup();
  const file = { id: "lab", path: "lab.yaml", text: "models: [first]" };
  let changed = false;
  const { calls } = renderStudio(<SettingsDialog initialTarget="models" onClose={() => {}} />, {
    routes: {
      "GET /api/studio/agent/providers": { providers: [
        { id: "lab", label: "Lab", kind: "local", available: true, managed: true, local_llm_id: "lab" },
      ] },
      "GET /api/studio/agent/models/lab": () => runtimeFixture("local", changed ? "new" : "first"),
      "GET /api/studio/agent/local-llms/lab": file,
      "PUT /api/studio/agent/local-llms/lab": () => { changed = true; return file; },
    },
  });
  await screen.findByText("first");
  await user.click(screen.getByRole("button", { name: /모델 추가·수정/ }));
  fireEvent.change(await screen.findByRole("textbox", { name: "YAML" }), { target: { value: "models: [new]" } });
  await user.click(screen.getByRole("button", { name: "저장" }));
  await screen.findByText("new");
  expect(calls.find((call) => call.method === "PUT")?.body).toEqual({ text: "models: [new]", expected_text: file.text });
});
