import { useSyncExternalStore } from "react";
import { intervalRead } from "./startRead";
import { sameSnapshot } from "./sameSnapshot";
import type { ModelEdit, ProviderModels, StudioApi } from "../api";

export const MODEL_CHANGE_KEY = "ssd-studio.models.changed";

export function notifyModelChange() {
  try {
    window.localStorage.setItem(MODEL_CHANGE_KEY, `${Date.now()}-${Math.random()}`);
  } catch {
    // Storage can be disabled. The saving tab still applies the response directly.
  }
}

export function runtimeKey(baseUrl: string, projectId?: string) {
  return projectId ? JSON.stringify([projectId, baseUrl]) : baseUrl;
}

export function usesPreviousMount(models: ProviderModels, baseUrl: string, projectId?: string) {
  if (!models.previous_mounts?.includes(baseUrl)) return false;
  return !projectId || !models.previous_mount_projects || models.previous_mount_projects[baseUrl] === projectId;
}

const MOUNT_READ_TIMEOUT = 30_000;

interface Snapshot {
  data?: ProviderModels;
  pending: boolean;
  error?: unknown;
  version: number;
}

/** One request shared by all panels. Unmounting a consumer must not cancel it. */
export class ModelList {
  private state: Snapshot = { pending: false, version: 0 };
  private mountWatch?: { stop: () => void; panels: number };
  private listeners = new Set<() => void>();
  private request?: Promise<ProviderModels>;
  private busy = new Map<string, { data: ProviderModels | Promise<ProviderModels>; panels: number }>();

  constructor(private api: StudioApi, private id: string) {}

  subscribe = (listener: () => void) => {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  };
  snapshot = () => this.state;

  // New panels share the Local runtime already serving the other panels for this project and mount.
  hold(key: string) {
    const held = this.busy.get(key) ?? { data: this.state.data ?? this.read(), panels: 0 };
    held.panels++;
    this.busy.set(key, held);
    return () => {
      if (--held.panels === 0) this.busy.delete(key);
    };
  }

  forRuntime = (key: string) => this.busy.get(key)?.data ?? this.state.data ?? this.read();

  watchMounts() {
    const watch = this.mountWatch ??= {
      panels: 0,
      stop: intervalRead(3000, signal => this.checkMounts(signal)).stop,
    };
    watch.panels++;
    return () => {
      if (--watch.panels) return;
      watch.stop();
      this.mountWatch = undefined;
    };
  }

  async checkMounts(signal?: AbortSignal) {
    const { data, pending } = this.state;
    if (pending || !data?.previous_mounts?.length) return;
    const timeout = AbortSignal.timeout(MOUNT_READ_TIMEOUT);
    const request = signal ? AbortSignal.any([signal, timeout]) : timeout;
    const mounts = await this.api.getModelMounts(this.id, request);
    if (request.aborted || this.state.data !== data || this.state.pending) return;
    if (mounts.revision !== data.revision) {
      // ModelList tracks pending loads itself. A later refresh may supersede this one.
      this.load(this.api.getModels(this.id, AbortSignal.timeout(MOUNT_READ_TIMEOUT)));
    } else if (!sameSnapshot(mounts.previous_mounts, data.previous_mounts) ||
               !sameSnapshot(mounts.previous_mount_projects, data.previous_mount_projects)) {
      this.publish({ ...this.state, data: { ...data, ...mounts }, version: this.state.version + 1 });
    }
  }

  private publish(state: Snapshot) {
    this.state = state;
    this.listeners.forEach((notify) => notify());
  }

  private load(request: Promise<ProviderModels>, notify = false) {
    this.request = request;
    this.publish({ ...this.state, pending: true });
    request.then((data) => {
      if (notify) notifyModelChange();
      if (this.request === request) this.publish({ data, pending: false, version: this.state.version + 1 });
    }, (error: unknown) => {
      if (this.request === request) this.publish({ ...this.state, error, pending: false });
    });
    return request;
  }

  read = () => this.request ?? this.load(this.api.getModels(this.id));
  reload = () => this.load(this.api.getModels(this.id));
  refresh = () => this.load(this.api.refreshModels(this.id), true);
  save = (kind: string, revision: string, expected: ModelEdit[], edits: ModelEdit[]) =>
    this.load(this.api.saveModels(this.id, kind, revision, expected, edits), true);
}

export function useModelSnapshot(list: ModelList) {
  return useSyncExternalStore(list.subscribe, list.snapshot);
}

export function modelLists(api: StudioApi) {
  const lists = new Map<string, ModelList>();
  return (id: string) => {
    let list = lists.get(id);
    if (!list) {
      list = new ModelList(api, id);
      lists.set(id, list);
    }
    return list;
  };
}
