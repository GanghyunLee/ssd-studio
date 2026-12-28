import { CircleCheck, TriangleExclamationPoint, X } from "lucide-react";
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
  type ReactNode,
} from "react";
import { errorMessage } from "../../api";
import { useStudioDeps } from "../../state/StudioContext";

interface Toast {
  id: number;
  tone: "info" | "error";
  message: string;
}

interface NotifyApi {
  info: (message: string) => void;
  /** For failed actions without an inline place to show the error (e.g. closing a tab). */
  error: (title: string, error?: unknown) => void;
}

const NotifyContext = createContext<NotifyApi | null>(null);

const TOAST_MS = 5000;

export function ToastProvider({ children }: { children: ReactNode }) {
  const { session } = useStudioDeps();
  // Once the session ends the full-page notice says it all; the failed request that ended it
  // (and anything still in flight) would only add a stale "세션이 만료되었습니다" toast on top.
  const sessionEnded = useSyncExternalStore(session.subscribe, session.isExpired);
  const [toasts, setToasts] = useState<Toast[]>([]);
  const nextId = useRef(1);

  const dismiss = useCallback((id: number) => {
    setToasts((previous) => previous.filter((toast) => toast.id !== id));
  }, []);

  const push = useCallback(
    (tone: Toast["tone"], message: string) => {
      if (session.isExpired()) return;
      const id = nextId.current++;
      setToasts((previous) => [...previous.slice(-3), { id, tone, message }]);
    },
    [session],
  );

  const api = useMemo<NotifyApi>(
    () => ({
      info: (message) => push("info", message),
      error: (title, error) => push("error", error === undefined ? title : `${title}: ${errorMessage(error)}`),
    }),
    [push],
  );

  return (
    <NotifyContext.Provider value={api}>
      {children}
      <div className="ss-toasts" role="region" aria-label="알림" aria-live="polite">
        {!sessionEnded && toasts.map((toast) => <ToastView key={toast.id} toast={toast} onDismiss={dismiss} />)}
      </div>
    </NotifyContext.Provider>
  );
}

function ToastView({ toast, onDismiss }: { toast: Toast; onDismiss: (id: number) => void }) {
  const [hovered, setHovered] = useState(false);
  const [focused, setFocused] = useState(false);
  useEffect(() => {
    if (hovered || focused) return;
    const timer = setTimeout(() => onDismiss(toast.id), TOAST_MS);
    return () => clearTimeout(timer);
  }, [toast.id, onDismiss, hovered, focused]);
  return (
    <div className={`ss-toast ss-toast--${toast.tone}`} role={toast.tone === "error" ? "alert" : "status"}
      onMouseEnter={() => setHovered(true)} onMouseLeave={() => setHovered(false)}
      onFocus={() => setFocused(true)} onBlur={() => setFocused(false)}>
      {toast.tone === "error" ? (
        <TriangleExclamationPoint size={14} aria-hidden className="ss-toast__icon" />
      ) : (
        <CircleCheck size={14} aria-hidden className="ss-toast__icon" />
      )}
      <span className="ss-toast__message">{toast.message}</span>
      <button type="button" className="ss-toast__close" aria-label="알림 닫기" onClick={() => onDismiss(toast.id)}>
        <X size={12} aria-hidden />
      </button>
    </div>
  );
}

export function useNotify(): NotifyApi {
  const context = useContext(NotifyContext);
  if (!context) throw new Error("useNotify must be used inside ToastProvider");
  return context;
}
