import { createContext, useCallback, useContext, useEffect, useMemo, useRef, type Context, type ReactNode } from "react";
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
  /** Re-detects local shells and WSL distributions (`?refresh=true`), then reloads the list. */
  refreshEnvironments: () => Promise<void>;
  models: (id: string) => ModelList;
}

const CatalogContext = createContext<CatalogContextValue | null>(null);
type EnvironmentCatalog = Resource<Environment[]> & { byId: ReadonlyMap<string, Environment> | undefined };
const EnvironmentsContext = createContext<EnvironmentCatalog | null>(null);
const ProvidersContext = createContext<Resource<AgentProviderCatalog> | null>(null);

export function CatalogProvider({ bootstrap, children }: { bootstrap: Bootstrap; children: ReactNode }) {
  const api = useApi();
  const environments = useResource("environments", (signal) => api.listEnvironments({ signal }));
  const byId = useMemo(() => environments.data && new Map(environments.data.map(env => [env.id, env])),
    [environments.data]);
  const environmentCatalog = useMemo(() => ({ ...environments, byId }), [environments, byId]);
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
  const detecting = useRef<Promise<void> | null>(null);
  const refreshEnvironments = useCallback(() => {
    // Reload after detection even if the socket missed environments_changed.
    detecting.current ??= api.listEnvironments({ refresh: true })
      .then(reloadEnvironments)
      .finally(() => { detecting.current = null; });
    return detecting.current;
  }, [api, reloadEnvironments]);

  const value = useMemo(
    () => ({ bootstrap, refreshEnvironments, models }),
    [bootstrap, refreshEnvironments, models],
  );
  return (
    <CatalogContext.Provider value={value}>
      <EnvironmentsContext.Provider value={environmentCatalog}>
        <ProvidersContext.Provider value={providers}>{children}</ProvidersContext.Provider>
      </EnvironmentsContext.Provider>
    </CatalogContext.Provider>
  );
}

function useCatalog<T>(source: Context<T | null>): T {
  const context = useContext(source);
  if (!context) throw new Error("Catalog hooks must be used inside CatalogProvider");
  return context;
}

export function useBootstrap(): Bootstrap {
  return useCatalog(CatalogContext).bootstrap;
}

export function useEnvironments(): EnvironmentCatalog {
  return useCatalog(EnvironmentsContext);
}

export function usePosixSshHosts() {
  const api = useApi();
  return useResource("posix-ssh", async signal => {
    const hosts = await api.listSshHosts(signal);
    return new Set(hosts.filter(host => host.remote_shell === "posix").map(host => `ssh:${host.id}`));
  });
}

export function useRefreshEnvironments(): () => Promise<void> {
  return useCatalog(CatalogContext).refreshEnvironments;
}

export function useAgentProviders(): Resource<AgentProviderCatalog> {
  return useCatalog(ProvidersContext);
}

export function useProviderModels(id: string): ModelList {
  return useCatalog(CatalogContext).models(id);
}
