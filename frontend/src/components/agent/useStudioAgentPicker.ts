import type { RuntimePickerFocus, RuntimeProviderSwitch } from "@agent-loom/chat-ui";
import { useCallback, useMemo, useRef, useState } from "react";
import type { AgentProvider, Workspace } from "../../api";
import { useAgentProviders } from "../../state/catalog";
import { useShell } from "../layout/shellContext";
import { pickProvider, providerGroups } from "./AgentProviders";

export interface StudioAgentTarget {
  workspace: Workspace;
  provider: AgentProvider | undefined;
}

export function useStudioAgentPicker({ workspace, targetId, visible, disabled }: {
  workspace: Workspace | null;
  targetId?: string;
  visible: boolean;
  disabled: boolean;
}) {
  const [pinned, setPinned] = useState<StudioAgentTarget | null>(null);
  const lockedRef = useRef(false);
  const reportLock = useCallback((target: StudioAgentTarget | null) => {
    // Tool events can arrive before React commits the disabled controls.
    lockedRef.current = target !== null;
    setPinned(target);
  }, []);
  const locked = disabled || pinned !== null;
  const current = pinned?.workspace ?? workspace;
  const scope = current && targetId !== undefined ? JSON.stringify([current.project_id, current.id, targetId]) : null;
  const catalog = useAgentProviders();
  const { openSettings } = useShell();
  const [providerId, setProviderId] = useState<string>();
  const [preferredByKind, setPreferredByKind] = useState<Record<string, string>>({});
  const [picker, setPicker] = useState<{ scope: string; providerId: string; focus: RuntimePickerFocus } | null>(null);
  const providers = catalog.data?.providers ?? [];
  const provider = pinned?.provider ?? pickProvider(providers, providerId) ?? undefined;
  const open = !!picker && visible && picker.scope === scope && picker.providerId === provider?.id;
  if (picker && !open) setPicker(null);

  const groups = useMemo(() => {
    const listed = provider && !providers.some(({ id }) => id === provider.id) ? [...providers, provider] : providers;
    return providerGroups(listed.map((entry) => locked && entry.id !== provider?.id
      ? { ...entry, available: false, reason: "진행 중인 작업이 끝난 뒤에 변경할 수 있습니다." }
      : entry), {
      preferredByKind,
      onManageLocal: () => openSettings("providers"),
    });
  }, [providers, provider, locked, preferredByKind, openSettings]);
  const providerSwitch: RuntimeProviderSwitch = {
    groups,
    selected: provider?.id ?? "",
    onSelect: (id, source) => {
      const next = providers.find((entry) => entry.id === id && entry.available);
      if (!next || locked || lockedRef.current || scope === null) return;
      setProviderId(next.id);
      setPreferredByKind((previous) => ({ ...previous, [next.kind]: next.id }));
      setPicker({ scope, providerId: next.id, focus: source === "list" ? "provider-row" : "provider" });
    },
  };

  return {
    provider, scope, pinned, lockedRef, reportLock,
    pickerProps: {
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
