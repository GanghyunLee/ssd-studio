import { RotateCw, TriangleExclamationPoint } from "lucide-react";
import type { ReactNode } from "react";
import { errorMessage } from "../../api";
import { Button } from "./Button";

export interface EmptyStateProps {
  icon?: ReactNode;
  title: ReactNode;
  description?: ReactNode;
  /** Actions (buttons) under the text. */
  children?: ReactNode;
  compact?: boolean;
}

export function EmptyState({ icon, title, description, children, compact = false }: EmptyStateProps) {
  return (
    <div className={compact ? "ss-empty ss-empty--compact" : "ss-empty"}>
      {icon && <div className="ss-empty__icon">{icon}</div>}
      <p className="ss-empty__title">{title}</p>
      {description && <div className="ss-empty__description">{description}</div>}
      {children && <div className="ss-empty__actions">{children}</div>}
    </div>
  );
}

export interface InlineErrorProps {
  error: unknown;
  /** Short context such as "프로젝트 목록을 불러오지 못했습니다". */
  title?: string;
  onRetry?: () => void;
}

/** Error line with the server's message and an optional retry. */
export function InlineError({ error, title, onRetry }: InlineErrorProps) {
  return (
    <div className="ss-inline-error" role="alert">
      <TriangleExclamationPoint size={14} aria-hidden className="ss-inline-error__icon" />
      <div className="ss-inline-error__text">
        {title && <strong>{title}</strong>}
        <span>{errorMessage(error)}</span>
      </div>
      {onRetry && (
        <Button size="sm" variant="ghost" icon={<RotateCw size={12} aria-hidden />} onClick={onRetry}>
          다시 시도
        </Button>
      )}
    </div>
  );
}

type BadgeTone = "neutral" | "accent" | "warning" | "danger" | "success" | "subtle";

export function Badge({
  tone = "neutral",
  children,
  title,
}: {
  tone?: BadgeTone;
  children: ReactNode;
  title?: string;
}) {
  return (
    <span className={`ss-badge ss-badge--${tone}`} title={title}>
      {children}
    </span>
  );
}
