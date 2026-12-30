import { useState, type ReactNode } from "react";

// Consent applies to one selection and one start attempt only.
export function useVmAttachment(onClose: () => void, resetExtraConsent?: () => void) {
  const [confirmed, setConfirmed] = useState(false);
  const [starting, setStarting] = useState(false);
  const [error, setError] = useState<unknown>(null);

  function reset(error: unknown = null) {
    setConfirmed(false);
    resetExtraConsent?.();
    setError(error);
  }

  async function start(request: () => Promise<void>) {
    if (starting || !confirmed) return;
    setStarting(true);
    setError(null);
    try {
      await request();
      onClose();
    } catch (caught) {
      reset(caught);
      setStarting(false);
    }
  }

  return { confirmed, setConfirmed, starting, error, reset, start };
}

export function AttachmentConsent({ attachment, valid, riskId, children }: {
  attachment: ReturnType<typeof useVmAttachment>;
  valid: boolean;
  riskId?: string;
  children: ReactNode;
}) {
  return (
    <label className="ss-vm-disk-confirm">
      <input type="checkbox" aria-describedby={riskId} disabled={!valid || attachment.starting}
        checked={attachment.confirmed} onChange={(event) => attachment.setConfirmed(event.target.checked)} />
      {children}
    </label>
  );
}
