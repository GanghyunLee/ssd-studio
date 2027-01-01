import {
  createContext, useCallback, useContext, useLayoutEffect, useMemo, useRef, useState, type ReactNode,
} from "react";
import type { AgentProvider, Workspace } from "../../api";

interface ReviewTarget {
  projectId: string;
  workspaceId: string;
  key: string;
  label: string;
  append: (text: string) => boolean;
}

interface DraftHost {
  drafts: Map<string, string>;
  register: (target: ReviewTarget) => () => void;
}

const Host = createContext<DraftHost | null>(null);
const Target = createContext<ReviewTarget | null>(null);

export function ReviewTargetProvider({ children, onReveal }: { children: ReactNode; onReveal: () => void }) {
  const [target, setTarget] = useState<ReviewTarget | null>(null);
  const reveal = useRef(onReveal);
  useLayoutEffect(() => { reveal.current = onReveal; }, [onReveal]);
  const host = useMemo<DraftHost>(() => ({
    drafts: new Map(),
    register(entry) {
      let mounted = true;
      const current: ReviewTarget = {
        ...entry,
        append(text) {
          if (!mounted || !entry.append(text)) return false;
          reveal.current();
          return true;
        },
      };
      setTarget(current);
      return () => {
        mounted = false;
        setTarget((active) => active === current ? null : active);
      };
    },
  }), []);
  return <Host.Provider value={host}><Target.Provider value={target}>{children}</Target.Provider></Host.Provider>;
}

export function useReviewTarget() {
  return useContext(Target);
}

function draftKey(dev: boolean, workspace: Workspace, provider: AgentProvider, panelKey?: string, session?: string) {
  return JSON.stringify([dev, workspace.project_id, workspace.id, provider.kind, provider.id, panelKey ?? null, session ?? null]);
}

/** Only an explicit picker action can move unsent text between conversations. */
export function useProviderDraftTransfer(dev: boolean, sessions: Record<string, string>) {
  const host = useContext(Host);
  return (workspace: Workspace, from: AgentProvider, fromKey: string, to: AgentProvider, toKey: string) => {
    if (!host || fromKey === toKey) return false;
    const source = draftKey(dev, workspace, from, fromKey, sessions[fromKey] || undefined);
    const target = draftKey(dev, workspace, to, toKey, sessions[fromKey] || undefined);
    const value = host.drafts.get(source);
    if (!value || host.drafts.has(target)) return false;
    host.drafts.set(target, value);
    host.drafts.delete(source);
    return true;
  };
}

/** Keep unsent text when a hidden chat is evicted. An old confirmation cannot write to a new panel. */
export function useReviewDraft(
  workspace: Workspace,
  provider: AgentProvider,
  session: string | undefined,
  active: boolean,
  panelKey?: string,
  onDraftChange?: (key: string, hasDraft: boolean) => void,
  dev = false,
) {
  const host = useContext(Host);
  const [ready, setReady] = useState(false);
  const [, invalidate] = useState(0);
  const key = draftKey(dev, workspace, provider, panelKey, session);
  const onChange = useCallback((value: string) => {
    if (!host) return;
    if (value) host.drafts.set(key, value);
    else host.drafts.delete(key);
    if (panelKey) onDraftChange?.(panelKey, Boolean(value));
    invalidate((revision) => revision + 1);
  }, [host, key, panelKey, onDraftChange]);

  useLayoutEffect(() => {
    if (!host || !active || !ready || !provider.available) return;
    return host.register({
      projectId: workspace.project_id,
      workspaceId: workspace.id,
      key,
      label: [workspace.branch ?? workspace.path, provider.label, session ? `대화 ${session.slice(0, 8)}` : "새 대화"].join(" · "),
      append(text) {
        const previous = host.drafts.get(key);
        const next = previous ? `${previous}\n\n${text}` : text;
        if (!text.trim() || Array.from(next).length > 32_000) return false;
        onChange(next);
        return true;
      },
    });
  }, [active, host, key, onChange, provider.available, provider.label, ready, session,
    workspace.branch, workspace.id, workspace.path, workspace.project_id]);

  return { composerDraft: host ? { value: host.drafts.get(key) ?? "", onChange } : undefined, setReady };
}
