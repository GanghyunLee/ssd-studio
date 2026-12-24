import type { RuntimePickerFocus, RuntimeProviderSwitch } from "@agent-loom/chat-ui";
import { useState, type RefObject } from "react";
import type { AgentProvider } from "../../api";
import type { AgentActivitySnapshot } from "../../state/agentActivity";
import { useAgentProviders } from "../../state/catalog";
import { useShell } from "../layout/shellContext";
import { pickProvider, providerGroups } from "./AgentSidebar";

const supportedKinds = new Set(["codex", "claude", "local", "openai"]);
const noActivity: AgentActivitySnapshot = new Map();

export function useStudioAgentPicker({ scope, visible, locked, operationLocked, pinnedProvider }: {
  scope: string | null;
  visible: boolean;
  locked: boolean;
  operationLocked: RefObject<boolean>;
  pinnedProvider?: AgentProvider;
}) {
  const catalog = useAgentProviders();
  const { openSettings } = useShell();
  const [providerId, setProviderId] = useState<string>();
  // The conversation remounts on a provider switch. Only the text follows it within this book/source.
  const [draft, setDraft] = useState({ scope, value: "" });
  if (draft.scope !== scope) setDraft({ scope, value: "" });
  const [preferredByKind, setPreferredByKind] = useState<Record<string, string>>({});
  const [picker, setPicker] = useState<{ scope: string; providerId: string; focus: RuntimePickerFocus } | null>(null);
  const providers = (catalog.data?.providers ?? []).filter(({ kind }) => supportedKinds.has(kind));
  const provider = pinnedProvider ?? pickProvider(providers, providerId) ?? undefined;
  const open = !!picker && visible && picker.scope === scope && picker.providerId === provider?.id;
  if (picker && !open) setPicker(null);

  const listed = provider && !providers.some(({ id }) => id === provider.id) ? [...providers, provider] : providers;
  const providerSwitch: RuntimeProviderSwitch = {
    groups: providerGroups(listed.map((entry) => locked && entry.id !== provider?.id
      ? { ...entry, available: false, reason: "진행 중인 작업이 끝난 뒤에 변경할 수 있습니다." }
      : entry), {
      workspaceId: "",
      activity: noActivity,
      preferredByKind,
      onManageLocal: () => openSettings("providers"),
    }),
    selected: provider?.id ?? "",
    onSelect: (id, source) => {
      const next = providers.find((entry) => entry.id === id && entry.available);
      if (!next || locked || operationLocked.current || scope === null) return;
      setProviderId(next.id);
      setPreferredByKind((previous) => ({ ...previous, [next.kind]: next.id }));
      setPicker({ scope, providerId: next.id, focus: source === "list" ? "provider-row" : "provider" });
    },
  };

  return {
    provider,
    providers: { ...catalog, data: catalog.data && { ...catalog.data, providers } },
    pickerProps: {
      isolatedDraft: {
        value: draft.scope === scope ? draft.value : "",
        onChange: (value: string) => setDraft({ scope, value }),
      },
      providerSwitch,
      pickerOpen: open,
      pickerFocus: picker?.focus,
      onPickerOpenChange: (next: boolean) => setPicker(next && scope !== null && provider
        ? { scope, providerId: provider.id, focus: "model" }
        : null),
    },
  };
}

export type StudioAgentPickerProps = ReturnType<typeof useStudioAgentPicker>["pickerProps"];
