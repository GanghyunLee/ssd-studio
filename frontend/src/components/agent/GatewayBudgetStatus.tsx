import { useEffect, useState } from "react";
import type { GatewayBudget } from "../../api";
import { useApi } from "../../state/StudioContext";

const REFRESH_MS = 30_000;

export function GatewayBudgetStatus() {
  const api = useApi();
  const [budget, setBudget] = useState<GatewayBudget | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    let pending = false;
    async function refresh() {
      if (pending) return;
      pending = true;
      try {
        const value = await api.getGatewayBudget(controller.signal);
        if (!controller.signal.aborted) setBudget(value);
      } catch {
        if (!controller.signal.aborted) setBudget(null);
      } finally {
        pending = false;
      }
    }

    void refresh();
    const timer = window.setInterval(refresh, REFRESH_MS);
    window.addEventListener("focus", refresh);
    return () => {
      controller.abort();
      window.clearInterval(timer);
      window.removeEventListener("focus", refresh);
    };
  }, [api]);

  if (!budget || ![budget.used_usd, budget.limit_usd, budget.used_percent].every(Number.isFinite)) {
    return null;
  }
  return (
    <span className="ss-agent-gateway-budget">
      {`$${budget.used_usd.toFixed(2)}/$${budget.limit_usd.toFixed(2)}(${budget.used_percent}%)`}
    </span>
  );
}
