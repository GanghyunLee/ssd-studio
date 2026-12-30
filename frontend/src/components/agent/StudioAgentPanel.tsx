import { createContext, useContext, useState, type ReactNode, type Ref } from "react";
import { createPortal } from "react-dom";
import type { AgentProvider } from "../../api";
import { useAgentProviders } from "../../state/catalog";
import { EmptyState } from "../ui/Feedback";
import { AgentPanelHeader } from "./AgentPanelHeader";
import { AgentProviderStatus } from "./AgentProviders";

const Draft = createContext<{ value: string; onChange: (value: string) => void } | undefined>(undefined);

export function useStudioDraft() {
  return useContext(Draft);
}

// Keep the text across provider switches without re-rendering result tables on every keystroke.
export function StudioDraftProvider({ scope, children }: { scope: string | null; children: ReactNode }) {
  const [draft, setDraft] = useState({ scope, value: "" });
  if (draft.scope !== scope) setDraft({ scope, value: "" });

  function onChange(value: string) {
    setDraft((current) => current.scope === scope ? { scope, value } : current);
  }
  return <Draft.Provider value={{ value: draft.value, onChange }}>{children}</Draft.Provider>;
}

export function StudioAgentPanel({ host, bodyRef, provider, label, empty }: {
  host: HTMLElement | null;
  bodyRef: Ref<HTMLDivElement>;
  provider?: AgentProvider;
  label?: string;
  empty: string | null;
}) {
  const providers = useAgentProviders();
  return host && createPortal(<>
    <AgentPanelHeader kind={provider?.kind} scope={label} scopeTitle={label} />
    <div className="ss-agent__body" ref={bodyRef}>
      {empty ? <EmptyState compact title={empty} /> : !provider && <AgentProviderStatus providers={providers} />}
    </div>
  </>, host);
}
