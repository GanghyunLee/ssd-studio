import { X } from "lucide-react";
import {
  useEffect,
  useId,
  useRef,
  useState,
  type KeyboardEvent,
  type ReactNode,
  type RefObject,
} from "react";
import { createPortal } from "react-dom";
import { errorMessage } from "../../api";
import { Button, IconButton } from "./Button";

const FOCUSABLE =
  'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

export interface DialogProps {
  title: ReactNode;
  description?: ReactNode;
  onClose: () => void;
  children?: ReactNode;
  footer?: ReactNode;
  size?: "sm" | "md" | "lg";
  /** Element focused on open; default: the first focusable element of the body. */
  initialFocusRef?: RefObject<HTMLElement | null>;
  className?: string;
  closeDisabled?: boolean;
}

/**
 * Modal dialog: focus moves in and is trapped, Escape and the scrim close it, and focus returns
 * to the previously focused element on close.
 */
export function Dialog({
  title,
  description,
  onClose,
  children,
  footer,
  size = "md",
  initialFocusRef,
  className,
  closeDisabled = false,
}: DialogProps) {
  const titleId = useId();
  const descriptionId = useId();
  const panelRef = useRef<HTMLDivElement>(null);
  const onCloseRef = useRef(onClose);
  useEffect(() => {
    onCloseRef.current = onClose;
  });

  useEffect(() => {
    const previous = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    const panel = panelRef.current;
    const body = panel?.querySelector<HTMLElement>(".ss-dialog__body");
    const target =
      initialFocusRef?.current ??
      body?.querySelector<HTMLElement>(FOCUSABLE) ??
      panel?.querySelector<HTMLElement>(FOCUSABLE) ??
      panel;
    target?.focus();
    return () => {
      if (previous?.isConnected) previous.focus();
    };
    // Focus once, on open.
  }, []);

  function handleKeyDown(event: KeyboardEvent<HTMLDivElement>) {
    if (event.key === "Escape") {
      event.stopPropagation();
      if (!closeDisabled) onCloseRef.current();
      return;
    }
    if (event.key !== "Tab" || !panelRef.current) return;
    const focusable = Array.from(panelRef.current.querySelectorAll<HTMLElement>(FOCUSABLE));
    const first = focusable[0];
    const last = focusable[focusable.length - 1];
    if (!first || !last) return;
    if (event.shiftKey && document.activeElement === first) {
      event.preventDefault();
      last.focus();
    } else if (!event.shiftKey && document.activeElement === last) {
      event.preventDefault();
      first.focus();
    }
  }

  return createPortal(
    <div
      className="ss-dialog-scrim"
      onMouseDown={(event) => {
        if (!closeDisabled && event.target === event.currentTarget) onCloseRef.current();
      }}
    >
      <div
        ref={panelRef}
        className={["ss-dialog", `ss-dialog--${size}`, className].filter(Boolean).join(" ")}
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        aria-describedby={description ? descriptionId : undefined}
        tabIndex={-1}
        onKeyDown={handleKeyDown}
      >
        <header className="ss-dialog__header">
          <h2 id={titleId} className="ss-dialog__title">
            {title}
          </h2>
          <IconButton label="닫기" icon={<X size={16} aria-hidden />} disabled={closeDisabled}
            onClick={() => onCloseRef.current()} />
        </header>
        {description && (
          <p id={descriptionId} className="ss-dialog__description">
            {description}
          </p>
        )}
        <div className="ss-dialog__body">{children}</div>
        {footer && <footer className="ss-dialog__footer">{footer}</footer>}
      </div>
    </div>,
    document.body,
  );
}

export interface ConfirmDialogProps {
  title: ReactNode;
  message: ReactNode;
  confirmLabel: string;
  tone?: "default" | "danger";
  /** May reject; the error is shown in the dialog and it stays open. */
  onConfirm: () => Promise<void> | void;
  onClose: () => void;
  /** Extra content between the message and the buttons (e.g. a checkbox). */
  children?: ReactNode;
}

export function ConfirmDialog({
  title,
  message,
  confirmLabel,
  tone = "default",
  onConfirm,
  onClose,
  children,
}: ConfirmDialogProps) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const cancelRef = useRef<HTMLButtonElement>(null);

  async function confirm() {
    setBusy(true);
    setError(null);
    try {
      await onConfirm();
      onClose();
    } catch (caught) {
      setError(caught);
      setBusy(false);
    }
  }

  return (
    <Dialog
      title={title}
      onClose={busy ? () => {} : onClose}
      size="sm"
      initialFocusRef={tone === "danger" ? cancelRef : undefined}
      footer={
        <>
          <Button ref={cancelRef} variant="ghost" onClick={onClose} disabled={busy}>
            취소
          </Button>
          <Button variant={tone === "danger" ? "danger" : "primary"} busy={busy} onClick={() => void confirm()}>
            {confirmLabel}
          </Button>
        </>
      }
    >
      <div className="ss-confirm__message">{message}</div>
      {children}
      {error !== null && (
        <p className="ss-field__error" role="alert">
          {errorMessage(error)}
        </p>
      )}
    </Dialog>
  );
}
