import { useLayoutEffect, useState } from "react";
import { readStored, writeStored } from "../../state/storage";

const DEFAULT = 3;
const MAX = 8;

function storageKey(dev: boolean, session: string) {
  return `${dev ? "dev-agent" : "agent"}.maxSubagents.${session}`;
}

function readLimit(dev: boolean, session?: string) {
  if (!session) return DEFAULT;
  return readStored(storageKey(dev, session), (value) =>
    typeof value === "number" && Number.isInteger(value) && value >= 1 && value <= MAX ? value : null,
  ) ?? DEFAULT;
}

export function saveLimit(dev: boolean, session: string, value: number | null) {
  writeStored(storageKey(dev, session), value === DEFAULT ? null : value);
}

export function copyLimit(dev: boolean, from: string, to: string) {
  if (from !== to) saveLimit(dev, to, readLimit(dev, from));
}

export function useSubagentLimit(
  dev: boolean, session?: string, draftLimit?: number, onDraftChange?: (value: number) => void,
) {
  const [choice, setChoice] = useState(() => ({ session, value: session ? readLimit(dev, session) : draftLimit ?? DEFAULT }));
  useLayoutEffect(() => {
    if (choice.session === session) return;
    // A draft only receives an ID when the first message is sent.
    if (!choice.session && session && choice.value !== DEFAULT) {
      if (!onDraftChange) saveLimit(dev, session, choice.value);
      setChoice({ session, value: choice.value });
    } else {
      setChoice({ session, value: readLimit(dev, session) });
    }
  }, [dev, session, choice, onDraftChange]);

  const control = (
    <label className="alc-runtime-section ss-subagent-limit">
      <span className="alc-runtime-heading">동시 서브에이전트 <strong>{choice.value}개</strong></span>
      <input
        type="range" min={1} max={MAX} step={1} value={choice.value}
        aria-label="동시 서브에이전트 최대 개수" aria-valuetext={`${choice.value}개`}
        onChange={(event) => {
          const value = event.currentTarget.valueAsNumber;
          setChoice({ session, value });
          if (session) saveLimit(dev, session, value);
          else onDraftChange?.(value);
        }}
      />
      <span className="alc-runtime-description">이 대화의 다음 요청부터 적용 · 1~{MAX}개</span>
    </label>
  );
  return { value: choice.value, control };
}
