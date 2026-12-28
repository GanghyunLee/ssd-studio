import { Markdown } from "@agent-loom/chat-ui";
import { Eye, FileText, Pencil, RotateCw, Save, SquareTerminal, X } from "lucide-react";
import { useCallback, useEffect, useEffectEvent, useId, useLayoutEffect, useRef, useState, type KeyboardEvent } from "react";
import { ApiError, type WorkspaceTextFile } from "../../api";
import { usePreferences } from "../../state/preferences";
import { useApi } from "../../state/StudioContext";
import { useResource } from "../../state/useResource";
import { basename } from "../paths";
import { IconButton } from "../ui/Button";
import { ConfirmDialog } from "../ui/Dialog";
import { InlineError } from "../ui/Feedback";
import { LoadingBlock, Spinner } from "../ui/Spinner";
import { WorkspaceCodeInput } from "./WorkspaceCodeInput";

export interface WorkspaceFileTabs {
  projectId: string;
  workspaceId: string;
  paths: string[];
  activePath: string;
}

interface FileStatus {
  dirty: boolean;
  saving: boolean;
}

export function WorkspaceFileEditor({ tabs, visible, onSelect, onClose, onReturn, onSaved }: {
  tabs: WorkspaceFileTabs;
  visible: boolean;
  onSelect: (path: string) => void;
  onClose: (path: string) => void;
  onReturn: () => void;
  onSaved?: () => void;
}) {
  const { activePath, paths, projectId, workspaceId } = tabs;
  const id = useId();
  const tabId = (path: string) => `${id}-tab-${encodeURIComponent(path)}`;
  const panelId = (path: string) => `${id}-panel-${encodeURIComponent(path)}`;
  const activeTab = useRef<HTMLButtonElement>(null);
  const names = new Map<string, number>();
  for (const path of paths) {
    const name = basename(path);
    names.set(name, (names.get(name) ?? 0) + 1);
  }
  const [statuses, setStatuses] = useState<ReadonlyMap<string, FileStatus>>(() => new Map());
  const [closing, setClosing] = useState<string | null>(null);
  const hasDraft = [...statuses.values()].some(({ dirty }) => dirty);

  useEffect(() => {
    if (!hasDraft) return;
    function warnBeforeUnload(event: BeforeUnloadEvent) {
      event.preventDefault();
      event.returnValue = "";
    }
    window.addEventListener("beforeunload", warnBeforeUnload);
    return () => window.removeEventListener("beforeunload", warnBeforeUnload);
  }, [hasDraft]);

  useLayoutEffect(() => {
    if (visible) activeTab.current?.focus();
  }, [tabs, visible]);

  const reportStatus = useCallback((path: string, dirty: boolean, saving: boolean) => {
    setStatuses((previous) => new Map(previous).set(path, { dirty, saving }));
  }, []);

  function discard(path: string) {
    setStatuses((previous) => {
      const next = new Map(previous);
      next.delete(path);
      return next;
    });
    onClose(path);
  }

  function close(path: string) {
    const status = statuses.get(path);
    if (status?.saving) return;
    if (status?.dirty) setClosing(path);
    else discard(path);
  }

  function handleTabKey(event: KeyboardEvent<HTMLButtonElement>, path: string) {
    const index = paths.indexOf(path);
    let next = path;
    switch (event.key) {
      case "ArrowLeft":
        next = paths[(index - 1 + paths.length) % paths.length]!;
        break;
      case "ArrowRight":
        next = paths[(index + 1) % paths.length]!;
        break;
      case "Home":
        next = paths[0]!;
        break;
      case "End":
        next = paths[paths.length - 1]!;
        break;
      case "Delete":
        event.preventDefault();
        close(path);
        return;
      default:
        return;
    }
    event.preventDefault();
    onSelect(next);
    event.currentTarget.ownerDocument.getElementById(tabId(next))?.focus();
  }

  return (
    <section className="ss-file-editor" aria-label="파일 편집기" hidden={!visible}>
      <div className="ss-file-editor__top">
        <div className="ss-file-editor__tabs" role="tablist" aria-label="열린 파일">
          {paths.map((path) => {
            const current = path === activePath;
            const name = basename(path);
            const parent = names.get(name)! > 1 ? path.slice(0, path.lastIndexOf("/") + 1) || "./" : "";
            const status = statuses.get(path);
            return (
              <div className="ss-file-editor__tab" key={path} data-active={current || undefined} role="presentation">
                <button type="button" role="tab" id={tabId(path)} ref={current ? activeTab : undefined}
                  aria-label={parent ? path : undefined} aria-controls={panelId(path)} aria-selected={current} tabIndex={current ? 0 : -1}
                  aria-description={status?.dirty ? "저장하지 않은 변경 사항" : undefined}
                  title={path} onClick={() => onSelect(path)} onKeyDown={(event) => handleTabKey(event, path)}>
                  <FileText size={14} aria-hidden />
                  <span className="ss-truncate">{name}</span>
                  {parent && <small className="ss-truncate">{parent}</small>}
                  {status?.dirty && <span className="ss-file-editor__dirty" aria-hidden />}
                </button>
                <IconButton size="sm" label={`${parent ? path : name} 닫기`} icon={<X size={14} aria-hidden />}
                  tabIndex={current ? 0 : -1} disabled={status?.saving} onClick={() => close(path)} />
              </div>
            );
          })}
        </div>
        <IconButton size="sm" label="터미널로 돌아가기" icon={<SquareTerminal size={15} aria-hidden />} onClick={onReturn} />
      </div>
      {paths.map((path) => (
        <FileDocument key={path} path={path} projectId={projectId} workspaceId={workspaceId}
          selected={path === activePath} visible={visible && path === activePath}
          labelledBy={tabId(path)} id={panelId(path)} onStatus={reportStatus} onSaved={onSaved} />
      ))}
      {visible && closing !== null && (
        <ConfirmDialog title="저장하지 않은 변경 사항" message={<p><strong>{closing}</strong>의 편집 내용을 버릴까요?</p>}
          confirmLabel="변경 버리고 닫기" tone="danger" onConfirm={() => discard(closing)} onClose={() => setClosing(null)} />
      )}
    </section>
  );
}

function FileDocument({ path, projectId, workspaceId, selected, visible, id, labelledBy, onStatus, onSaved }: {
  path: string;
  projectId: string;
  workspaceId: string;
  selected: boolean;
  visible: boolean;
  id: string;
  labelledBy: string;
  onStatus: (path: string, dirty: boolean, saving: boolean) => void;
  onSaved?: () => void;
}) {
  const api = useApi();
  const { resolvedTheme } = usePreferences();
  const [revision, setRevision] = useState(0);
  const load = useResource(String(revision), (signal) => api.readWorkspaceFile(projectId, workspaceId, path, signal));
  const [loaded, setLoaded] = useState<WorkspaceTextFile | null>(null);
  const [saved, setSaved] = useState<WorkspaceTextFile | null>(null);
  const [draft, setDraft] = useState("");
  const [saving, setSaving] = useState(false);
  const savePending = useRef(false);
  const [saveError, setSaveError] = useState<unknown>(null);
  const [justSaved, setJustSaved] = useState(false);
  const [confirmReload, setConfirmReload] = useState(false);
  const [mode, setMode] = useState<"edit" | "preview">("edit");
  const showPreview = mode === "preview";
  const isMarkdown = /\.(?:md|markdown|mdown|mkd)$/i.test(path);
  const previewId = `${id}-preview`;

  if (load.data && loaded !== load.data) {
    setLoaded(load.data);
    setSaved(load.data);
    setDraft(load.data.text);
    setSaveError(null);
    setJustSaved(false);
  }

  const dirty = saved !== null && draft !== saved.text;
  const loading = load.status === "loading";
  const canSave = dirty && !saving && !loading;
  const conflict = saveError instanceof ApiError && saveError.code === "file_changed";
  useLayoutEffect(() => onStatus(path, dirty, saving), [dirty, onStatus, path, saving]);

  function reload() {
    setRevision((value) => value + 1);
  }

  function requestReload() {
    if (dirty) setConfirmReload(true);
    else reload();
  }

  async function save() {
    if (!saved || !canSave || savePending.current) return;
    savePending.current = true;
    setSaving(true);
    setSaveError(null);
    try {
      const result = await api.saveWorkspaceFile(projectId, workspaceId, path, draft, saved.version);
      setSaved(result);
      setDraft((current) => current === draft ? result.text : current);
      setJustSaved(true);
      onSaved?.();
    } catch (error) {
      setSaveError(error);
    } finally {
      savePending.current = false;
      setSaving(false);
    }
  }

  const saveFromShortcut = useEffectEvent((event: globalThis.KeyboardEvent) => {
    if (event.defaultPrevented || event.isComposing || event.keyCode === 229 || event.altKey) return;
    if (!(event.ctrlKey || event.metaKey) || event.key.toLowerCase() !== "s") return;
    if (event.target instanceof Element && event.target.closest("[aria-modal='true']")) return;
    event.preventDefault();
    void save();
  });

  useEffect(() => {
    if (!visible) return;
    const handleShortcut = (event: globalThis.KeyboardEvent) => saveFromShortcut(event);
    window.addEventListener("keydown", handleShortcut);
    return () => window.removeEventListener("keydown", handleShortcut);
  }, [visible]);

  return (
    <div id={id} className="ss-file-editor__document" role="tabpanel" aria-labelledby={labelledBy} hidden={!selected}>
      <header className="ss-file-editor__bar">
        <p className="ss-truncate" title={path}>{path}</p>
        <span className="ss-file-editor__status" role="status">
          {saving ? "저장 중…" : dirty ? "편집됨" : justSaved ? "저장됨" : saved ? "UTF-8" : ""}
        </span>
        {saved && isMarkdown && (
          <div className="ss-file-editor__modes" role="group" aria-label="Markdown 표시 모드">
            <IconButton size="sm" label="편집 모드" icon={<Pencil size={14} aria-hidden />}
              aria-pressed={mode === "edit"} onClick={() => setMode("edit")} />
            <IconButton size="sm" label="미리보기 모드" icon={<Eye size={14} aria-hidden />}
              aria-pressed={showPreview} aria-controls={previewId} onClick={() => setMode("preview")} />
          </div>
        )}
        <IconButton label="디스크에서 다시 읽기" size="sm" icon={<RotateCw size={14} aria-hidden />}
          disabled={saving || loading} onClick={requestReload} />
        <IconButton size="sm" label="저장" title="저장 (Ctrl+S / Cmd+S)"
          icon={saving ? <Spinner size={12} /> : <Save size={14} aria-hidden />}
          aria-busy={saving || undefined} disabled={!canSave} onClick={() => void save()} aria-keyshortcuts="Control+s Meta+s" />
      </header>
      {load.error != null && <InlineError title="파일을 읽지 못했습니다" error={load.error} onRetry={saving ? undefined : requestReload} />}
      {saveError != null && <InlineError title={conflict ? "디스크의 파일이 변경되었습니다" : "파일을 저장하지 못했습니다"}
        error={saveError} />}
      {saved ? (
        <>
          <WorkspaceCodeInput path={path} value={draft} onChange={setDraft} readOnly={loading}
            visible={visible && !showPreview} hidden={showPreview} />
          {isMarkdown && (
            <section id={previewId} className="ss-file-editor__preview alc-theme" data-theme={resolvedTheme}
              aria-label="Markdown 미리보기" hidden={!showPreview} tabIndex={0}>
              {showPreview && <Markdown source={draft} />}
            </section>
          )}
        </>
      ) : loading && <LoadingBlock>파일을 읽는 중…</LoadingBlock>}
      {visible && confirmReload && (
        <ConfirmDialog title="디스크에서 다시 읽기" message={<p><strong>{path}</strong>의 편집 내용을 버릴까요?</p>}
          confirmLabel="변경 버리고 다시 읽기" tone="danger" onConfirm={reload} onClose={() => setConfirmReload(false)} />
      )}
    </div>
  );
}
