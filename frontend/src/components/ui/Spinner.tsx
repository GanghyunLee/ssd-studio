import type { ReactNode } from "react";

export function Spinner({ size = 14, label }: { size?: number; label?: string }) {
  return (
    <span
      className="ss-spinner"
      style={{ width: size, height: size }}
      role={label ? "status" : undefined}
      aria-label={label}
      aria-hidden={label ? undefined : true}
    />
  );
}

/** Centered loading line for lists and panels. */
export function LoadingBlock({ children = "불러오는 중…" }: { children?: ReactNode }) {
  return (
    <div className="ss-loading" role="status">
      <Spinner />
      <span>{children}</span>
    </div>
  );
}
