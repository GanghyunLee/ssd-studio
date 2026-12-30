import type { ReactNode } from "react";
import type { AgentProvider } from "../../api";
import { Badge } from "../ui/Feedback";
import { SettingsRow } from "./settingsCommon";

export function ProviderRow({ provider, badge, children }: {
  provider: AgentProvider;
  badge?: ReactNode;
  children?: ReactNode;
}) {
  return <SettingsRow title={provider.label} badge={badge} unavailable={!provider.available} actions={<>
    {provider.available ? <Badge tone="success">사용 가능</Badge> : <Badge tone="danger">사용 불가</Badge>}
    {children}
  </>}>
    <div className="ss-settings-row__meta"><span className="ss-mono">{provider.id}</span></div>
    {!provider.available && provider.reason && <div className="ss-settings-row__reason">{provider.reason}</div>}
  </SettingsRow>;
}
