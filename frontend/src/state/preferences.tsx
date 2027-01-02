import {
  createContext,
  useContext,
  useEffect,
  useMemo,
  useSyncExternalStore,
  type ReactNode,
} from "react";
import { isRecord, usePersistentState } from "./storage";

export type ThemePreference = "dark" | "light" | "system";
export type ResolvedTheme = "dark" | "light";

export const TERMINAL_FONT_SIZES = [11, 12, 13, 14, 15, 16, 18, 20] as const;

export interface Preferences {
  theme: ThemePreference;
  terminalFontSize: number;
  mouseGestures: boolean;
  completionNotifications: boolean;
}

export const DEFAULT_PREFERENCES: Preferences = {
  theme: "dark", terminalFontSize: 13, mouseGestures: true, completionNotifications: true,
};

export function parsePreferences(value: unknown): Preferences | null {
  if (!isRecord(value)) return null;
  const theme =
    value.theme === "dark" || value.theme === "light" || value.theme === "system"
      ? value.theme
      : DEFAULT_PREFERENCES.theme;
  const size = value.terminalFontSize;
  const terminalFontSize =
    typeof size === "number" && size >= 9 && size <= 32 ? Math.round(size) : DEFAULT_PREFERENCES.terminalFontSize;
  const mouseGestures = typeof value.mouseGestures === "boolean" ? value.mouseGestures : DEFAULT_PREFERENCES.mouseGestures;
  const completionNotifications = typeof value.completionNotifications === "boolean"
    ? value.completionNotifications : DEFAULT_PREFERENCES.completionNotifications;
  return { theme, terminalFontSize, mouseGestures, completionNotifications };
}

interface PreferencesContextValue extends Preferences {
  resolvedTheme: ResolvedTheme;
  update: (patch: Partial<Preferences>) => void;
}

const PreferencesContext = createContext<PreferencesContextValue | null>(null);

const LIGHT_QUERY = "(prefers-color-scheme: light)";

function subscribeSystemTheme(onChange: () => void): () => void {
  const query = window.matchMedia?.(LIGHT_QUERY);
  if (!query) return () => {};
  query.addEventListener("change", onChange);
  return () => query.removeEventListener("change", onChange);
}

function systemTheme(): ResolvedTheme {
  return window.matchMedia?.(LIGHT_QUERY).matches ? "light" : "dark";
}

export function PreferencesProvider({ children }: { children: ReactNode }) {
  const [preferences, setPreferences] = usePersistentState(
    "preferences",
    DEFAULT_PREFERENCES,
    parsePreferences,
  );
  const system = useSyncExternalStore(subscribeSystemTheme, systemTheme, () => "dark" as const);
  const resolvedTheme: ResolvedTheme = preferences.theme === "system" ? system : preferences.theme;

  // The theme lives on <html> so native controls, scrollbars and portals follow it too.
  useEffect(() => {
    document.documentElement.dataset.theme = resolvedTheme;
    document.documentElement.style.colorScheme = resolvedTheme;
  }, [resolvedTheme]);

  const value = useMemo<PreferencesContextValue>(
    () => ({
      ...preferences,
      resolvedTheme,
      update: (patch) => setPreferences((previous) => ({ ...previous, ...patch })),
    }),
    [preferences, resolvedTheme, setPreferences],
  );
  return <PreferencesContext.Provider value={value}>{children}</PreferencesContext.Provider>;
}

export function usePreferences(): PreferencesContextValue {
  const context = useContext(PreferencesContext);
  if (!context) throw new Error("usePreferences must be used inside PreferencesProvider");
  return context;
}
