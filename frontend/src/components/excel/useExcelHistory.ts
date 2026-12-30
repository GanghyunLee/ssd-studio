import { useCallback, useEffect, useRef, useState } from "react";
import type { ExcelResultRecord } from "../../api/studio";
import { useStudioDeps } from "../../state/StudioContext";
import type { ExcelAutoApproval, ExcelToolResult } from "./excelApproval";

export function errorText(error: unknown) {
  return error instanceof Error ? error.message : "요청에 실패했습니다.";
}

export interface ResultTab {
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

export function useExcelHistory(bookId: string, lastUndoneId?: string) {
  const { api } = useStudioDeps();
  const [inspecting, setInspecting] = useState(false);
  const [history, setHistory] = useState<{ tabs: ResultTab[]; latestNumber: number; selected: string; sourceId?: string }>({
    tabs: [], latestNumber: 0, selected: "",
  });
  const requests = useRef(new Map<string, AbortController>());
  const eventNumber = useRef(0);
  const lastPreview = useRef<{ resultId: string; runId: string; validated: Promise<boolean> } | null>(null);
  const closedRun = useRef<string | null>(null);

  useEffect(() => () => {
    for (const request of requests.current.values()) request.abort();
    requests.current.clear();
  }, []);

  const getResult = useCallback(({ resultId, internal }: ExcelToolResult, runId: string) => {
    setInspecting(internal);
    if (internal || closedRun.current === runId) return;
    const previous = requests.current.get(runId);
    if (previous && lastPreview.current?.runId === runId && lastPreview.current.resultId === resultId) return;
    previous?.abort();
    const revision = ++eventNumber.current;
    const controller = new AbortController();
    requests.current.set(runId, controller);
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
        if (response.id !== resultId || response.book_id !== bookId) {
          throw new Error("선택한 통합 문서의 결과를 찾을 수 없습니다.");
        }
        result = response;
      } catch (failure) {
        error = errorText(failure);
      } finally {
        if (requests.current.get(runId) === controller) requests.current.delete(runId);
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
  }, [api, bookId]);

  const selected = history.tabs.find((tab) => tab.runId === history.selected);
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

  function closeTab(tab: ResultTab) {
    requests.current.get(tab.runId)?.abort();
    if (lastPreview.current?.runId === tab.runId) closedRun.current = tab.runId;
    const index = history.tabs.indexOf(tab);
    const next = selected !== tab ? selected : history.tabs[index + 1] ?? history.tabs[index - 1];
    setHistory((current) => ({
      ...current,
      tabs: current.tabs.filter((item) => item.runId !== tab.runId),
      selected: current.selected === tab.runId ? next?.runId ?? "" : current.selected,
      sourceId: current.selected === tab.runId ? undefined : current.sourceId,
    }));
    return next;
  }

  function approvalCheck({ runId, resultId }: ExcelAutoApproval) {
    const preview = lastPreview.current;
    if (closedRun.current === runId || preview?.runId !== runId || preview.resultId !== resultId) return;
    return {
      validated: preview.validated,
      isCurrent: () => closedRun.current !== runId && lastPreview.current === preview,
    };
  }

  return { history, setHistory, selected, selectResult, closeTab, getResult, inspecting,
    setInspecting, approvalCheck };
}
