import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import type { ExcelUndoInfo } from "../../api/studio";
import { useApi } from "../../state/StudioContext";
import { errorText } from "./useExcelHistory";

export function useExcelUndo(bookId: string, active: boolean) {
  const api = useApi();
  const [undoing, setUndoing] = useState(false);
  const [lastUndone, setLastUndone] = useState<ExcelUndoInfo | null>(null);
  const [undoError, setUndoError] = useState<{ bookId: string; message: string } | null>(null);
  const [undoStatus, setUndoStatus] = useState<{ bookId: string; value: ExcelUndoInfo | null; error?: string } | null>(null);
  const undoRequest = useRef<AbortController | null>(null);
  const currentBookId = useRef(bookId);
  const undo = undoStatus?.bookId === bookId ? undoStatus.value : null;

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
    if (undoing || target.book_id !== bookId || target.undo_id !== undo?.undo_id) return;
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

  return {
    undo, undoing, undoChange, refreshUndo, updateUndo,
    lastUndoneId: lastUndone?.book_id === bookId ? lastUndone.result_id : undefined,
    undoError: undoError?.bookId === bookId ? undoError.message : undefined,
    statusError: undoStatus?.bookId === bookId ? undoStatus.error : undefined,
    clearUndoError: () => setUndoError(null),
  };
}
