import type { ReactNode } from "react";
import type { AgentProvider } from "../../api";
import { Badge } from "../ui/Feedback";

export function ProviderRow({ provider, badge, children }: {
  provider: AgentProvider;
  badge?: ReactNode;
  children?: ReactNode;
}) {
  return (
    <li className="ss-settings-row" data-unavailable={!provider.available || undefined}>
      <div className="ss-settings-row__main">
        <div className="ss-settings-row__title">
          <span className="ss-truncate">{provider.label}</span>
          {badge}
        </div>
        <div className="ss-settings-row__meta">
          <span className="ss-mono">{provider.id}</span>
        </div>
        {!provider.available && provider.reason && <div className="ss-settings-row__reason">{provider.reason}</div>}
      </div>
      <div className="ss-settings-row__actions">
        {provider.available ? <Badge tone="success">사용 가능</Badge> : <Badge tone="danger">사용 불가</Badge>}
        {children}
      </div>
    </li>
  );
}
