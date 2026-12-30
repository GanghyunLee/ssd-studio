import { useContext, useEffect, useState, type ReactNode, type Ref } from "react";
import { errorMessage } from "../../api";
import { Button } from "../ui/Button";
import type { Resource } from "../../state/useResource";
import { InlineError } from "../ui/Feedback";
import { LoadingBlock } from "../ui/Spinner";
import { ShellContext } from "../layout/shellContext";

export function useDevStudio() {
  return useContext(ShellContext)?.dev ?? false;
}

export function SettingsListStatus({ resource, loading, failure, onRetry = resource.reload }: {
  resource: Resource<unknown>;
  loading: string;
  failure: string;
  onRetry?: () => void;
}) {
  if (resource.status === "loading") return <LoadingBlock>{loading}</LoadingBlock>;
  if (resource.status === "ready" && resource.error === null) return null;
  const title = resource.status === "error" ? failure : "목록을 새로 고치지 못했습니다";
  return <InlineError title={title} error={resource.error} onRetry={onRetry} />;
}

export function SettingsRow({ title, badge, unavailable, actions, children }: {
  title: ReactNode;
  badge?: ReactNode;
  unavailable?: boolean;
  actions: ReactNode;
  children: ReactNode;
}) {
  return <li className="ss-settings-row" data-unavailable={unavailable || undefined}>
    <div className="ss-settings-row__main">
      <div className="ss-settings-row__title">
        {typeof title === "string" ? <span className="ss-truncate">{title}</span> : title}
        {badge}
      </div>
      {children}
    </div>
    <div className="ss-settings-row__actions">{actions}</div>
  </li>;
}

export function SettingsFormActions({ busy, onCancel, label, error = null, submitRef, disabled }: {
  busy: boolean;
  onCancel: () => void;
  label: string;
  error?: unknown;
  submitRef?: Ref<HTMLButtonElement>;
  disabled?: boolean;
}) {
  return <>
    {error !== null && <p className="ss-field__error" role="alert">{errorMessage(error)}</p>}
    <div className="ss-settings-form__actions">
      <Button variant="ghost" size="sm" onClick={onCancel} disabled={busy}>취소</Button>
      <Button ref={submitRef} type="submit" variant="primary" size="sm" busy={busy} disabled={disabled}>{label}</Button>
    </div>
  </>;
}

export function SettingsHeader({
  title,
  description,
  actions,
}: {
  title: ReactNode;
  description?: ReactNode;
  actions?: ReactNode;
}) {
  return (
    <header className="ss-settings-head">
      <div className="ss-settings-head__text">
        <h3 className="ss-settings-head__title">{title}</h3>
        {description && <p className="ss-settings-head__description">{description}</p>}
      </div>
      {actions && <div className="ss-settings-head__actions">{actions}</div>}
    </header>
  );
}

/** Informational callout (icon + text). */
export function SettingsNotice({ icon, children }: { icon: ReactNode; children: ReactNode }) {
  return (
    <div className="ss-settings-notice">
      <span className="ss-settings-notice__icon">{icon}</span>
      <div className="ss-settings-notice__text">{children}</div>
    </div>
  );
}

/**
 * `reload()` that reports progress: true from the click until the resource delivers new data or
 * a new error (a reload never passes through the `loading` status once data exists).
 */
export function useReloading(resource: { data: unknown; error: unknown; reload: () => void }): {
  reloading: boolean;
  reload: () => void;
} {
  const [reloading, setReloading] = useState(false);
  const { data, error, reload } = resource;
  useEffect(() => {
    setReloading(false);
  }, [data, error]);
  return {
    reloading,
    reload: () => {
      setReloading(true);
      reload();
    },
  };
}
