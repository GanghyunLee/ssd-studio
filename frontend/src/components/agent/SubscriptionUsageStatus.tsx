import { UsageMeter, type AgentClient } from "@agent-loom/chat-ui";
import { useUsageStatus } from "./useUsageStatus";

export function SubscriptionUsageStatus({ client, lastFinishedRun }: {
  client: AgentClient;
  lastFinishedRun: string | null;
}) {
  const usage = useUsageStatus(client.getSubscriptionUsage, 60_000, lastFinishedRun);
  const usedPercent = usage?.weekly_used_percent;
  if (typeof usedPercent !== "number" || !Number.isFinite(usedPercent) || usedPercent < 0) return null;
  return <UsageMeter label="주간 사용량" percent={usedPercent} />;
}
