import { createContext, useContext } from "react";
import type { SettingsTarget } from "../settings/SettingsDialog";

export interface ShellActions {
  dev?: boolean;
  openSettings: (target?: SettingsTarget) => void;
}

export const ShellContext = createContext<ShellActions | null>(null);

export function useShell(): ShellActions {
  const context = useContext(ShellContext);
  if (!context) throw new Error("useShell must be used inside AppShell");
  return context;
}
