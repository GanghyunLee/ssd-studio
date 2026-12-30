import type { RuntimeProviderGroup } from "@agent-loom/chat-ui";
import { Bot, Settings } from "lucide-react";
import type { AgentProvider } from "../../api";
import { combineAgentActivity, type AgentActivitySnapshot, type BusyActivity } from "../../state/agentActivity";
import type { useAgentProviders } from "../../state/catalog";
import { useShell } from "../layout/shellContext";
import { Button } from "../ui/Button";
import { EmptyState, InlineError } from "../ui/Feedback";
import { LoadingBlock } from "../ui/Spinner";
import { ProviderIcon } from "./ProviderIcon";

/** Keep the user's choice when available. Default to Codex, then follow catalog order. */
export function pickProvider(providers: AgentProvider[], remembered: string | undefined): AgentProvider | null {
  const available = providers.filter((provider) => provider.available);
  return available.find((provider) => provider.id === remembered) ??
    available.find((provider) => provider.kind === "codex") ?? available[0] ?? null;
}

function providerIcon(kind: string) {
  return kind === "codex" || kind === "claude" ? <ProviderIcon kind={kind} size={14} /> : undefined;
}

/**
 * Tabs of the model picker's provider switch, by `kind`, in this order. A kind gets a tab only
 * when it has providers (no made-up entries, architecture.md §6), except Local LLM, which always
 * shows so it can point to where Local LLMs are added. Other kinds are left out (Settings lists them).
 */
const PROVIDER_TABS: readonly { kind: string; label: string; always?: boolean }[] = [
  { kind: "codex", label: "Codex" },
  { kind: "claude", label: "Claude" },
  { kind: "local", label: "Local LLM", always: true },
  { kind: "openai", label: "OpenAI 호환" },
];

/** The picker's provider tabs for one workspace: availability, reasons and panel activity. */
export function providerGroups(
  providers: readonly AgentProvider[],
  { workspace, preferredByKind, onManageLocal }: {
    workspace?: { id: string; projectId: string; activity: AgentActivitySnapshot };
    /** The last provider the user chose per kind; a tab switches to it when it is available. */
    preferredByKind: Record<string, string>;
    onManageLocal: () => void;
  },
): RuntimeProviderGroup[] {
  const activity = new Map<string, BusyActivity | null>();
  if (workspace) {
    for (const item of workspace.activity.values()) {
      if (item.projectId !== workspace.projectId || item.workspaceId !== workspace.id) continue;
      const id = item.provider.id;
      activity.set(id, combineAgentActivity([activity.get(id) ?? null, item.status]));
    }
  }
  return PROVIDER_TABS.flatMap(({ kind, label, always }) => {
    const members = providers.filter((provider) => provider.kind === kind);
    if (members.length === 0 && !always) return [];
    const local = kind === "local";
    return [
      {
        id: kind,
        label,
        icon: providerIcon(kind),
        providers: members.map((provider) => ({
          id: provider.id,
          label: provider.label,
          icon: providerIcon(provider.kind),
          available: provider.available,
          detail: provider.available ? null : provider.reason || null,
          activity: activity.get(provider.id) ?? null,
        })),
        preferred: preferredByKind[kind] ?? null,
        emptyText: local ? "등록된 Local LLM 없음" : undefined,
        manage: local ? { label: "Local LLM 관리", onSelect: onManageLocal } : null,
      },
    ];
  });
}

export function AgentProviderStatus({ providers: resource }: { providers: ReturnType<typeof useAgentProviders> }) {
  const { openSettings } = useShell();
  const catalog = resource.data;
  if (!catalog) {
    return resource.status === "loading"
      ? <LoadingBlock>Provider를 확인하는 중…</LoadingBlock>
      : <InlineError title="Provider 목록을 불러오지 못했습니다" error={resource.error} onRetry={resource.reload} />;
  }
  const { providers } = catalog;
  return (
    <EmptyState
      icon={<Bot size={18} aria-hidden />}
      title="사용할 수 있는 Provider가 없습니다"
      description={
        <>
          <p>
            <code className="ss-inline-code ss-agent__config-path">{catalog.config_path}</code>
          </p>
          {catalog.error && <p className="ss-agent__config-error">설정 파일 오류: {catalog.error}</p>}
          {providers.length > 0 && (
            <ul className="ss-agent__reasons">
              {providers.map((provider) => (
                <li key={provider.id}>
                  <strong>{provider.label}</strong>
                  <span>{provider.reason || "사용할 수 없음"}</span>
                </li>
              ))}
            </ul>
          )}
        </>
      }
    >
      <Button size="sm" variant="secondary" icon={<Settings size={13} aria-hidden />} onClick={() => openSettings("providers")}>
        Provider 설정
      </Button>
      <Button size="sm" variant="ghost" onClick={resource.reload}>
        다시 확인
      </Button>
    </EmptyState>
  );
}
