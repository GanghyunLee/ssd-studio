import { X } from "lucide-react";
import {
  useEffect,
  useId,
  useLayoutEffect,
  useRef,
  useState,
  type KeyboardEvent,
  type ReactNode,
  type RefObject,
} from "react";
import { createPortal } from "react-dom";
import { errorMessage } from "../../api";
import { Button, IconButton } from "./Button";

function tabStops(root: HTMLElement) {
  const elements = root.querySelectorAll<HTMLElement>("a[href], button, input, select, textarea, summary, [tabindex]");
  return Array.from(elements).filter((element) => {
    if (element.tabIndex < 0 || element.matches(":disabled, input[type=hidden]") ||
        element.closest("[hidden], [inert]")) return false;
    const closed = element.closest("details:not([open])");
    if (closed && !closed.querySelector(":scope > summary")?.contains(element)) return false;
    // checkVisibility also excludes controls inside display:none containers.
    if (element.checkVisibility) return element.checkVisibility({ visibilityProperty: true });
    const style = getComputedStyle(element);
    return style.visibility !== "hidden" && style.display !== "none";
  });
}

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
    const parentDialog = previous?.closest<HTMLElement>('[role="dialog"]');
    const panel = panelRef.current;
    if (!panel) return;
    const initial = initialFocusRef?.current;
    if (initial) initial.focus();
    else {
      const stops = tabStops(panel);
      (stops.find((node) => node.closest(".ss-dialog__body")) ?? stops[0] ?? panel).focus();
    }
    return () => {
      if (previous?.isConnected) previous.focus();
      // A refresh in the parent dialog can remove the button that opened this one.
      if (document.activeElement === document.body && parentDialog?.isConnected) {
        parentDialog.focus({ preventScroll: true });
      }
    };
    // Focus once, on open.
  }, []);

  useLayoutEffect(() => {
    const panel = panelRef.current;
    const active = document.activeElement;
    // Disabling the focused action can otherwise move Tab to the page behind this dialog.
    if (closeDisabled && panel && (active === document.body || (panel.contains(active) && active?.matches(":disabled")))) {
      panel.focus({ preventScroll: true });
    }
  }, [closeDisabled]);

  function handleKeyDown(event: KeyboardEvent<HTMLDivElement>) {
    if (event.defaultPrevented || event.nativeEvent.isComposing || event.keyCode === 229) return;
    if (event.key === "Escape") {
      event.stopPropagation();
      if (!closeDisabled) onCloseRef.current();
      return;
    }
    if (event.key !== "Tab" || !panelRef.current) return;
    const focusable = tabStops(panelRef.current);
    const first = focusable[0];
    const last = focusable[focusable.length - 1];
    if (!first || !last || document.activeElement === panelRef.current) {
      event.preventDefault();
      (event.shiftKey ? last : first)?.focus();
      return;
    }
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
        if (event.target !== event.currentTarget) return;
        event.preventDefault();
        if (!closeDisabled) onCloseRef.current();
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
    if (busy) return;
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
      onClose={onClose}
      closeDisabled={busy}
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
