import { createContext, useCallback, useContext, useEffect, useMemo, useRef, type ReactNode } from "react";
import { MODEL_CHANGE_KEY, modelLists, type ModelList } from "./providerModels";
import type { AgentProviderCatalog, Bootstrap, Environment } from "../api";
import { useStudioEvents } from "./events";
import { useApi } from "./StudioContext";
import { useResource, type Resource } from "./useResource";

/**
 * Read-mostly server catalogs shared by several areas: the bootstrap info (loaded before the
 * shell renders), execution environments and agent providers.
 */
interface CatalogContextValue {
  bootstrap: Bootstrap;
  environments: Resource<Environment[]>;
  /** Re-detects local shells and WSL distributions (`?refresh=true`), then reloads the list. */
  refreshEnvironments: () => Promise<void>;
  providers: Resource<AgentProviderCatalog>;
  models: (id: string) => ModelList;
}

const CatalogContext = createContext<CatalogContextValue | null>(null);

export function CatalogProvider({ bootstrap, children }: { bootstrap: Bootstrap; children: ReactNode }) {
  const api = useApi();
  const environments = useResource("environments", (signal) => api.listEnvironments({ signal }));
  const providers = useResource("providers", (signal) => api.listAgentProviders(signal));
  const models = useMemo(() => modelLists(api), [api]);
  useEffect(() => {
    const onStorage = (event: StorageEvent) => {
      if (event.key === MODEL_CHANGE_KEY) providers.reload();
    };
    window.addEventListener("storage", onStorage);
    return () => window.removeEventListener("storage", onStorage);
  }, [providers.reload]);
  const previous = useRef<AgentProviderCatalog | undefined>(undefined);
  useEffect(() => {
    if (!providers.data || previous.current === providers.data) return;
    const reload = !!previous.current;
    previous.current = providers.data;
    for (const provider of providers.data.providers) {
      if (!provider.available) continue;
      const list = models(provider.id);
      if (reload) void list.reload();
      else void list.read();
    }
  }, [models, providers.data]);
  useStudioEvents(["environments_changed"], environments.reload);

  const { reload: reloadEnvironments } = environments;
  const refreshEnvironments = useCallback(async () => {
    await api.listEnvironments({ refresh: true });
    // The server also announces `environments_changed`; reloading here covers a dropped events socket.
    reloadEnvironments();
  }, [api, reloadEnvironments]);

  const value = useMemo(
    () => ({ bootstrap, environments, refreshEnvironments, providers, models }),
    [bootstrap, environments, refreshEnvironments, providers, models],
  );
  return <CatalogContext.Provider value={value}>{children}</CatalogContext.Provider>;
}

function useCatalog(): CatalogContextValue {
  const context = useContext(CatalogContext);
  if (!context) throw new Error("Catalog hooks must be used inside CatalogProvider");
  return context;
}

export function useBootstrap(): Bootstrap {
  return useCatalog().bootstrap;
}

export function useEnvironments(): Resource<Environment[]> {
  return useCatalog().environments;
}

export function useRefreshEnvironments(): () => Promise<void> {
  return useCatalog().refreshEnvironments;
}

export function useAgentProviders(): Resource<AgentProviderCatalog> {
  return useCatalog().providers;
}

export function useProviderModels(id: string): ModelList {
  return useCatalog().models(id);
}
