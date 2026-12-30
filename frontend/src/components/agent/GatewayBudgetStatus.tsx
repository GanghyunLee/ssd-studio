import { useApi } from "../../state/StudioContext";
import { useUsageStatus } from "./useUsageStatus";

export function GatewayBudgetStatus() {
  const budget = useUsageStatus(useApi().getGatewayBudget, 30_000);

  if (!budget || ![budget.used_usd, budget.limit_usd, budget.used_percent].every(Number.isFinite)) {
    return null;
  }
  return (
    <span className="ss-agent-gateway-budget">
      {`$${budget.used_usd.toFixed(2)}/$${budget.limit_usd.toFixed(2)}(${budget.used_percent}%)`}
    </span>
  );
}
