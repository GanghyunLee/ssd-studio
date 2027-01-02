import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import type { AgentProvider, AgentProviderCatalog } from "../../api";
import { bootstrapFixture, jsonResponse, renderStudio, type FetchCall } from "../../test/harness";
import { ProvidersSettings } from "./ProvidersSettings";
import { SettingsDialog } from "./SettingsDialog";

const CONFIG_PATH = "C:\\Users\\qa\\AppData\\Local\\SSDStudio\\providers.yaml";
const claude: AgentProvider = { id: "claude", label: "Claude", kind: "claude", available: true, managed: false };
const handWritten: AgentProvider = {
  id: "local",
  label: "손으로 쓴 LLM",
  kind: "local",
  available: false,
  reason: "Local LLM 설정 파일이 없다: C:\\llm.yaml",
  managed: false,
};
const lab: AgentProvider = {
  id: "lab",
  label: "실험실 Ollama",
  kind: "local",
  available: true,
  managed: true,
  local_llm_id: "lab",
};
const LAB_YAML = "label: 실험실 Ollama\ndefault_model: m1\nproviders:\n  ollama:\n    base_url: http://127.0.0.1:11434/v1\n    models: [m1]\n";

function catalogOf(providers: AgentProvider[]): AgentProviderCatalog {
  return { providers, config_path: CONFIG_PATH };
}

function providerLoads(calls: FetchCall[]): number {
  return calls.filter((call) => call.method === "GET" && call.path === "/api/studio/agent/providers").length;
}

function failure(status: number, code: string, message: string): Response {
  return jsonResponse({ error: { code, message } }, status);
}

describe("ProvidersSettings", () => {
  it.each([true, false])("shows the shared delegation setting (%s)", async (enabled) => {
    renderStudio(<ProvidersSettings />, {
      routes: { "GET /api/studio/agent/providers": { ...catalogOf([claude]), auto_delegate: enabled } },
    });
    expect(await screen.findByText(enabled ? /자동 위임 켜짐/ : /자동 위임 꺼짐/)).toBeVisible();
    expect(screen.getByText(`auto_delegate: ${!enabled}`)).toBeVisible();
  });

  it("shows Codex setup help for an edited catalog and reports runtime support in About", async () => {
    const user = userEvent.setup();
    renderStudio(<SettingsDialog initialTarget="providers" onClose={() => {}} />, {
      bootstrap: { ...bootstrapFixture, features: { ...bootstrapFixture.features, codex: true } },
      routes: { "GET /api/studio/agent/providers": catalogOf([claude]) },
    });

    expect(await screen.findByText("- {id: codex, kind: codex}")).toBeVisible();
    expect(screen.getByText("codex login")).toBeVisible();
    expect(screen.getByText(CONFIG_PATH)).toBeVisible();
    const providers = screen.getByRole("list", { name: "Provider 목록" });
    expect(within(providers).getAllByRole("listitem")).toHaveLength(1);
    expect(within(providers).getByText("Claude")).toBeVisible();

    await user.click(screen.getByRole("tab", { name: "정보" }));
    const features = within(screen.getByRole("region", { name: "기능 상태" }));
    expect(features.getByText("Codex 런타임").closest("li")).toHaveTextContent("사용 가능");
    expect(features.getByText("가상 머신 (QEMU)").closest("li")).toHaveTextContent("사용 불가");
  });

  it("lists Local LLMs apart from the read-only providers.yaml entries", async () => {
    renderStudio(<ProvidersSettings />, {
      routes: { "GET /api/studio/agent/providers": catalogOf([claude, handWritten, lab]) },
    });

    const locals = await screen.findByRole("list", { name: "Local LLM 목록" });
    const rows = within(locals).getAllByRole("listitem");
    expect(rows.map((row) => row.textContent)).toEqual([
      expect.stringContaining("실험실 Ollama"),
      expect.stringContaining("손으로 쓴 LLM"),
    ]);
    // Managed: editable. providers.yaml entries: read-only, with their reason.
    expect(within(rows[0]!).getByRole("button", { name: "실험실 Ollama 편집" })).toBeInTheDocument();
    expect(within(rows[0]!).getByRole("button", { name: "실험실 Ollama 삭제" })).toBeInTheDocument();
    expect(within(rows[1]!).getByText("providers.yaml에서 관리")).toBeInTheDocument();
    expect(within(rows[1]!).getByText("사용 불가")).toBeInTheDocument();
    expect(within(rows[1]!).getByText(/설정 파일이 없다/)).toBeInTheDocument();
    expect(within(rows[1]!).queryByRole("button")).toBeNull();

    const others = screen.getByRole("list", { name: "Provider 목록" });
    expect(within(others).getAllByRole("listitem")).toHaveLength(1);
    expect(within(others).getByText("Claude")).toBeInTheDocument();
    expect(screen.getByText(CONFIG_PATH)).toBeInTheDocument();
    expect(screen.queryByText("codex login")).not.toBeInTheDocument();
  });

  it("adds a Local LLM from the form and reloads the provider catalog", async () => {
    const user = userEvent.setup();
    const created: unknown[] = [];
    let providers: AgentProvider[] = [claude];
    const { calls } = renderStudio(<ProvidersSettings />, {
      routes: {
        "GET /api/studio/agent/providers": () => catalogOf(providers),
        "POST /api/studio/agent/local-llms": ({ body }: { body: unknown }) => {
          created.push(body);
          providers = [...providers, { ...lab, id: "lm-studio", label: "LM Studio", local_llm_id: "lm-studio" }];
          return { id: "lm-studio", path: "C:\\data\\local-llms\\lm-studio.yaml", text: "label: LM Studio\n" };
        },
      },
    });

    expect(await screen.findByText("추가한 Local LLM이 없습니다")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Local LLM 추가" }));
    const form = screen.getByRole("form", { name: "새 Local LLM" });
    const address = within(form).getByLabelText("서버 주소");
    expect(address).toHaveValue("http://127.0.0.1:11434/v1");
    // The server kind pre-fills its usual address.
    await user.selectOptions(within(form).getByLabelText("서버 종류"), "llama.cpp");
    expect(address).toHaveValue("http://127.0.0.1:8080/v1");
    await user.selectOptions(within(form).getByLabelText("서버 종류"), "openai");
    expect(address).toHaveValue("http://127.0.0.1:1234/v1");

    await user.type(within(form).getByLabelText("이름"), "LM Studio");
    await user.type(within(form).getByLabelText("모델"), "qwen2.5-7b{Enter}{Enter}llama-3.1-8b");
    await user.type(within(form).getByLabelText(/컨텍스트 길이/), "16384");
    await user.type(within(form).getByLabelText(/API 키 환경 변수/), "LMSTUDIO_KEY");
    const loadsBefore = providerLoads(calls);
    await user.click(within(form).getByRole("button", { name: "추가" }));

    await waitFor(() =>
      expect(created).toEqual([
        {
          label: "LM Studio",
          id: null,
          server_type: "openai",
          base_url: "http://127.0.0.1:1234/v1",
          models: ["qwen2.5-7b", "llama-3.1-8b"],
          context_window: 16384,
          api_key_env: "LMSTUDIO_KEY",
        },
      ]),
    );
    await waitFor(() => expect(screen.queryByRole("form", { name: "새 Local LLM" })).toBeNull());
    // The add button is enabled again once the form is gone, and takes the focus back.
    expect(screen.getByRole("button", { name: "Local LLM 추가" })).toHaveFocus();
    expect(providerLoads(calls)).toBeGreaterThan(loadsBefore);
    const list = await screen.findByRole("list", { name: "Local LLM 목록" });
    expect(within(list).getByText("LM Studio")).toBeInTheDocument();
  });

  it("returns focus to the add button when the add form is cancelled", async () => {
    const user = userEvent.setup();
    renderStudio(<ProvidersSettings />, {
      routes: { "GET /api/studio/agent/providers": catalogOf([lab]) },
    });
    const add = await screen.findByRole("button", { name: "Local LLM 추가" });
    await user.click(add);
    const form = screen.getByRole("form", { name: "새 Local LLM" });
    expect(within(form).getByLabelText("이름")).toHaveFocus();
    await user.click(within(form).getByRole("button", { name: "취소" }));
    expect(add).toBeEnabled();
    expect(add).toHaveFocus();

    await user.click(add);
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("form", { name: "새 Local LLM" })).toBeNull();
    expect(add).toHaveFocus();
  });

  it("keeps a typed address when the server kind changes", async () => {
    const user = userEvent.setup();
    renderStudio(<ProvidersSettings />, {
      routes: { "GET /api/studio/agent/providers": catalogOf([]) },
    });
    await user.click(await screen.findByRole("button", { name: "Local LLM 추가" }));
    const form = screen.getByRole("form", { name: "새 Local LLM" });
    const address = within(form).getByLabelText("서버 주소");
    await user.clear(address);
    await user.type(address, "http://gpu-box:8000/v1");
    await user.selectOptions(within(form).getByLabelText("서버 종류"), "llama.cpp");
    expect(address).toHaveValue("http://gpu-box:8000/v1");
  });

  it("validates the form and shows the server's 409 and 422 errors", async () => {
    const user = userEvent.setup();
    const answers = [
      failure(409, "provider_exists", "이미 다른 Provider가 쓰는 id다: claude"),
      failure(422, "invalid_request", "Local LLM 설정 오류 — Invalid local LLM configuration."),
    ];
    const { calls } = renderStudio(<ProvidersSettings />, {
      routes: {
        "GET /api/studio/agent/providers": catalogOf([claude]),
        "POST /api/studio/agent/local-llms": () => answers.shift(),
      },
    });
    await user.click(await screen.findByRole("button", { name: "Local LLM 추가" }));
    const form = screen.getByRole("form", { name: "새 Local LLM" });

    // Client-side checks first: nothing is sent.
    await user.click(within(form).getByRole("button", { name: "추가" }));
    expect(within(form).getByText("이름을 입력하세요.")).toBeInTheDocument();
    expect(within(form).getByText("모델 ID를 한 줄에 하나씩 입력하세요.")).toBeInTheDocument();
    await user.type(within(form).getByLabelText(/API 키 환경 변수/), "sk-123");
    expect(within(form).getByText(/키 값은 적지 않습니다/)).toBeInTheDocument();
    expect(calls.some((call) => call.method === "POST")).toBe(false);

    await user.clear(within(form).getByLabelText(/API 키 환경 변수/));
    await user.type(within(form).getByLabelText("이름"), "중복");
    await user.type(within(form).getByLabelText("모델"), "m1");
    await user.type(within(form).getByLabelText(/^Provider ID/), "claude");
    await user.click(within(form).getByRole("button", { name: "추가" }));
    // 409: shown on the id field, which takes the focus (the busy 추가 button had it).
    const idField = within(form).getByLabelText(/^Provider ID/);
    await waitFor(() => expect(idField).toHaveAttribute("aria-invalid", "true"));
    expect(within(form).getByText("이미 다른 Provider가 쓰는 id다: claude")).toBeInTheDocument();
    expect(idField).toHaveFocus();

    await user.clear(idField);
    const submit = within(form).getByRole("button", { name: "추가" });
    await user.click(submit);
    expect(await within(form).findByText(/Local LLM 설정 오류/)).toBeInTheDocument();
    expect(screen.getByRole("form", { name: "새 Local LLM" })).toBeInTheDocument();
    // Any other error is shown under the form; focus goes back to 추가 once it is enabled.
    await waitFor(() => expect(submit).toHaveFocus());
  });

  it("edits the YAML of a managed Local LLM and shows validation errors inline", async () => {
    const user = userEvent.setup();
    const saved: unknown[] = [];
    const answers: Array<Response | null> = [
      failure(422, "invalid_request", "YAML 문법 오류 (3번째 줄)."),
      null,
    ];
    const { calls } = renderStudio(<ProvidersSettings />, {
      routes: {
        "GET /api/studio/agent/providers": catalogOf([lab]),
        "GET /api/studio/agent/local-llms/lab": {
          id: "lab",
          path: "C:\\data\\local-llms\\lab.yaml",
          text: LAB_YAML,
        },
        "PUT /api/studio/agent/local-llms/lab": ({ body }: { body: unknown }) => {
          saved.push(body);
          const answer = answers.shift();
          return answer ?? { id: "lab", path: "C:\\data\\local-llms\\lab.yaml", ...(body as object) };
        },
      },
    });

    await user.click(await screen.findByRole("button", { name: "실험실 Ollama 편집" }));
    const editor = screen.getByRole("form", { name: "실험실 Ollama 편집" });
    // The editor replaces the row, so it names the Local LLM itself.
    const heading = within(editor).getByRole("heading", { name: /실험실 Ollama/ });
    expect(heading).toHaveTextContent("실험실 Ollama");
    expect(heading).toHaveTextContent("lab");
    const yaml = await within(editor).findByLabelText("YAML");
    expect(yaml).toHaveValue(LAB_YAML);
    expect(within(editor).getByText(/local-llm\.example\.yaml/)).toBeInTheDocument();
    expect(within(editor).getByText("C:\\data\\local-llms\\lab.yaml")).toBeInTheDocument();

    await user.clear(yaml);
    await user.type(yaml, "label: [["); // "[[" types a literal "["
    await user.click(within(editor).getByRole("button", { name: "저장" }));
    const message = await within(editor).findByText("YAML 문법 오류 (3번째 줄).");
    expect(yaml).toHaveValue("label: [");
    // Shown on the YAML field, which takes the focus (the busy 저장 button had it).
    expect(yaml).toHaveAttribute("aria-invalid", "true");
    expect(yaml.getAttribute("aria-describedby")?.split(" ")).toContain(message.id);
    expect(yaml).toHaveFocus();

    await user.clear(yaml);
    await user.type(yaml, "label: 고침");
    const loadsBefore = providerLoads(calls);
    await user.click(within(editor).getByRole("button", { name: "저장" }));
    await waitFor(() => expect(screen.queryByRole("form", { name: "실험실 Ollama 편집" })).toBeNull());
    expect(saved).toEqual([
      { text: "label: [", expected_text: LAB_YAML },
      { text: "label: 고침", expected_text: LAB_YAML },
    ]);
    expect(providerLoads(calls)).toBeGreaterThan(loadsBefore);
    // Focus returns to the item's own 편집 button.
    expect(screen.getByRole("button", { name: "실험실 Ollama 편집" })).toHaveFocus();
  });

  it("cancels editing without saving", async () => {
    const user = userEvent.setup();
    const { calls } = renderStudio(<ProvidersSettings />, {
      routes: {
        "GET /api/studio/agent/providers": catalogOf([lab]),
        "GET /api/studio/agent/local-llms/lab": { id: "lab", path: "C:\\x\\lab.yaml", text: LAB_YAML },
      },
    });
    await user.click(await screen.findByRole("button", { name: "실험실 Ollama 편집" }));
    const editor = screen.getByRole("form", { name: "실험실 Ollama 편집" });
    await within(editor).findByLabelText("YAML");
    await user.click(within(editor).getByRole("button", { name: "취소" }));
    expect(screen.queryByRole("form", { name: "실험실 Ollama 편집" })).toBeNull();
    expect(calls.some((call) => call.method === "PUT")).toBe(false);
    expect(screen.getByRole("button", { name: "실험실 Ollama 편집" })).toHaveFocus();
  });

  it("deletes a managed Local LLM after confirmation", async () => {
    const user = userEvent.setup();
    let providers: AgentProvider[] = [claude, lab];
    const deleted: string[] = [];
    renderStudio(<ProvidersSettings />, {
      routes: {
        "GET /api/studio/agent/providers": () => catalogOf(providers),
        "DELETE /api/studio/agent/local-llms/lab": ({ url }: { url: URL }) => {
          deleted.push(url.pathname);
          providers = [claude];
          return new Response(null, { status: 204 });
        },
      },
    });

    await user.click(await screen.findByRole("button", { name: "실험실 Ollama 삭제" }));
    const dialog = screen.getByRole("dialog", { name: "Local LLM 삭제" });
    expect(within(dialog).getByText(/대화 기록은 지우지 않습니다/)).toBeInTheDocument();
    expect(deleted).toEqual([]);
    await user.click(within(dialog).getByRole("button", { name: "삭제" }));

    await waitFor(() => expect(deleted).toEqual(["/api/studio/agent/local-llms/lab"]));
    expect(await screen.findByText("추가한 Local LLM이 없습니다")).toBeInTheDocument();
    expect(screen.queryByRole("dialog", { name: "Local LLM 삭제" })).toBeNull();
    expect(screen.getByRole("button", { name: "Local LLM 추가" })).toHaveFocus();
  });

  it("moves focus to a neighbouring item after a delete, and back to 삭제 on cancel", async () => {
    const user = userEvent.setup();
    const managed = (id: string, label: string): AgentProvider => ({ ...lab, id, label, local_llm_id: id });
    let providers: AgentProvider[] = [managed("a", "가"), managed("b", "나"), managed("c", "다")];
    const deleteRoute = (id: string) => () => {
      providers = providers.filter((provider) => provider.id !== id);
      return new Response(null, { status: 204 });
    };
    renderStudio(<ProvidersSettings />, {
      routes: {
        "GET /api/studio/agent/providers": () => catalogOf(providers),
        "DELETE /api/studio/agent/local-llms/a": deleteRoute("a"),
        "DELETE /api/studio/agent/local-llms/b": deleteRoute("b"),
        "DELETE /api/studio/agent/local-llms/c": deleteRoute("c"),
      },
    });

    async function remove(label: string) {
      await user.click(screen.getByRole("button", { name: `${label} 삭제` }));
      const dialog = screen.getByRole("dialog", { name: "Local LLM 삭제" });
      await user.click(within(dialog).getByRole("button", { name: "삭제" }));
      await waitFor(() => expect(screen.queryByText(label)).toBeNull());
    }

    const cancelled = await screen.findByRole("button", { name: "나 삭제" });
    await user.click(cancelled);
    await user.click(within(screen.getByRole("dialog", { name: "Local LLM 삭제" })).getByRole("button", { name: "취소" }));
    expect(cancelled).toHaveFocus();

    await remove("나"); // middle: the next item
    expect(screen.getByRole("button", { name: "다 편집" })).toHaveFocus();
    await remove("다"); // last: the previous item
    expect(screen.getByRole("button", { name: "가 편집" })).toHaveFocus();
    await remove("가"); // none left: the add button
    expect(screen.getByRole("button", { name: "Local LLM 추가" })).toHaveFocus();
  });

  it("disables the other entry points while the add form or an editor is open", async () => {
    const user = userEvent.setup();
    const gpu: AgentProvider = { ...lab, id: "gpu", label: "GPU 서버", local_llm_id: "gpu" };
    renderStudio(<ProvidersSettings />, {
      routes: {
        "GET /api/studio/agent/providers": catalogOf([lab, gpu]),
        "GET /api/studio/agent/local-llms/lab": { id: "lab", path: "C:\\x\\lab.yaml", text: LAB_YAML },
      },
    });
    const entryPoints = (...names: string[]) => names.map((name) => screen.getByRole("button", { name }));
    const all = ["Local LLM 추가", "실험실 Ollama 편집", "실험실 Ollama 삭제", "GPU 서버 편집", "GPU 서버 삭제"];

    const add = await screen.findByRole("button", { name: "Local LLM 추가" });
    await user.click(add);
    // Opening another form would drop what was typed.
    for (const button of entryPoints(...all)) expect(button).toBeDisabled();
    await user.click(within(screen.getByRole("form", { name: "새 Local LLM" })).getByRole("button", { name: "취소" }));
    for (const button of entryPoints(...all)) expect(button).toBeEnabled();
    expect(add).toHaveFocus();

    await user.click(screen.getByRole("button", { name: "실험실 Ollama 편집" }));
    const editor = screen.getByRole("form", { name: "실험실 Ollama 편집" });
    expect(await within(editor).findByLabelText("YAML")).toHaveFocus();
    for (const button of entryPoints("Local LLM 추가", "GPU 서버 편집", "GPU 서버 삭제")) expect(button).toBeDisabled();
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("form", { name: "실험실 Ollama 편집" })).toBeNull();
    for (const button of entryPoints(...all)) expect(button).toBeEnabled();
    expect(screen.getByRole("button", { name: "실험실 Ollama 편집" })).toHaveFocus();
  });

  it("closes the editor when its file disappears in a reload", async () => {
    const user = userEvent.setup();
    const gpu: AgentProvider = { ...lab, id: "gpu", label: "GPU 서버", local_llm_id: "gpu" };
    let providers: AgentProvider[] = [lab, gpu];
    renderStudio(<ProvidersSettings />, {
      routes: {
        "GET /api/studio/agent/providers": () => catalogOf(providers),
        "GET /api/studio/agent/local-llms/lab": { id: "lab", path: "C:\\x\\lab.yaml", text: LAB_YAML },
      },
    });
    await user.click(await screen.findByRole("button", { name: "실험실 Ollama 편집" }));
    await within(screen.getByRole("form", { name: "실험실 Ollama 편집" })).findByLabelText("YAML");

    providers = [gpu]; // Deleted elsewhere (another window, or by hand).
    const reload = screen.getByRole("button", { name: "다시 불러오기" });
    await user.click(reload);
    await waitFor(() => expect(screen.queryByRole("form", { name: "실험실 Ollama 편집" })).toBeNull());
    await waitFor(() => expect(screen.getByRole("button", { name: "Local LLM 추가" })).toBeEnabled());
    expect(screen.getByRole("button", { name: "GPU 서버 편집" })).toBeEnabled();
    // Focus was on the reload button, not in the editor, so it stays there.
    expect(reload).toHaveFocus();
  });

  it("does not offer edit or delete for a managed file without an addressable id", async () => {
    const badName: AgentProvider = {
      id: "managed-1",
      label: "Local LLM",
      kind: "local",
      available: false,
      reason: "파일 이름을 Provider id로 쓸 수 없다: C:\\data\\local-llms\\bad name.yaml",
      managed: true,
    };
    renderStudio(<ProvidersSettings />, {
      routes: { "GET /api/studio/agent/providers": catalogOf([badName]) },
    });
    const list = await screen.findByRole("list", { name: "Local LLM 목록" });
    expect(within(list).getByText(/파일 이름을 Provider id로 쓸 수 없다/)).toBeInTheDocument();
    expect(within(list).queryByRole("button")).toBeNull();
  });
});
