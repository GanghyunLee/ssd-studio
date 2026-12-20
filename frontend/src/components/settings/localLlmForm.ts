import type { AgentProvider, LocalLLMInput, LocalLLMServerType } from "../../api";

/** Server kinds offered by the add form, each with the address its server listens on by default. */
export const SERVER_TYPES: { value: LocalLLMServerType; label: string; baseUrl: string }[] = [
  { value: "ollama", label: "Ollama", baseUrl: "http://127.0.0.1:11434/v1" },
  { value: "llama.cpp", label: "llama.cpp (llama-server)", baseUrl: "http://127.0.0.1:8080/v1" },
  { value: "openai", label: "OpenAI 호환 (LM Studio, vLLM 등)", baseUrl: "http://127.0.0.1:1234/v1" },
];

const PROVIDER_ID = /^[A-Za-z0-9][A-Za-z0-9_-]{0,39}$/;
/** Windows device names cannot be file names (the id names `<id>.yaml` and the chat history DB). */
const DEVICE_NAME = /^(con|prn|aux|nul|com[0-9]|lpt[0-9])$/i;
const ENV_NAME = /^[A-Za-z_][A-Za-z0-9_]*$/;
/**
 * Variables the server refuses as `api_key_env`: key protection removes the named variable from
 * every terminal until the server restarts (same list as `local_llms._SYSTEM_ENV`).
 */
const SYSTEM_ENV = new Set(
  [
    "PATH", "PATHEXT", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "HOME", "USERPROFILE", "HOMEDRIVE",
    "HOMEPATH", "TEMP", "TMP", "TMPDIR", "APPDATA", "LOCALAPPDATA", "PROGRAMDATA", "PROGRAMFILES", "USERNAME",
    "USER", "LOGNAME", "SHELL", "LANG", "TERM", "PSMODULEPATH", "WSLENV", "SSH_AUTH_SOCK",
  ],
);

/** Form state as typed; converted by `toLocalLLMInput`. */
export interface LocalLLMFormValues {
  label: string;
  server_type: LocalLLMServerType;
  base_url: string;
  /** One model id per line; the first is the default model. */
  models: string;
  context_window: string;
  api_key_env: string;
  id: string;
}

export type LocalLLMFormErrors = Partial<Record<keyof LocalLLMFormValues, string>>;

export function defaultBaseUrl(serverType: LocalLLMServerType): string {
  return SERVER_TYPES.find((type) => type.value === serverType)?.baseUrl ?? "";
}

export function initialLocalLLMForm(): LocalLLMFormValues {
  return {
    label: "",
    server_type: "ollama",
    base_url: defaultBaseUrl("ollama"),
    models: "",
    context_window: "",
    api_key_env: "",
    id: "",
  };
}

/** Switching the server kind refills the address unless the user typed their own. */
export function withServerType(values: LocalLLMFormValues, serverType: LocalLLMServerType): LocalLLMFormValues {
  const typed = values.base_url.trim();
  const untouched = typed === "" || SERVER_TYPES.some((type) => type.baseUrl === typed);
  return { ...values, server_type: serverType, base_url: untouched ? defaultBaseUrl(serverType) : values.base_url };
}

export function modelLines(models: string): string[] {
  return models
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter((line) => line !== "");
}

export function validateLocalLLMForm(values: LocalLLMFormValues): LocalLLMFormErrors {
  const errors: LocalLLMFormErrors = {};
  if (!values.label.trim()) errors.label = "이름을 입력하세요.";
  const url = values.base_url.trim();
  if (!url) errors.base_url = "서버 주소를 입력하세요.";
  else if (!/^https?:\/\/\S+$/i.test(url)) errors.base_url = "http:// 또는 https://로 시작하는 주소를 입력하세요.";
  const models = modelLines(values.models);
  if (models.length === 0) errors.models = "모델 id를 한 줄에 하나씩 입력하세요.";
  else if (new Set(models).size !== models.length) errors.models = "같은 모델이 두 번 있습니다.";
  const context = values.context_window.trim();
  if (context && (!/^\d+$/.test(context) || Number(context) < 2)) errors.context_window = "2 이상의 정수";
  const env = values.api_key_env.trim();
  if (env && !ENV_NAME.test(env)) {
    errors.api_key_env = "환경 변수 이름(영문자·숫자·_)을 입력하세요. 키 값은 적지 않습니다.";
  } else if (SYSTEM_ENV.has(env.toUpperCase())) {
    errors.api_key_env = "PATH 같은 시스템 환경 변수는 쓸 수 없습니다. 키를 담을 변수를 따로 만드세요.";
  }
  const id = values.id.trim();
  if (id && !PROVIDER_ID.test(id)) errors.id = "영문자·숫자로 시작하고 영문자·숫자·_·-만, 40자 이하";
  else if (DEVICE_NAME.test(id)) errors.id = "Windows 장치 이름(CON, NUL, COM1 등)은 쓸 수 없습니다.";
  return errors;
}

export function toLocalLLMInput(values: LocalLLMFormValues): LocalLLMInput {
  const context = values.context_window.trim();
  return {
    label: values.label.trim(),
    id: values.id.trim() || null,
    server_type: values.server_type,
    base_url: values.base_url.trim(),
    models: modelLines(values.models),
    context_window: context ? Number(context) : null,
    api_key_env: values.api_key_env.trim() || null,
  };
}

/** Local LLM providers: managed ones (editable here) first, then `providers.yaml` `local` entries. */
export function localProviders(providers: readonly AgentProvider[]): {
  managed: AgentProvider[];
  fromFile: AgentProvider[];
} {
  return {
    managed: providers.filter((provider) => provider.managed),
    fromFile: providers.filter((provider) => !provider.managed && provider.kind === "local"),
  };
}
