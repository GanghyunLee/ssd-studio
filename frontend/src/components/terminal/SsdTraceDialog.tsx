import { useMemo, useState } from "react";
import type { SsdObservation, SsdRule, SsdTraceEntry } from "../../api";
import { useApi } from "../../state/StudioContext";
import { Button } from "../ui/Button";
import { Dialog } from "../ui/Dialog";
import { InlineError } from "../ui/Feedback";
import { Field } from "../ui/Field";
import { MIB, traceData } from "./ssdProfileJson";

const TRACE_EXAMPLE: SsdTraceEntry = {
  // Security Send, CID 1, CDW11 = 2. The CQE reports success with phase bit 1.
  sqe: "81000100" + "00".repeat(40) + "02000000" + "00".repeat(16),
  cqe: "00".repeat(12) + "01000100",
  buffer: "1122",
};

export interface TraceImport {
  rules?: SsdRule[];
  preserved?: number;
  observations: SsdObservation[];
  counts: string;
}

export function SsdTraceDialog({ draft, onCancel, onImported }: {
  draft: SsdRule[] | null;
  onCancel: () => void;
  onImported: (result: TraceImport) => void;
}) {
  const api = useApi();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [trace, setTraceText] = useState("");
  const [accepted, setAccepted] = useState(false);
  function setTrace(text: string) {
    setAccepted(false);
    setTraceText(text);
  }
  const parsedTrace = useMemo(() => {
    if (!trace.trim()) return null;
    try {
      return { data: traceData(trace) };
    } catch (error) {
      return { error };
    }
  }, [trace]);
  const loss = parsedTrace?.data && (parsedTrace.data.dropped || parsedTrace.data.missed)
    ? { dropped: parsedTrace.data.dropped, missed: parsedTrace.data.missed } : null;

  async function appendTrace() {
    if (busy || !parsedTrace || (loss && !accepted)) return;
    setBusy(true);
    setError(null);
    try {
      if (!draft) throw new Error("기존 응답 규칙을 JSON 배열로 입력하세요.");
      if (!parsedTrace.data) throw parsedTrace.error;
      const { entries, observations } = parsedTrace.data;
      const converted = entries.length
        ? await api.convertSsdTrace(entries, draft, loss ? { ...loss, accept_incomplete: true } : undefined)
        : null;
      const counts = loss ? `누락이 있는 기록을 가져왔습니다. dropped ${loss.dropped}건 · missed ${loss.missed}건` : "";
      onImported({ ...converted, counts, observations });
    } catch (caught) {
      setError(caught);
      setBusy(false);
    }
  }

  return (
    <Dialog title="외부 명령 기록 추가" size="lg" onClose={onCancel} closeDisabled={busy}
      description="기록에 보안 데이터가 포함될 수 있습니다. Studio 서버에서만 변환하며 실제 장치에는 명령을 보내지 않습니다."
      footer={<>
        <Button variant="ghost" disabled={busy} onClick={onCancel}>취소</Button>
        <Button variant="primary" disabled={!parsedTrace || (!!loss && !accepted)} busy={busy} onClick={() => void appendTrace()}>규칙으로 변환해 추가</Button>
      </>}>
      <p>변환한 규칙은 편집기에서 검토한 뒤 직접 저장하세요. 외부 기록은 직접 정의로 저장됩니다.</p>
      <p>같은 장치의 기록을 완료 순서로 입력하세요. 기존 규칙과 중복되는 명령은 마지막 응답으로 교체합니다.</p>
      <Field label="수집 파일 (JSON 또는 JSONL)" hint="파일 72 MiB 이하 · 세션당 16,384건 · 버퍼 합계 32 MiB 이하">
        <input type="file" accept=".json,.jsonl" disabled={busy} onChange={async (event) => {
          const file = event.target.files?.[0];
          if (!file) return;
          event.target.value = "";
          setBusy(true);
          setTrace("");
          setError(null);
          try {
            if (file.size > 72 * MIB) throw new Error("파일은 72 MiB 이하만 불러올 수 있습니다.");
            setTrace(await file.text());
          } catch (caught) {
            setError(caught);
          } finally {
            setBusy(false);
          }
        }} />
      </Field>
      {trace.length > MIB ? <p>기록 {(trace.length / MIB).toFixed(1)} MiB를 불러왔습니다.</p> :
      <Field label="외부 명령 기록 (JSON 배열)"
        hint="sqe는 64바이트, cqe는 CID가 같은 관리 큐(SQID 0)의 16바이트입니다. buffer에는 Send 입력 또는 성공한 읽기 결과를 입력하세요. 모두 16진수이며 전송이 없으면 빈 문자열입니다.">
        <textarea className="ss-textarea ss-input--mono" spellCheck={false} rows={10} disabled={busy}
          value={trace} onChange={(e) => { setTrace(e.target.value); setError(null); }} />
      </Field>}
      {loss && <>
        <p role="alert" className="ss-field__error">수집 기록이 불완전합니다. 수집기에서 제외한 명령(dropped) {loss.dropped}건 · Kprobe 누락(missed) {loss.missed}건</p>
        <label className="ss-vm-disk-confirm">
          <input type="checkbox" disabled={busy} checked={accepted} onChange={(e) => setAccepted(e.target.checked)} />
          누락된 명령이 있음을 확인하고 이 기록을 가져옵니다
        </label>
      </>}
      <div className="ss-vm-dock__row">
        <Button size="sm" disabled={busy || !!parsedTrace} onClick={() => setTrace(JSON.stringify([TRACE_EXAMPLE], null, 2))}>
          Security Send 예시 넣기
        </Button>
        <span className="ss-muted">opcode 0x81 · CDW11 2 · 입력 1122</span>
      </div>
      {error != null && <InlineError title="규칙으로 변환하지 못했습니다" error={error} />}
    </Dialog>
  );
}
