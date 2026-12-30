import { cloneElement, useId, type ComponentPropsWithRef, type ReactElement, type ReactNode } from "react";

export interface FieldProps {
  label: ReactNode;
  hint?: ReactNode;
  error?: ReactNode;
  /** Shown after the label, e.g. "(선택)". */
  optional?: boolean;
  /** A single input/select/textarea; it receives `id` and the describing ids. */
  children: ReactElement<{ id?: string; "aria-describedby"?: string; "aria-invalid"?: boolean }>;
  /** Shown on the control's row, after it (e.g. a "찾아보기…" button). */
  action?: ReactNode;
  className?: string;
}

/** Label + control + hint/error, wired for screen readers. */
export function Field({ label, hint, error, optional = false, children, action, className }: FieldProps) {
  const id = useId();
  const hintId = `${id}-hint`;
  const errorId = `${id}-error`;
  // The hint is not rendered while an error is shown, so only the error describes the control then.
  const describedBy = error ? errorId : hint ? hintId : undefined;
  const control = cloneElement(children, {
    id,
    "aria-describedby": describedBy,
    "aria-invalid": error ? true : undefined,
  });
  return (
    <div className={className ? `ss-field ${className}` : "ss-field"}>
      <label className="ss-field__label" htmlFor={id}>
        {label}
        {optional && <span className="ss-field__optional"> (선택)</span>}
      </label>
      {action ? (
        <div className="ss-field__row">
          {control}
          {action}
        </div>
      ) : (
        control
      )}
      {hint && !error && (
        <p id={hintId} className="ss-field__hint">
          {hint}
        </p>
      )}
      {error && (
        <p id={errorId} className="ss-field__error" role="alert">
          {error}
        </p>
      )}
    </div>
  );
}

type TextFieldProps = Omit<FieldProps, "children"> &
  Pick<ComponentPropsWithRef<"input">, "ref" | "autoFocus" | "inputMode" | "placeholder"> & {
    value: string;
    onValueChange: (value: string) => void;
    mono?: boolean;
  };

export function TextField({
  value, onValueChange, mono, ref, autoFocus, inputMode, placeholder, ...field
}: TextFieldProps) {
  return <Field {...field}>
    <input ref={ref} className={mono ? "ss-input ss-input--mono" : "ss-input"}
      value={value} onChange={(event) => onValueChange(event.currentTarget.value)}
      placeholder={placeholder} autoFocus={autoFocus} inputMode={inputMode}
      autoComplete="off" spellCheck={mono && !inputMode ? false : undefined} />
  </Field>;
}
