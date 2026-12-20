import { describe, expect, it } from "vitest";
import {
  initialLocalLLMForm,
  localProviders,
  toLocalLLMInput,
  validateLocalLLMForm,
  withServerType,
  type LocalLLMFormValues,
} from "./localLlmForm";

function filled(overrides: Partial<LocalLLMFormValues> = {}): LocalLLMFormValues {
  return { ...initialLocalLLMForm(), label: "Lab", models: "m1", ...overrides };
}

describe("localLlmForm", () => {
  it("refills the default address only while it is untouched", () => {
    const start = initialLocalLLMForm();
    expect(start.base_url).toBe("http://127.0.0.1:11434/v1");
    expect(withServerType(start, "llama.cpp").base_url).toBe("http://127.0.0.1:8080/v1");
    expect(withServerType({ ...start, base_url: "" }, "openai").base_url).toBe("http://127.0.0.1:1234/v1");
    expect(withServerType({ ...start, base_url: "http://gpu:8000/v1" }, "openai").base_url).toBe("http://gpu:8000/v1");
  });

  it("checks names the server refuses", () => {
    expect(validateLocalLLMForm(filled())).toEqual({});
    expect(validateLocalLLMForm(filled({ id: "con" })).id).toMatch(/장치 이름/);
    expect(validateLocalLLMForm(filled({ id: "../x" })).id).toBeDefined();
    expect(validateLocalLLMForm(filled({ api_key_env: "Path" })).api_key_env).toMatch(/시스템 환경 변수/);
    expect(validateLocalLLMForm(filled({ api_key_env: "sk-abc" })).api_key_env).toMatch(/키 값은 적지 않습니다/);
    expect(validateLocalLLMForm(filled({ models: "a\na" })).models).toBeDefined();
    expect(validateLocalLLMForm(filled({ context_window: "1" })).context_window).toBeDefined();
    expect(validateLocalLLMForm(filled({ base_url: "127.0.0.1:11434" })).base_url).toBeDefined();
  });

  it("converts the form to the request body", () => {
    expect(
      toLocalLLMInput(filled({ label: " Lab ", models: " a \n\n b ", context_window: " 4096 ", id: " lab ", api_key_env: "" })),
    ).toEqual({
      label: "Lab",
      id: "lab",
      server_type: "ollama",
      base_url: "http://127.0.0.1:11434/v1",
      models: ["a", "b"],
      context_window: 4096,
      api_key_env: null,
    });
  });

  it("splits managed Local LLMs from providers.yaml ones", () => {
    const providers = [
      { id: "claude", label: "Claude", kind: "claude", available: true, managed: false },
      { id: "local", label: "L", kind: "local", available: true, managed: false },
      { id: "lab", label: "Lab", kind: "local", available: true, managed: true, local_llm_id: "lab" },
    ];
    const { managed, fromFile } = localProviders(providers);
    expect(managed.map((p) => p.id)).toEqual(["lab"]);
    expect(fromFile.map((p) => p.id)).toEqual(["local"]);
  });
});
