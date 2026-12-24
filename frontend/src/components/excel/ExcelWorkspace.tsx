import { normalizeRunOptions, RuntimePicker, type RuntimePickerFocus, type RuntimeProviderSwitch } from "@agent-loom/chat-ui";
import { Bot, ChartColumn, FileSpreadsheet, RefreshCw, ShieldCheck, X } from "lucide-react";
import { useCallback, useEffect, useId, useLayoutEffect, useRef, useState, type KeyboardEvent } from "react";
import { createPortal } from "react-dom";
import type { AgentProvider, Workspace } from "../../api";
import type { ExcelBook, ExcelResultRecord, ExcelUndoInfo } from "../../api/studio";
import { isBusy, type AgentActivity, type AgentActivitySnapshot } from "../../state/agentActivity";
import { useAgentProviders } from "../../state/catalog";
import { useStudioDeps } from "../../state/StudioContext";
import { AgentChat } from "../agent/AgentChat";
import { AgentPanelHeader } from "../agent/AgentPanelHeader";
import { providerGroups } from "../agent/AgentSidebar";
import { useShell } from "../layout/shellContext";
import { Button } from "../ui/Button";
import { ConfirmDialog } from "../ui/Dialog";
import { EmptyState, InlineError } from "../ui/Feedback";
import { supportsExcelAutoApproval, type ExcelAutoApproval, type ExcelPermission } from "./excelApproval";
import { ExcelResults } from "./ExcelResults";
import "./ExcelWorkspace.css";

function errorText(error: unknown) {
  return error instanceof Error ? error.message : "요청에 실패했습니다.";
}

const excelActionLabels = {
  filter: "필터 적용",
  clear_filter: "필터 해제",
  chart: "차트 삽입",
} as const;
const noActivity: AgentActivitySnapshot = new Map();
const noPreferredProviders = {};

function ExcelChangeDetails({ book, sheet, action, details }: {
  book: string;
  sheet: string;
  action: string;
  details?: string;
}) {
  return (
    <>
      <dl className="ss-excel__change-details">
        <dt>통합 문서</dt><dd>{book}</dd>
        <dt>시트</dt><dd>{sheet}</dd>
        <dt>작업</dt><dd>{action}</dd>
        {details && <><dt>미리보기</dt><dd>{details}</dd></>}
      </dl>
      <p>Studio는 변경 사항을 저장하지 않습니다. 작업을 확인한 뒤 필요한 경우 Excel에서 직접 저장하세요.
        Excel 자동 저장이 켜져 있으면 변경과 되돌리기가 차단됩니다.</p>
    </>
  );
}

interface ExcelWorkspaceProps {
  workspace: Workspace | null;
  active: boolean;
  agentHost: HTMLElement | null;
  agentVisible: boolean;
}

interface SelectedHeader {
  bookId: string;
  id: string;
  sheet: string;
  row: number;
}

export function ExcelWorkspace({
  workspace, active, agentHost, agentVisible,
}: ExcelWorkspaceProps) {
  const { api } = useStudioDeps();
  const { openSettings } = useShell();
  const catalog = useAgentProviders();
  const providers = (catalog.data?.providers ?? []).filter(
    ({ kind }) => supportsExcelAutoApproval(kind) || kind === "openai",
  );
  const [books, setBooks] = useState<ExcelBook[] | null>(null);
  const [bookId, setBookId] = useState("");
  const [selectedHeader, setSelectedHeader] = useState<SelectedHeader | null>(null);
  const [providerId, setProviderId] = useState("");
  const [pickerFocus, setPickerFocus] = useState<RuntimePickerFocus | null>(null);
  const [agentBody, setAgentBody] = useState<HTMLDivElement | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [undoing, setUndoing] = useState(false);
  const [undoDialog, setUndoDialog] = useState<ExcelUndoInfo | null>(null);
  const [lastUndone, setLastUndone] = useState<ExcelUndoInfo | null>(null);
  const [undoError, setUndoError] = useState<{ bookId: string; message: string } | null>(null);
  const [undoStatus, setUndoStatus] = useState<{ bookId: string; value: ExcelUndoInfo | null; error?: string } | null>(null);
  const undoRequest = useRef<AbortController | null>(null);
  const currentBookId = useRef(bookId);
  const [pinnedWorkspace, setPinnedWorkspace] = useState<Workspace | null>(null);
  const busyRef = useRef(false);
  const book = books?.find(({ id }) => id === bookId);
  const header = selectedHeader?.bookId === book?.id ? selectedHeader : null;
  const undo = undoStatus?.bookId === bookId ? undoStatus.value : null;
  const provider = providers.find(({ id, available }) => id === providerId && (available || busy));
  const chatWorkspace = pinnedWorkspace ?? workspace;
  const pickerOpen = active && agentVisible && pickerFocus !== null;
  const providerSwitch: RuntimeProviderSwitch = {
    groups: providerGroups(providers.map((entry) => (busy || undoing) && entry.id !== providerId
      ? { ...entry, available: false, reason: "Excel 작업이 끝난 뒤에 변경할 수 있습니다." }
      : entry), {
      workspaceId: chatWorkspace?.id ?? "",
      activity: noActivity,
      preferredByKind: noPreferredProviders,
      onManageLocal: () => openSettings("providers"),
    }),
    selected: provider?.id ?? "",
    onSelect: (next, source) => {
      if (busyRef.current || undoing || !providers.some(({ id, available }) => id === next && available)) return;
      setProviderId(next);
      setPickerFocus(source === "list" ? "provider-row" : "provider");
    },
  };
  const reportBusy = useCallback((value: boolean, runningWorkspace: Workspace) => {
    busyRef.current = value;
    setBusy(value);
    setPinnedWorkspace(value ? runningWorkspace : null);
  }, []);

  function onPickerOpenChange(open: boolean) {
    setPickerFocus((current) => open ? current ?? (provider ? "model" : "provider") : null);
  }

  useEffect(() => {
    if (!active || !agentVisible || !book || !chatWorkspace) setPickerFocus(null);
  }, [active, agentVisible, book, chatWorkspace]);

  useLayoutEffect(() => {
    currentBookId.current = bookId;
  }, [bookId]);

  const refreshUndo = useCallback(async (targetBookId: string) => {
    if (currentBookId.current !== targetBookId) return null;
    undoRequest.current?.abort();
    const controller = new AbortController();
    undoRequest.current = controller;
    setUndoStatus(null);
    try {
      const { undo: latest } = await api.getExcelUndo(targetBookId, controller.signal);
      if (controller.signal.aborted || currentBookId.current !== targetBookId) return null;
      const value = latest?.book_id === targetBookId ? latest : null;
      setUndoStatus({ bookId: targetBookId, value });
      return value;
    } catch (failure) {
      if (!controller.signal.aborted && currentBookId.current === targetBookId) {
        setUndoStatus({ bookId: targetBookId, value: null, error: errorText(failure) });
      }
      return null;
    }
  }, [api]);

  const updateUndo = useCallback((targetBookId: string, latest: ExcelUndoInfo | null) => {
    if (currentBookId.current !== targetBookId) return;
    undoRequest.current?.abort();
    setUndoStatus({ bookId: targetBookId, value: latest?.book_id === targetBookId ? latest : null });
    setUndoError((current) => current?.bookId === targetBookId ? null : current);
  }, []);

  useEffect(() => {
    if (!bookId || !active) return;
    void refreshUndo(bookId);
    return () => undoRequest.current?.abort();
  }, [active, bookId, refreshUndo]);

  async function undoChange(target: ExcelUndoInfo) {
    if (undoing || busyRef.current || target.book_id !== bookId || target.undo_id !== undo?.undo_id) return;
    setUndoing(true);
    setUndoError(null);
    try {
      const { undo: next } = await api.undoExcelChange(bookId, target.undo_id);
      updateUndo(bookId, next);
      setLastUndone(target);
    } catch (failure) {
      setUndoError({ bookId, message: errorText(failure) });
      await refreshUndo(bookId);
    } finally {
      setUndoing(false);
    }
  }

  async function refresh() {
    if (loading || busy || undoing) return;
    setLoading(true);
    setError(null);
    try {
      const next = await api.listExcelBooks();
      if (busyRef.current) return;
      setBooks(next);
      setBookId((selected) => next.some(({ id }) => id === selected) ? selected : "");
      setSelectedHeader((selected) => selected && next.some(({ id }) => id === selected.bookId) ? selected : null);
      if (bookId && next.some(({ id }) => id === bookId)) void refreshUndo(bookId);
    } catch (failure) {
      setError(errorText(failure));
    } finally {
      setLoading(false);
    }
  }

  return (
    <div className="ss-excel">
      <div className="ss-excel__controls">
        <label className="ss-excel__book">
          <FileSpreadsheet size={16} aria-hidden />
          통합 문서
          <select className="ss-select" value={bookId} disabled={loading || busy || undoing || !books?.length}
            onChange={(event) => {
              setBookId(event.target.value);
              setSelectedHeader(null);
              setUndoError(null);
            }}>
            <option value="">통합 문서 선택</option>
            {books?.map(({ id, name }) => <option key={id} value={id}>{name}</option>)}
          </select>
        </label>
        <Button aria-label="열린 통합 문서 새로 고침" icon={<RefreshCw size={14} aria-hidden />}
          busy={loading} disabled={busy || undoing} onClick={() => void refresh()}>
          {books ? "새로 고침" : "열린 문서 찾기"}
        </Button>
        {book && provider && (
          <Button variant="ghost" disabled={busy || undoing} onClick={() => {
            setProviderId("");
            setPickerFocus(null);
          }}>모델 없이 확인</Button>
        )}
      </div>
      {header && (
        <div className="ss-excel__header-selection">
          <span>선택한 헤더 · {header.sheet} · {header.row === 0 ? "헤더 없음" : `헤더 ${header.row.toLocaleString("ko-KR")}행`}</span>
          <Button size="sm" disabled={busy || undoing} onClick={() => setSelectedHeader(null)}>헤더 선택 해제</Button>
        </div>
      )}
      {book && undo && (
        <div className="ss-excel__undo">
          <span>{book.name} · {undo.sheet} · {excelActionLabels[undo.action]}</span>
          <Button size="sm" disabled={busy || undoing} onClick={() => setUndoDialog(undo)}>최근 변경 되돌리기</Button>
        </div>
      )}
      {undoError?.bookId === bookId && <InlineError error={new Error(undoError.message)} />}
      {book && undoStatus?.bookId === bookId && undoStatus.error && (
        <div className="ss-excel__undo">
          <InlineError error={new Error(undoStatus.error)} />
          <Button size="sm" disabled={busy || undoing} onClick={() => void refreshUndo(book.id)}>되돌리기 기록 다시 확인</Button>
        </div>
      )}
      {active && book && undoDialog && undoDialog.undo_id === undo?.undo_id && (
        <ConfirmDialog tone="danger" title="Excel 변경 되돌리기 확인" confirmLabel="되돌리기"
          message={<ExcelChangeDetails book={book.name} sheet={undoDialog.sheet}
            action={`${excelActionLabels[undoDialog.action]} 되돌리기`} />}
          onConfirm={() => undoChange(undoDialog)} onClose={() => setUndoDialog(null)}>
          {undoDialog.action === "chart" && <p>차트에 직접 적용한 서식도 차트와 함께 제거될 수 있습니다.</p>}
        </ConfirmDialog>
      )}
      <div className="ss-excel__notice">
        <ShieldCheck size={16} aria-hidden />
        <p>자동화와 반출이 허용된 문서만 열어 두세요. 프롬프트와 시트명·열 이름은 모델에 전달될 수 있습니다.
          첫 데이터 행이 헤더로 감지될 수 있으니 헤더가 없으면 ‘모델 없이 확인’에서 ‘헤더 없음’을 선택해 고정하세요.</p>
      </div>
      {agentHost && createPortal(
        <>
          <AgentPanelHeader kind={provider?.kind} scope={book?.name} scopeTitle={book?.name} />
          <div className="ss-agent__body" ref={setAgentBody}>
            {book && chatWorkspace ? !provider && (
              <EmptyState compact icon={<Bot size={20} aria-hidden />} title="대화에 사용할 모델을 선택하세요">
                <RuntimePicker catalog={null} status="unsupported" options={normalizeRunOptions(null)} onChange={() => {}}
                  providers={providerSwitch} open={pickerOpen} focusOnOpen={pickerFocus ?? undefined}
                  onOpenChange={onPickerOpenChange} />
              </EmptyState>
            ) : (
              <EmptyState compact icon={<Bot size={20} aria-hidden />} title="Workspace와 통합 문서를 선택하세요" />
            )}
          </div>
        </>, agentHost,
      )}
      {error && <InlineError error={new Error(error)} />}
      {!book && <EmptyState icon={<FileSpreadsheet size={22} aria-hidden />}
        title={books?.length === 0 ? "연결 가능한 통합 문서가 없습니다" : "열린 통합 문서를 선택하세요"}
        description={books?.length ? "위 목록에서 작업할 문서를 선택하세요. 창을 바꿔도 대상은 유지됩니다."
          : "Windows 데스크톱 Excel에서 문서를 연 다음 위에서 열린 문서를 찾으세요."} />}
      {pinnedWorkspace && pinnedWorkspace.id !== workspace?.id && (
        <p role="status">이전 Workspace의 Excel 작업이 진행 중입니다.</p>
      )}
      {book && !provider && <ExcelInspection key={book.id} book={book} busy={busy || undoing}
        selectedHeaderId={header?.id} onSelectHeader={setSelectedHeader} />}
      {chatWorkspace && book && provider && agentBody && (
        <ExcelConversation key={JSON.stringify([chatWorkspace.project_id, chatWorkspace.id, book.id, provider.id])}
          workspace={chatWorkspace} book={book} provider={provider} active={active && agentVisible}
          studioVisible={active}
          agentHost={agentBody} onBusyChange={reportBusy} updatingBook={undoing}
          providerSwitch={providerSwitch} pickerOpen={pickerOpen} pickerFocus={pickerFocus ?? undefined}
          onPickerOpenChange={onPickerOpenChange}
          headerId={header?.id} onResetHeader={() => setSelectedHeader(null)}
          lastUndoneId={lastUndone?.book_id === book.id ? lastUndone.result_id : undefined}
          refreshUndo={refreshUndo} updateUndo={updateUndo} />
      )}
    </div>
  );
}

function ExcelInspection({ book, busy, selectedHeaderId, onSelectHeader }: {
  book: ExcelBook;
  busy: boolean;
  selectedHeaderId?: string;
  onSelectHeader: (header: SelectedHeader) => void;
}) {
  const { api } = useStudioDeps();
  const [sheets, setSheets] = useState<string[] | null>(null);
  const [sheet, setSheet] = useState("");
  const [headerMode, setHeaderMode] = useState<"auto" | "none" | "absolute">("auto");
  const [headerInput, setHeaderInput] = useState("");
  const [result, setResult] = useState<ExcelResultRecord | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const request = useRef<AbortController | null>(null);
  useEffect(() => () => request.current?.abort(), []);
  const rowHintId = useId();
  const rowNumber = Number(headerInput);
  const validRow = /^\d+$/.test(headerInput) && rowNumber >= 1 && rowNumber <= 1_048_576;
  const previewHeader = result?.sheet && result.header_row != null
    ? { bookId: book.id, id: result.id, sheet: result.sheet, row: result.header_row }
    : null;

  async function inspect(target?: string) {
    if (loading || busy || (target !== undefined && headerMode === "absolute" && !validRow)) return;
    const controller = new AbortController();
    request.current = controller;
    setLoading(true);
    setError(null);
    setResult(null);
    if (target === undefined) {
      setSheet("");
      setSheets(null);
      setHeaderMode("auto");
      setHeaderInput("");
    }
    try {
      const headerRow = target === undefined || headerMode === "auto" ? undefined : headerMode === "none" ? 0 : rowNumber;
      const next = await api.inspectExcelBook(book.id, { sheet: target, headerRow, signal: controller.signal });
      if (controller.signal.aborted) return;
      if (next.book_id !== book.id || (target !== undefined && next.sheet !== target)) {
        setError("선택한 통합 문서의 결과를 찾을 수 없습니다.");
        return;
      }
      if (target === undefined) {
        setSheets(next.rows.flatMap(([name]) => typeof name === "string" ? [name] : []));
      } else {
        setResult(next);
      }
    } catch (failure) {
      if (!controller.signal.aborted) setError(errorText(failure));
    } finally {
      if (!controller.signal.aborted) setLoading(false);
    }
  }

  return (
    <section className="ss-excel__inspection" aria-label="모델 없이 통합 문서 확인">
      <div className="ss-excel__controls">
        <Button size="sm" disabled={loading || busy} onClick={() => void inspect()}>시트 확인</Button>
        {sheets !== null && (
          <>
            <label>
              시트
              <select className="ss-select" value={sheet} disabled={loading || busy || !sheets.length}
                onChange={(event) => {
                  setSheet(event.target.value);
                  setHeaderMode("auto");
                  setHeaderInput("");
                  setResult(null);
                  setError(null);
                }}>
                <option value="">시트 선택</option>
                {sheets.map((name) => <option key={name}>{name}</option>)}
              </select>
            </label>
            <label>
              헤더 방식
              <select className="ss-select" value={headerMode} disabled={loading || busy || !sheet}
                onChange={(event) => {
                  const mode = event.target.value;
                  setHeaderMode(mode === "none" || mode === "absolute" ? mode : "auto");
                  setResult(null);
                  setError(null);
                }}>
                <option value="auto">자동 감지</option>
                <option value="none">헤더 없음</option>
                <option value="absolute">행 번호 지정</option>
              </select>
            </label>
            {headerMode === "absolute" && (
              <label>
                헤더 행 번호
                <input className="ss-input ss-excel__header-row" type="text" inputMode="numeric" pattern="[0-9]+"
                  value={headerInput} disabled={loading || busy} aria-invalid={headerInput !== "" && !validRow}
                  aria-describedby={rowHintId} onChange={(event) => {
                    setHeaderInput(event.target.value);
                    setResult(null);
                    setError(null);
                  }} />
              </label>
            )}
            <Button size="sm" disabled={loading || busy || !sheet || (headerMode === "absolute" && !validRow)}
              onClick={() => void inspect(sheet)}>열 확인</Button>
            {previewHeader && (
              <Button size="sm" disabled={loading || busy || selectedHeaderId === previewHeader.id}
                onClick={() => onSelectHeader(previewHeader)}>이 헤더 사용</Button>
            )}
          </>
        )}
      </div>
      {headerMode === "absolute" && <p id={rowHintId} className="ss-excel__policy">워크시트 행 번호 1~1,048,576을 입력하세요.</p>}
      {error && <InlineError error={new Error(error)} />}
      {loading && <p role="status">확인 중…</p>}
      {sheets?.length === 0 && <p role="status">확인할 시트가 없습니다.</p>}
      <ExcelResults result={result} onInsert={() => {}} inserted={false} inserting={false} />
    </section>
  );
}

interface ResultTab {
  runId: string;
  number: number;
  latest: number;
  latestResultId: string;
  pending: boolean;
  result?: ExcelResultRecord;
  error?: string;
  changeError?: string;
  applied?: boolean;
  undone?: boolean;
}

const resultTabLimit = 16;

function resultLabel(tab: ResultTab) {
  return tab.result?.sheet ? `결과 ${tab.number} · ${tab.result.sheet}` : `결과 ${tab.number}`;
}

function ExcelConversation({
  workspace, book, provider, active, studioVisible, agentHost, onBusyChange, updatingBook, headerId, onResetHeader,
  lastUndoneId, refreshUndo, updateUndo, providerSwitch, pickerOpen, pickerFocus, onPickerOpenChange,
}: {
  workspace: Workspace;
  book: ExcelBook;
  provider: AgentProvider;
  active: boolean;
  studioVisible: boolean;
  agentHost: HTMLElement;
  onBusyChange: (busy: boolean, workspace: Workspace) => void;
  updatingBook: boolean;
  headerId?: string;
  onResetHeader: () => void;
  lastUndoneId?: string;
  refreshUndo: (bookId: string) => Promise<ExcelUndoInfo | null>;
  updateUndo: (bookId: string, latest: ExcelUndoInfo | null) => void;
  providerSwitch: RuntimeProviderSwitch;
  pickerOpen: boolean;
  pickerFocus?: RuntimePickerFocus;
  onPickerOpenChange: (open: boolean) => void;
}) {
  const { api } = useStudioDeps();
  const [sessionId, setSessionId] = useState<string | undefined>();
  const currentSession = useRef<string | undefined>(undefined);
  const [permission, setPermission] = useState<ExcelPermission>("manual");
  const supportsAuto = supportsExcelAutoApproval(provider.kind);
  const id = useId();
  const [history, setHistory] = useState<{ tabs: ResultTab[]; latestNumber: number; selected: string; sourceId?: string }>({
    tabs: [], latestNumber: 0, selected: "",
  });
  const [runningRun, setRunningRun] = useState(false);
  const [verifyingChange, setVerifyingChange] = useState(false);
  const [inserting, setInserting] = useState<string | null>(null);
  const [confirming, setConfirming] = useState<{ runId: string; result: ExcelResultRecord } | null>(null);
  const requests = useRef(new Set<AbortController>());
  const eventNumber = useRef(0);
  const lastPreview = useRef<{ resultId: string; runId: string; validated: Promise<boolean> } | null>(null);
  const closedRun = useRef<string | null>(null);
  const mounted = useRef(false);
  const initialWorkspace = useRef(workspace);
  const running = useRef(false);
  const mutating = useRef(false);

  function changeSession(next: string | null) {
    const previous = currentSession.current;
    if (!next || (previous && previous !== next)) {
      setPermission("manual");
      setHistory((current) => ({ ...current, sourceId: undefined }));
      onResetHeader();
    }
    currentSession.current = next ?? undefined;
    setSessionId(next ?? undefined);
  }

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      for (const request of requests.current) request.abort();
      requests.current.clear();
      onBusyChange(false, initialWorkspace.current);
    };
  }, [onBusyChange]);

  const onActivity = useCallback((activity: AgentActivity) => {
    running.current = isBusy(activity);
    setRunningRun(running.current);
    onBusyChange(running.current || mutating.current, initialWorkspace.current);
  }, [onBusyChange]);

  const getResult = useCallback((resultId: string, runId: string) => {
    if (closedRun.current === runId) return;
    const revision = ++eventNumber.current;
    const controller = new AbortController();
    requests.current.add(controller);
    setHistory((current) => {
      if (current.tabs.some((tab) => tab.runId === runId)) {
        return { ...current, tabs: current.tabs.map((tab) => tab.runId === runId
          ? { ...tab, latest: revision, latestResultId: resultId, pending: true, error: undefined,
            ...(tab.latestResultId !== resultId && { applied: false, undone: false, changeError: undefined }) }
          : tab) };
      }
      const number = current.latestNumber + 1;
      const tab = { runId, number, latest: revision, latestResultId: resultId, pending: true };
      return { tabs: [...current.tabs, tab].slice(-resultTabLimit), latestNumber: number, selected: runId };
    });

    const validated = (async () => {
      let result: ExcelResultRecord | undefined;
      let error: string | undefined;
      try {
        const response = await api.getExcelResult(resultId, controller.signal);
        if (response.id !== resultId || response.book_id !== book.id) {
          throw new Error("선택한 통합 문서의 결과를 찾을 수 없습니다.");
        }
        result = response;
      } catch (failure) {
        error = errorText(failure);
      } finally {
        requests.current.delete(controller);
      }
      if (controller.signal.aborted) return false;
      setHistory((current) => {
        const previous = current.tabs.find((tab) => tab.runId === runId);
        if (!previous || revision !== previous.latest) return current;
        const replaced = result?.id !== previous.result?.id;
        const next = { ...previous, result, error, pending: false };
        return {
          ...current,
          sourceId: replaced && current.selected === runId ? undefined : current.sourceId,
          tabs: current.tabs.map((tab) => tab === previous ? next : tab),
        };
      });
      return Boolean(result);
    })();
    lastPreview.current = { resultId, runId, validated };
  }, [api, book.id]);

  const selected = history.tabs.find((tab) => tab.runId === history.selected);
  const tabId = (tab: ResultTab) => `${id}-tab-${tab.number}`;
  const panelId = (tab: ResultTab) => `${id}-panel-${tab.number}`;
  const selectedId = selected ? tabId(selected) : null;
  useEffect(() => {
    if (selectedId) document.getElementById(selectedId)?.scrollIntoView?.({ block: "nearest", inline: "nearest" });
  }, [selectedId, active]);
  useEffect(() => {
    if (!lastUndoneId) return;
    setHistory((current) => ({
      ...current,
      tabs: current.tabs.map((tab) => tab.result?.id === lastUndoneId ? { ...tab, applied: true, undone: true } : tab),
    }));
  }, [lastUndoneId]);

  function selectResult(tab: ResultTab) {
    setHistory((current) => current.selected !== tab.runId && current.tabs.some((item) => item.runId === tab.runId)
      ? { ...current, selected: tab.runId, sourceId: undefined } : current);
  }

  function closeResult(tab: ResultTab) {
    if (lastPreview.current?.runId === tab.runId) closedRun.current = tab.runId;
    const index = history.tabs.indexOf(tab);
    const next = selected !== tab ? selected : history.tabs[index + 1] ?? history.tabs[index - 1];
    setHistory((current) => ({
      ...current,
      tabs: current.tabs.filter((item) => item.runId !== tab.runId),
      selected: current.selected === tab.runId ? next?.runId ?? "" : current.selected,
      sourceId: current.selected === tab.runId ? undefined : current.sourceId,
    }));
    if (next) document.getElementById(tabId(next))?.focus();
    else agentHost.querySelector("textarea")?.focus();
  }

  function onResultKeyDown(event: KeyboardEvent<HTMLButtonElement>, index: number) {
    const { tabs } = history;
    let next: ResultTab;
    switch (event.key) {
      case "ArrowLeft": next = tabs[(index + tabs.length - 1) % tabs.length]!; break;
      case "ArrowRight": next = tabs[(index + 1) % tabs.length]!; break;
      case "Home": next = tabs[0]!; break;
      case "End": next = tabs[tabs.length - 1]!; break;
      case "Delete":
        event.preventDefault();
        closeResult(tabs[index]!);
        return;
      default: return;
    }
    event.preventDefault();
    selectResult(next);
    document.getElementById(tabId(next))?.focus();
  }

  function confirmResult(tab: ResultTab) {
    if (tab.result?.sheet && !tab.applied && !tab.pending && !tab.error && !tab.changeError &&
      !running.current && !mutating.current && !updatingBook) {
      setConfirming({ runId: tab.runId, result: tab.result });
    }
  }

  async function applyChange(
    runId: string,
    resultId: string,
    execute: () => Promise<{ undo: ExcelUndoInfo | null }>,
    validate?: () => Promise<boolean>,
  ) {
    if (!mounted.current || mutating.current || updatingBook) return;
    mutating.current = true;
    onBusyChange(true, initialWorkspace.current);
    let error: string | undefined;
    let applied = false;
    let posted = false;
    try {
      if (validate) {
        setVerifyingChange(true);
        if (!await validate()) return;
        setVerifyingChange(false);
      }
      posted = true;
      setInserting(resultId);
      const response = await execute();
      updateUndo(book.id, response.undo);
      applied = true;
    } catch (failure) {
      const latest = await refreshUndo(book.id);
      applied = latest?.result_id === resultId;
      if (!applied) error = `${errorText(failure)} Excel 상태를 확인한 후 새 미리보기를 요청하세요.`;
    } finally {
      mutating.current = false;
      setVerifyingChange(false);
      setInserting(null);
      if (mounted.current) {
        if (posted) setHistory((current) => ({
          ...current,
          tabs: current.tabs.map((item) => item.runId === runId && item.latestResultId === resultId
            ? { ...item, applied, changeError: error } : item),
        }));
        onBusyChange(running.current, initialWorkspace.current);
      }
    }
  }

  async function applyResult() {
    const tab = selected;
    if (!tab || !confirming || tab.runId !== confirming.runId || tab.result?.id !== confirming.result.id) return;
    const { result } = tab;
    if (!result.sheet || tab.applied || tab.pending || tab.error || tab.changeError || running.current) return;
    await applyChange(tab.runId, result.id, () => result.filter_action ? api.applyExcelFilter(book.id, result.id)
      : api.insertExcelChart(book.id, result.id));
  }

  function autoApprove({ bookId, resultId, sessionId: owner, runId }: ExcelAutoApproval) {
    const preview = lastPreview.current;
    if (!supportsAuto || bookId !== book.id || owner !== currentSession.current || closedRun.current === runId ||
      preview?.resultId !== resultId || preview.runId !== runId) return;
    void applyChange(runId, resultId, () => api.autoApplyExcelChange(bookId, resultId, owner, runId), async () =>
      await preview.validated && mounted.current && owner === currentSession.current &&
      closedRun.current !== runId && lastPreview.current === preview);
  }

  const approvedResult = confirming?.result;
  const approvedAction = approvedResult && excelActionLabels[approvedResult.filter_action ?? "chart"];
  return (
    <>
      {studioVisible && approvedResult?.sheet && approvedAction && (
        <ConfirmDialog tone="danger" title="Excel 변경 승인" confirmLabel={`승인 후 ${approvedAction}`}
          message={<ExcelChangeDetails book={book.name} sheet={approvedResult.sheet} action={approvedAction}
            details={approvedResult.filter_action ? approvedResult.filter_description
              : approvedResult.chart === "bar" ? "막대 차트" : "선 차트"} />}
          onConfirm={applyResult} onClose={() => setConfirming(null)} />
      )}
      {supportsAuto && (
        <div className="ss-excel__permission">
          <label>
            Excel 변경 권한
            <select className="ss-select" aria-label="Excel 변경 권한" value={permission}
              disabled={runningRun || verifyingChange || inserting !== null || updatingBook}
              onChange={(event) => setPermission(event.target.value === "auto" ? "auto" : "manual")}>
              <option value="manual">기본 승인</option>
              <option value="auto">모두 허용</option>
            </select>
          </label>
          <p className="ss-excel__policy">
            {permission === "auto" ? "이 문서와 대화에서 필터 변경이나 차트 삽입을 요청당 한 건까지 자동 적용합니다."
              : "필터 변경과 차트 삽입은 건별로 승인합니다."}
            {" "}저장은 Excel에서 직접 하세요. 자동 저장 중에는 변경할 수 없습니다.
          </p>
        </div>
      )}
      {!history.tabs.length && <EmptyState icon={<ChartColumn size={22} aria-hidden />}
        title="표와 차트 미리보기"
        description="오른쪽 에이전트에 시트 탐색, 조건 조회, 필터 또는 차트를 요청하세요." />}
      {selected && (
        <div className="ss-excel__result-navigation">
          <div role="tablist" aria-label="Excel 실행 결과" className="ss-excel__result-tabs">
            {history.tabs.map((tab, index) => (
              <button key={tab.runId} type="button" role="tab" id={tabId(tab)} aria-controls={panelId(tab)}
                aria-selected={tab === selected} tabIndex={tab === selected ? 0 : -1}
                onClick={() => selectResult(tab)} onKeyDown={(event) => onResultKeyDown(event, index)}>
                {resultLabel(tab)}
              </button>
            ))}
          </div>
          <Button size="sm" aria-label={`${resultLabel(selected)} 탭 닫기`}
            icon={<X size={14} aria-hidden />} onClick={() => closeResult(selected)}>닫기</Button>
        </div>
      )}
      {history.tabs.map((tab) => {
        const { result, applied = false, undone = false } = tab;
        const inactive = tab !== selected;
        const blocked = inserting !== null || runningRun || tab.pending || verifyingChange || updatingBook;
        return (
          <section key={tab.runId} id={panelId(tab)} role="tabpanel" aria-labelledby={tabId(tab)}
            className="ss-excel__result-panel" hidden={inactive} inert={inactive}>
            {tab.error && <InlineError error={new Error(tab.error)} />}
            {tab.changeError && <InlineError error={new Error(tab.changeError)} />}
            {tab.pending && <p role="status">결과 불러오는 중…</p>}
            {inserting === tab.latestResultId && <p role="status">Excel에 변경 적용 중…</p>}
            {result?.can_reference && (
              <label className="ss-excel__source">
                <input type="checkbox" checked={history.sourceId === result.id} disabled={blocked}
                  onChange={(event) => {
                    const checked = event.target.checked;
                    setHistory((current) => current.selected === tab.runId &&
                      current.tabs.find((item) => item.runId === tab.runId)?.result?.id === result.id
                      ? { ...current, sourceId: checked ? result.id : undefined }
                      : current);
                  }} />
                이 표에서 이어서 조회
                <span className="ss-excel__policy">전체 {result.total.toLocaleString("ko-KR")}행 사용</span>
                {headerId && history.sourceId === result.id && <span className="ss-excel__policy">원본 헤더 선택은 잠시 제외</span>}
              </label>
            )}
            {result?.filter_action && (
              <div className="ss-excel__filter">
                <p>{result.filter_description}</p>
                {result.filter_action === "filter" && (
                  <p className="ss-excel__policy">
                    기존 필터를 교체합니다. 숫자를 텍스트로 저장한 셀 등은 Excel에서 적용한 결과가 미리보기와 다를 수 있습니다.
                  </p>
                )}
                <Button size="sm" disabled={blocked || applied || !!tab.error || !!tab.changeError || !result.sheet}
                  onClick={() => confirmResult(tab)}>
                  {undone ? "되돌리기 완료" : applied ? "필터 변경 완료" : excelActionLabels[result.filter_action]}
                </Button>
              </div>
            )}
            <ExcelResults result={result ?? null} loadPage={api.getExcelPage} onInsert={() => confirmResult(tab)}
              disabled={blocked || !!tab.error || !!tab.changeError || !result?.sheet}
              inserting={inserting !== null && inserting === result?.id}
              inserted={applied} undone={undone} />
          </section>
        );
      })}
      {createPortal(
        <AgentChat workspace={workspace} provider={provider} active={active}
          sessionId={sessionId} onSessionChange={changeSession}
          activeTerminal={null} onActivity={onActivity}
          providerSwitch={providerSwitch} pickerOpen={pickerOpen} pickerFocus={pickerFocus}
          onPickerOpenChange={onPickerOpenChange}
          excel={{ bookId: book.id, sourceId: history.sourceId, headerId,
            permission, onResult: getResult, onAutoApprove: autoApprove }} />,
        agentHost,
      )}
    </>
  );
}
