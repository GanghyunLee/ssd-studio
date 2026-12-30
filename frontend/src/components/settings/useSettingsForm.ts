import { useState, type FormEvent, type KeyboardEvent } from "react";

type Errors<T> = Partial<Record<keyof T, string>>;

export function useSettingsForm<T extends object>(
  initial: () => T,
  validate: (values: T) => Errors<T>,
  onSubmit: (values: T) => Promise<void>,
  onCancel: () => void,
  fieldError?: (error: unknown) => Errors<T> | undefined,
) {
  const [values, setValues] = useState(initial);
  // An undefined error map means the user has not tried to submit yet.
  const [errors, setErrors] = useState<Errors<T>>();
  const [busy, setBusy] = useState(false);
  const [submitError, setSubmitError] = useState<unknown>(null);

  function update(next: T) {
    setValues(next);
    if (errors) setErrors(validate(next));
  }

  function change<K extends keyof T>(key: K, value: T[K]) {
    update({ ...values, [key]: value });
  }

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (busy) return;
    const found = validate(values);
    setErrors(found);
    if (Object.keys(found).length) return;
    setBusy(true);
    setSubmitError(null);
    try {
      await onSubmit(values); // Success closes the form.
    } catch (error) {
      const fields = fieldError?.(error);
      if (fields) setErrors(fields);
      else setSubmitError(error);
      setBusy(false);
    }
  }

  function handleKeyDown(event: KeyboardEvent<HTMLFormElement>) {
    if (event.key === "Escape" && !busy) {
      event.stopPropagation();
      onCancel();
    }
  }

  const fieldErrors: Errors<T> = errors ?? {};
  return { values, errors: fieldErrors, busy, submitError, change, update, submit, handleKeyDown };
}
