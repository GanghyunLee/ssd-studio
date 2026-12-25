import type { AgentClient } from "@agent-loom/chat-ui";
import { useEffect, useState } from "react";

const REFRESH_MS = 60_000;
const percentFormatter = new Intl.NumberFormat("ko-KR", { maximumFractionDigits: 1 });

export function SubscriptionUsageStatus({ client, lastFinishedRun }: {
  client: AgentClient;
  lastFinishedRun: string | null;
}) {
  const [usedPercent, setUsedPercent] = useState<number | null>(null);

  useEffect(() => {
    const readUsage = client.getSubscriptionUsage;
    if (!readUsage) return;
    const controller = new AbortController();
    let pending = false;
    const refresh = async () => {
      if (pending) return;
      pending = true;
      try {
        const { weekly_used_percent: used } = await readUsage(controller.signal);
        if (!controller.signal.aborted) {
          setUsedPercent(typeof used === "number" && Number.isFinite(used) && used >= 0 ? used : null);
        }
      } catch {
        if (!controller.signal.aborted) setUsedPercent(null);
      } finally {
        pending = false;
      }
    };

    void refresh();
    const timer = window.setInterval(refresh, REFRESH_MS);
    window.addEventListener("focus", refresh);
    return () => {
      controller.abort();
      window.clearInterval(timer);
      window.removeEventListener("focus", refresh);
    };
  }, [client, lastFinishedRun]);

  if (usedPercent === null) return null;
  return (
    <span className="ss-agent-subscription-usage">주간 사용량 {percentFormatter.format(usedPercent)}%</span>
  );
}
