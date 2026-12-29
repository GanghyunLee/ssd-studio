import {
  ChatChip,
  RuntimePicker,
  useRuntimeOptions,
  type AgentClient,
  type RunOptions,
  type RuntimePickerFocus,
  type RuntimeProviderSwitch,
  type UseRuntimeOptionsResult,
} from "@agent-loom/chat-ui";
import { RotateCw, Sparkles } from "lucide-react";
import { useEffect, useLayoutEffect, useMemo, useRef, type ReactNode } from "react";
import type { AgentProvider } from "../../api";
import { useProviderModels } from "../../state/catalog";
import { useModelSnapshot } from "../../state/providerModels";

/** Where chat-ui's `useRuntimeOptions` keeps a provider's model selection. */
export function runOptionsStorageKey(providerId: string): string {
  return `ssd-studio.run-options.${providerId}`;
}

const asText = (value: unknown) => (typeof value === "string" ? value : undefined);
const asFlag = (value: unknown) => (typeof value === "boolean" ? value : undefined);

/**
 * How each saved run option is read; `undefined` means not chosen. Every `RunOptions` field must
 * be here (a field chat-ui adds fails to compile until it is), and the fields compared below come
 * from the same map. Mapped over `Required<RunOptions>` rather than with `-?` so that
 * `RUN_OPTION_READERS[field]` keeps its per-field type for a generic `field`.
 */
type RunOptionReaders = { [K in keyof Required<RunOptions>]: (value: unknown) => RunOptions[K] | undefined };
const RUN_OPTION_READERS: RunOptionReaders = {
  model: asText,
  effort: asText,
  permission_mode: asText,
  auth: asText,
  fast: asFlag,
  thinking: asFlag,
};
const RUN_OPTION_FIELDS = Object.keys(RUN_OPTION_READERS) as readonly (keyof RunOptions)[];

function readRunOption<K extends keyof RunOptions>(target: Partial<RunOptions>, field: K, value: unknown): void {
  target[field] = RUN_OPTION_READERS[field](value);
}

/**
 * The saved selection as a complete patch (unset fields `undefined`), read like chat-ui does:
 * anything unreadable or malformed counts as not chosen, and so does `null` (chat-ui also treats
 * a `null` field as not chosen).
 */
function readStoredRunOptions(storageKey: string): Partial<RunOptions> {
  let parsed: Record<string, unknown> = {};
  try {
    const value: unknown = JSON.parse(window.localStorage.getItem(storageKey) ?? "null");
    if (typeof value === "object" && value !== null && !Array.isArray(value)) parsed = value as Record<string, unknown>;
  } catch {
    // Unreadable: nothing chosen.
  }
  const stored: Partial<RunOptions> = {};
  for (const field of RUN_OPTION_FIELDS) readRunOption(stored, field, parsed[field]);
  return stored;
}

function sameSelection(a: Partial<RunOptions>, b: Partial<RunOptions>): boolean {
  return RUN_OPTION_FIELDS.every((field) => (a[field] ?? null) === (b[field] ?? null));
}

/** Synchronize the provider catalog and persisted options across visible and hidden panels. */
export function useAgentRuntime({
  client, storageKey, provider, active, runtimeBusy, isolated,
}: {
  client: AgentClient;
  storageKey: string;
  provider: AgentProvider;
  active: boolean;
  runtimeBusy: boolean;
  isolated: boolean;
}) {
  const runtime = useRuntimeOptions({ client, storageKey });
  const { reload, selection, setOptions } = runtime;

  const models = useProviderModels(provider.id);
  const { version, data, error } = useModelSnapshot(models);
  const waitingForMount = Boolean(data?.previous_mounts?.length);
  useEffect(() => {
    if (!active || !waitingForMount) return;
    const timer = window.setInterval(() => {
      void models.checkMounts().catch(() => { /* Retry a transient failure on the next tick. */ });
    }, 3000);
    return () => window.clearInterval(timer);
  }, [active, waitingForMount, models]);
  const loaded = useRef(runtimeBusy ? -1 : version);
  useEffect(() => {
    if (!active || runtimeBusy || loaded.current === version) return;
    loaded.current = version;
    reload();
  }, [active, runtimeBusy, version, reload]);

  const lastCatalog = useRef(runtime.catalog);
  useLayoutEffect(() => {
    const next = runtime.catalog;
    if (provider.kind !== "local" || !active || !next || next === lastCatalog.current) return;
    const previous = lastCatalog.current;
    lastCatalog.current = next;
    const oldDefault = previous?.defaults.model;
    const removed = selection.model && !next.models.some((model) => model.id === selection.model);
    const followedDefault = oldDefault && oldDefault !== next.defaults.model &&
      (!selection.model || selection.model === oldDefault);
    if (removed || followedDefault) {
      setOptions({ model: undefined, effort: undefined, thinking: undefined, fast: undefined });
    }
  }, [active, provider.kind, runtime.catalog, selection, setOptions]);

  // Another panel of the same provider may have changed the model while this one was hidden.
  const selectionRef = useRef(selection);
  useEffect(() => {
    selectionRef.current = selection;
  });
  useEffect(() => {
    if (!active) return;
    const stored = readStoredRunOptions(storageKey);
    if (!sameSelection(stored, selectionRef.current)) setOptions(stored);
  }, [active, storageKey, setOptions]);

  const retry = () => {
    void models.refresh();
    reload();
  };
  // chat-ui keeps the last successful catalog on a failed reload. A failed
  // account check must also invalidate the picker and the send guard.
  if (provider.kind === "codex" && (error != null || (isolated && data?.isolated_available === false))) {
    const message = error instanceof Error ? error.message : error != null
      ? "Codex 모델을 확인하지 못했습니다."
      : "도구 격리를 지원하는 Codex CLI가 필요합니다.";
    return {
      ...runtime, status: "error" as const, catalog: null, steering: false,
      error: { code: "codex_unavailable", message }, reload: retry, refresh: retry,
    };
  }
  return { ...runtime, reload: retry, refresh: retry };
}

interface PickerControl {
  providers: RuntimeProviderSwitch;
  open?: boolean;
  focus?: RuntimePickerFocus;
  onOpenChange?: (open: boolean) => void;
}

/**
 * Model picker. With provider tabs it always shows (loading, failed and option-less states
 * included). Without them: its loading/failed chip, or nothing when the provider takes no options.
 */
export function useRuntimeActions(runtime: UseRuntimeOptionsResult, picker: PickerControl | null): ReactNode {
  const catalog = useMemo(() => runtime.catalog && ({
    ...runtime.catalog,
    models: runtime.catalog.models.map((model) => ({ ...model, description: "" })),
    ...(runtime.catalog.provider === "codex" && {
      efforts: runtime.catalog.efforts.map((effort) => ({ ...effort, description: "" })),
    }),
  }), [runtime.catalog]);
  if (picker) {
    return (
      <RuntimePicker
        catalog={catalog}
        status={runtime.status}
        error={runtime.error}
        onRetry={runtime.reload}
        options={runtime.options}
        onChange={runtime.setOptions}
        providers={picker.providers}
        open={picker.open}
        onOpenChange={picker.onOpenChange}
        focusOnOpen={picker.focus}
      />
    );
  }
  if (runtime.status === "ready" && catalog) {
    return (
      <RuntimePicker
        catalog={catalog}
        options={runtime.options}
        onChange={runtime.setOptions}
      />
    );
  }
  if (runtime.status === "loading") {
    return (
      <ChatChip icon={<Sparkles size={14} aria-hidden />} disabled onClick={() => {}}>
        모델 설정 불러오는 중…
      </ChatChip>
    );
  }
  if (runtime.status === "error") {
    return (
      <ChatChip
        className="alc-chip--warning"
        icon={<RotateCw size={14} aria-hidden />}
        title={runtime.error?.message}
        onClick={runtime.refresh}
      >
        모델 설정을 불러오지 못했어요 · 다시 시도
      </ChatChip>
    );
  }
  return undefined;
}
