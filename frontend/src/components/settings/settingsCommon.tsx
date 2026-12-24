import { useContext, useEffect, useState, type ReactNode } from "react";
import { ShellContext } from "../layout/shellContext";

export function useDevStudio() {
  return useContext(ShellContext)?.dev ?? false;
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
