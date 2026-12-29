import { useState } from "react";
import type { SsdCollection, SsdObservation, SsdRule } from "../../api";
import { useApi } from "../../state/StudioContext";
import { useResource } from "../../state/useResource";
import { Button } from "../ui/Button";
import { Dialog } from "../ui/Dialog";
import { InlineError } from "../ui/Feedback";
import { SsdPager } from "./SsdPager";

const names: Record<number, string> = {
  0x09: "Set Features", 0x0a: "Get Features", 0x10: "Firmware Commit",
  0x11: "Firmware Download", 0x80: "Format NVM", 0x84: "Sanitize",
};

export function Observations({ items }: { items: SsdObservation[] }) {
  const [page, setPage] = useState(0);
  const start = page < items.length ? page : 0;
  const size = 32;
  if (!items.length) return null;
  return <details className="ss-ssd-help" open>
    <summary>관찰 전용 명령 {items.length}종 · 프로파일에 저장되지 않음</summary>
    <p>같은 명령의 마지막 결과입니다. 실장치에 재전송하지 않습니다. 가상 SSD는 지원하는 명령을 자체 처리합니다.</p>
    <SsdPager label="관찰 기록" count={items.length} start={start} size={size} onChange={setPage} />
    <div key={start} style={{ maxHeight: "12rem", overflow: "auto" }}>
      {items.slice(start, start + size).map((item, i) => <p key={i}>
        <strong>{names[item.opcode] ?? "Admin"} 0x{item.opcode.toString(16)}</strong>
        {" · "}NSID {item.nsid} · {item.count}회 · 상태 {item.status} · DW0 {item.result}
        <br /><code>CDW10–15 {item.cdw.map((v) => v.toString(16).padStart(8, "0")).join(" ")}</code>
      </p>)}
    </div>
  </details>;
}

export function SsdCollector({ remote, base, onCancel, onImported }: {
  remote: { id: string; version: string; label: string };
  base: SsdRule[];
  onCancel: () => void;
  onImported: (result: SsdCollection) => void;
}) {
  const api = useApi();
  const target = { environment_id: remote.id, connection_version: remote.version };
  const session = useResource(remote.id + remote.version, (signal) => api.ssdCollectionSession(target, signal));
  const current = session.data;
  const [confirmed, setConfirmed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const valid = current && session.status !== "loading" && !session.error && !current.oversize_count;
  async function collect() {
    if (busy || !valid || !current || !confirmed) return;
    setBusy(true);
    setError(null);
    try {
      onImported(await api.collectSsdTrace({ ...current, ...target, base }));
    } catch (caught) {
      setError(caught);
      setBusy(false);
      setConfirmed(false);
    }
  }
  return <Dialog title="호스트 수집 종료 및 가져오기" onClose={onCancel} closeDisabled={busy}
    footer={<>
      <Button variant="ghost" disabled={busy} onClick={onCancel}>취소</Button>
      <Button variant="primary" busy={busy} disabled={!confirmed || !valid}
        onClick={() => void collect()}>수집 종료 및 가져오기</Button>
    </>}>
    <p><strong>{remote.label}</strong>에서 관리자가 미리 시작한 Linux 6.12 수집기(ssd_capture)의 결과를 읽습니다. 최초 읽기 시 수집이 종료됩니다. 모듈은 관리자가 별도로 제거해야 합니다.</p>
    {session.status === "loading" && <p>수집 세션 조회 중…</p>}
    {session.error != null && <InlineError error={session.error} />}
    {current && <p>PCI {current.bdf} · 세션 {current.session_id.slice(0, 8)} · {current.stopped ? "종료됨" : "수집 중"}
      <br />{current.include_vendor ? "Vendor 및 Telemetry 포함 · Vendor Send 입력 원문에 민감한 정보가 포함될 수 있습니다" : "Vendor 수집 제외"}</p>}
    {current?.max_payload_bytes != null && <p>관측한 최대 요청 크기 {current.max_payload_bytes}바이트</p>}
    {!!current?.oversize_count && <p role="alert" className="ss-field__error">
      <strong>수집 기록이 불완전합니다.</strong> 전송 한도를 초과한 요청 {current.oversize_count}건이 누락되었습니다.
      이 화면에서는 수집을 종료하거나 가져올 수 없습니다. 일부 기록을 사용하려면 호스트에서
      <code> convert.py --allow-incomplete </code>로 변환한 JSON 파일을 ‘외부 명령 기록 추가’에서 불러오세요.
    </p>}
    <Button size="sm" disabled={busy} onClick={() => { setConfirmed(false); setError(null); session.reload(); }}>세션 새로고침</Button>
    <label className="ss-vm-disk-confirm">
      <input type="checkbox" checked={confirmed} disabled={busy || !valid} onChange={(e) => setConfirmed(e.target.checked)} />
      {current?.stopped ? "종료된 기록을 가져오고" : "이 호스트의 수집을 종료하고"} 같은 명령은 마지막 응답으로 교체합니다
    </label>
    {error != null && <InlineError error={error} title="수집 결과를 가져오지 못했습니다" />}
  </Dialog>;
}
