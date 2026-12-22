import { useState } from "react";
import type { SsdCommand, SsdProfile, SsdProfileSummary, SsdReplay, SsdRule, SsdTraceEntry } from "../../api";
import { useBootstrap } from "../../state/catalog";
import { useApi } from "../../state/StudioContext";
import { useResource } from "../../state/useResource";
import { Button } from "../ui/Button";
import { ConfirmDialog, Dialog } from "../ui/Dialog";
import { Badge, InlineError } from "../ui/Feedback";
import { Field } from "../ui/Field";
import { LoadingBlock } from "../ui/Spinner";

const EXAMPLE: SsdRule = {
  opcode: 2, nsid: 4294967295, cdw: [2, 0, 0, 0, 0, 0], offset: 0, length: 4,
  payload: "", status: 0, data: "002c0100",
};

const TRACE_EXAMPLE: SsdTraceEntry = {
  // Security Send, CID 1, CDW11 = 2. The CQE reports success with phase bit 1.
  sqe: "81000100" + "00".repeat(40) + "02000000" + "00".repeat(16),
  cqe: "00".repeat(12) + "01000100",
  buffer: "1122",
};

const OPERATIONS: Record<number, string> = {
  2: "Get Log Page", 6: "Identify", 129: "Security Send", 130: "Security Receive",
};

const SOURCES = { captured: "장치 수집", defined: "직접 정의" };
const ACTIONS = { respond: "규칙 응답", emulate: "QEMU 기본 처리", abort: "명령 중단 (Abort)" };

type View =
  | { page: "list" | "capture" }
  | { page: "open"; id: string }
  | { page: "delete"; profile: SsdProfileSummary }
  | { page: "edit"; profile?: SsdProfile }
  | { page: "detail"; profile: SsdProfile };

function parseJson(text: string) {
  try {
    return JSON.parse(text);
  } catch {
    throw new Error("JSON 형식을 확인하세요. 키와 문자열은 큰따옴표로 감싸세요.");
  }
}

function commandText({ opcode, nsid, cdw, offset, length, payload }: SsdRule) {
  return JSON.stringify({ opcode, nsid, cdw, offset, length, payload });
}

export function SsdProfilesDialog({ onClose }: { onClose: () => void }) {
  const api = useApi();
  const [view, setView] = useState<View>({ page: "list" });
  const opening = view.page === "open" ? view.id : null;
  const list = useResource(view.page === "list" ? "profiles" : null, (signal) => api.listSsdProfiles(signal));
  const detail = useResource(opening, (signal) => api.getSsdProfile(opening!, signal));

  function back() {
    setView({ page: "list" });
  }
  function inspect(profile: SsdProfile) {
    setView({ page: "detail", profile });
  }

  if (view.page === "delete") {
    const { id, name, revision } = view.profile;
    return <ConfirmDialog title="SSD 프로파일 삭제" tone="danger" confirmLabel="프로파일 삭제" onClose={back}
      message={<p><strong>{name}</strong> ({id.slice(0, 8)})의 모든 응답 규칙을 삭제합니다. 실행 중인 VM에는 변경이 적용되지 않습니다.</p>}
      onConfirm={() => api.deleteSsdProfile(id, revision)} />;
  }
  if (view.page === "capture") return <ProfileEditor capture onCancel={back} onSaved={inspect} />;
  if (view.page === "edit") {
    const { profile } = view;
    return <ProfileEditor profile={profile} onCancel={() => profile ? inspect(profile) : back()} onSaved={inspect} />;
  }
  const profile = view.page === "detail" ? view.profile : detail.data;
  if (profile) {
    return <ProfileDetail profile={profile} onBack={back} onEdit={() => setView({ page: "edit", profile })} />;
  }
  if (opening) {
    return <Dialog title="SSD 프로파일 조회" onClose={back}>
      {detail.error != null ? <InlineError error={detail.error} onRetry={detail.reload} />
        : <LoadingBlock>응답 규칙을 읽는 중…</LoadingBlock>}
    </Dialog>;
  }
  return (
    <Dialog title="SSD 프로파일 관리" size="lg" onClose={onClose}
      description="Studio에 저장한 프로파일을 여러 VM에서 재사용할 수 있습니다. 수정과 삭제는 실행 중인 VM에 영향을 주지 않습니다.">
      <div className="ss-vm-dock__row">
        <Button variant="primary" onClick={() => setView({ page: "capture" })}>로컬 NVMe 수집</Button>
        <Button onClick={() => setView({ page: "edit" })}>규칙으로 만들기</Button>
        <Button variant="ghost" onClick={list.reload}>새로고침</Button>
      </div>
      {list.status === "loading" && <LoadingBlock>프로파일 목록을 읽는 중…</LoadingBlock>}
      {list.error != null && <InlineError error={list.error} onRetry={list.reload} />}
      {list.data && (list.data.profiles.length === 0 ? <p>저장한 SSD 프로파일이 없습니다.</p> :
        <ul className="ss-vm-list" aria-label="저장한 프로파일">
          {list.data.profiles.map((item) => (
            <li className="ss-vm-list__item" key={item.id}>
              <div className="ss-vm-list__main">
                <div className="ss-vm-dock__row">
                  <strong>{item.name}</strong><code className="ss-muted" title={item.id}>{item.id.slice(0, 8)}</code>
                </div>
                <span className="ss-muted">장치 수집 {item.captured_count}개 · 직접 정의 {item.rule_count - item.captured_count}개</span>
              </div>
              <div className="ss-vm-dock__row">
                <Button size="sm" onClick={() => setView({ page: "open", id: item.id })}>규칙 보기</Button>
                <Button size="sm" variant="ghost" onClick={() => setView({ page: "delete", profile: item })}>삭제</Button>
              </div>
            </li>
          ))}
        </ul>
      )}
    </Dialog>
  );
}

interface EditorProps {
  capture?: boolean;
  profile?: SsdProfile;
  onCancel: () => void;
  onSaved: (profile: SsdProfile) => void;
}

function ProfileEditor({ capture, profile, onCancel, onSaved }: EditorProps) {
  const api = useApi();
  const { host } = useBootstrap();
  const [attempt, setAttempt] = useState(0);
  const inventory = useResource(capture ? String(attempt) : null, (signal) => api.listSsdDevices(signal));
  const [deviceId, setDeviceId] = useState("");
  const [confirmed, setConfirmed] = useState(false);
  const [name, setName] = useState(profile?.name ?? "");
  const [rules, setRules] = useState(() => profile ? JSON.stringify(profile.rules, null, 2) : "");
  const [trace, setTrace] = useState<string | null>(null);
  const [added, setAdded] = useState(0);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const selected = inventory.data?.devices.find((d) => d.id === deviceId);
  const ready = name.trim() && (capture ? selected && confirmed : rules.trim());

  function refresh() {
    setAttempt((n) => n + 1);
    setDeviceId("");
    setConfirmed(false);
    setError(null);
  }

  async function appendTrace() {
    if (busy || !trace?.trim()) return;
    setBusy(true);
    setError(null);
    try {
      const draft = rules.trim() ? parseJson(rules) : [];
      if (!Array.isArray(draft)) throw new Error("기존 응답 규칙을 JSON 배열로 입력하세요.");
      const entries = parseJson(trace);
      if (!Array.isArray(entries)) throw new Error("외부 명령 기록을 JSON 배열로 입력하세요.");
      const converted = await api.convertSsdTrace(entries);
      setRules(JSON.stringify([...draft, ...converted.rules], null, 2));
      setAdded(converted.rules.length);
      setTrace(null);
    } catch (caught) {
      setError(caught);
    } finally {
      setBusy(false);
    }
  }

  async function save() {
    if (!ready || busy) return;
    setBusy(true);
    setError(null);
    try {
      if (capture) {
        onSaved(await api.captureSsdProfile(deviceId, name.trim()));
      } else {
        const input = { name: name.trim(), rules: parseJson(rules) };
        if (!Array.isArray(input.rules)) throw new Error("규칙을 JSON 배열로 입력하세요.");
        onSaved(profile ? await api.updateSsdProfile(profile.id, { ...input, revision: profile.revision })
          : await api.createSsdProfile(input));
      }
    } catch (caught) {
      setConfirmed(false);
      setError(caught);
      setBusy(false);
    }
  }

  if (trace !== null) {
    const back = () => { setTrace(null); setError(null); };
    return (
      <Dialog title="외부 명령 기록 추가" size="lg" onClose={busy ? () => {} : back}
        description="기록에 보안 데이터가 포함될 수 있습니다. Studio 서버에서만 변환하며 실제 장치에는 명령을 보내지 않습니다."
        footer={<>
          <Button variant="ghost" disabled={busy} onClick={back}>취소</Button>
          <Button variant="primary" disabled={!trace.trim()} busy={busy} onClick={() => void appendTrace()}>규칙으로 변환해 추가</Button>
        </>}>
        <p>변환한 규칙은 편집기에서 검토한 뒤 직접 저장하세요. 외부 기록은 직접 정의로 저장됩니다.</p>
        <Field label="외부 명령 기록 (JSON 배열)"
          hint="sqe는 64바이트, cqe는 CID가 같은 관리 큐(SQID 0)의 16바이트입니다. buffer에는 Send 입력 또는 성공한 읽기 결과를 입력하세요. 모두 16진수이며 전송이 없으면 빈 문자열입니다.">
          <textarea className="ss-textarea ss-input--mono" spellCheck={false} rows={10} disabled={busy}
            value={trace} onChange={(e) => { setTrace(e.target.value); setError(null); }} />
        </Field>
        <div className="ss-vm-dock__row">
          <Button size="sm" disabled={busy || !!trace.trim()} onClick={() => setTrace(JSON.stringify([TRACE_EXAMPLE], null, 2))}>
            Security Send 예시 넣기
          </Button>
          <span className="ss-muted">opcode 0x81 · CDW11 2 · 입력 1122</span>
        </div>
        {error != null && <InlineError title="규칙으로 변환하지 못했습니다" error={error} />}
      </Dialog>
    );
  }

  return (
    <Dialog size={capture ? "md" : "lg"} title={capture ? "로컬 NVMe 수집" : profile ? "SSD 프로파일 편집" : "SSD 프로파일 만들기"}
      description="프로파일에는 일련번호와 보안 데이터가 포함될 수 있습니다. Studio의 로컬 데이터 폴더에 저장됩니다."
      onClose={busy ? () => {} : onCancel}
      footer={<>
        <Button variant="ghost" disabled={busy} onClick={onCancel}>취소</Button>
        <Button variant="primary" disabled={!ready} busy={busy} onClick={() => void save()}>{capture ? "수집하고 저장" : "저장"}</Button>
      </>}>
      <Field label="프로파일 이름">
        <input className="ss-input" maxLength={64} disabled={busy} value={name} onChange={(e) => setName(e.target.value)} />
      </Field>
      {capture ? <>
        <p>Studio 서버 <strong>{host.hostname}</strong>에서 Identify Controller, SMART/Health 로그와 지원되는 경우 Firmware Slot 로그를 읽습니다. VM 실행 대상과 별개로 로컬 장치를 조회합니다.</p>
        <p className="ss-muted">각 로그는 비동기 알림을 유지하며 읽고, 같은 응답을 RAE=0과 RAE=1 규칙으로 각각 저장합니다.</p>
        {inventory.status === "loading" && <LoadingBlock>로컬 NVMe를 찾는 중…</LoadingBlock>}
        {inventory.error != null && <InlineError error={inventory.error} onRetry={refresh} />}
        {inventory.data && <>
          {inventory.data.message && <p role="status">{inventory.data.message}</p>}
          <Field label="로컬 NVMe 장치" action={<Button disabled={busy} onClick={refresh}>장치 새로고침</Button>}>
            <select className="ss-select" disabled={busy || !inventory.data.devices.length} value={deviceId}
              onChange={(e) => { setDeviceId(e.target.value); setConfirmed(false); setError(null); }}>
              <option value="">{inventory.data.devices.length ? "장치 선택" : "수집 가능한 장치 없음"}</option>
              {inventory.data.devices.map((d) => <option key={d.id} value={d.id}>{d.path} · {d.model} · S/N {d.serial}</option>)}
            </select>
          </Field>
          {selected && <p className="ss-vm-disk-summary">{selected.path} · {selected.model} · S/N {selected.serial}</p>}
          <label className="ss-vm-disk-confirm">
            <input type="checkbox" disabled={busy || !selected} checked={confirmed} onChange={(e) => setConfirmed(e.target.checked)} />
            선택한 장치에서 응답을 읽고 저장합니다
          </label>
        </>}
      </> : <>
        <div className="ss-vm-dock__row">
          <Button size="sm" disabled={busy} onClick={() => { setError(null); setTrace(""); }}>외부 명령 기록 추가</Button>
          {!rules.trim() && <Button size="sm" variant="ghost" disabled={busy}
            onClick={() => setRules(JSON.stringify([EXAMPLE], null, 2))}>SMART 예시 넣기</Button>}
          {added > 0 && <span role="status">규칙 {added}개를 추가했습니다. 검토 후 저장하세요.</span>}
        </div>
        <Field label="응답 규칙 (JSON 배열)" hint="1~128개 · 총 1 MiB 이내. 새 규칙과 수정한 규칙은 직접 정의로 저장됩니다.">
          <textarea className="ss-textarea ss-input--mono" spellCheck={false} rows={11} disabled={busy}
            placeholder="규칙을 입력하거나 위에서 예시 또는 외부 기록을 추가하세요."
            value={rules} onChange={(e) => { setRules(e.target.value); setAdded(0); }} />
        </Field>
        <details className="ss-ssd-help">
          <summary>NVMe 규칙 작성 방법</summary>
          <p>opcode는 Get Log Page(2), Identify(6), Security Send(129), Security Receive(130) 중 하나입니다. nsid와 cdw(CDW10~15의 정수 6개)는 부호 없는 32비트 정수입니다.</p>
          <p>offset과 length는 바이트 단위입니다. 로그는 NUMD 및 CDW12~13을 0으로 두고 위치와 길이를 4의 배수로 입력하세요. 나머지는 offset 0, Identify 길이 4096, 보안 명령 CDW11은 0입니다.</p>
          <p>status는 phase를 제외한 상태(0~32767)입니다. Send 입력은 payload, 성공한 읽기 응답은 data에 길이와 일치하는 16진수를 입력하고 나머지는 빈 문자열로 두세요. 실제 장치에 입력한 규칙을 전송하지 않습니다.</p>
        </details>
      </>}
      {error != null && <InlineError error={error} title={capture ? "수집하지 못했습니다" : "저장하지 못했습니다"} />}
    </Dialog>
  );
}

function ProfileDetail({ profile, onBack, onEdit }: { profile: SsdProfile; onBack: () => void; onEdit: () => void }) {
  const api = useApi();
  const [selected, setSelected] = useState(0);
  const rule = profile.rules[selected]!;
  const [command, setCommand] = useState(() => commandText(rule));
  const [result, setResult] = useState<SsdReplay | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);

  function changeCommand(text: string) {
    setResult(null);
    setError(null);
    setCommand(text);
  }

  async function replay() {
    setError(null);
    setResult(null);
    setBusy(true);
    try {
      const input: SsdCommand = parseJson(command);
      setResult(await api.replaySsdCommand(profile.id, input));
    } catch (caught) {
      setError(caught);
    } finally {
      setBusy(false);
    }
  }

  return (
    <Dialog title="SSD 응답 규칙" size="lg" onClose={onBack}
      footer={<>
        <Button variant="ghost" onClick={onBack}>목록으로</Button>
        <Button variant="primary" onClick={onEdit}>프로파일 편집</Button>
      </>}>
      <div className="ss-vm-dock__row">
        <strong>{profile.name}</strong><code className="ss-muted" title={profile.revision}>버전 {profile.revision.slice(0, 12)}</code>
      </div>
      <Field label="저장된 규칙">
        <select className="ss-select" disabled={busy} value={selected} onChange={(e) => {
          const index = Number(e.target.value);
          setSelected(index);
          changeCommand(commandText(profile.rules[index]!));
        }}>
          {profile.rules.map((item, i) => (
            <option key={i} value={i}>{i + 1}. {OPERATIONS[item.opcode]}
              {item.opcode === 2 && ` · LID ${item.cdw[0] & 255} · RAE=${(item.cdw[0] >> 15) & 1}`}
              {" · "}NSID {item.nsid} · {item.offset} B부터 {item.length} B · {SOURCES[item.source ?? "defined"]}</option>
          ))}
        </select>
      </Field>
      <div className="ss-vm-dock__row">
        <Badge tone={rule.source === "captured" ? "success" : "subtle"}>{SOURCES[rule.source ?? "defined"]}</Badge>
        <span>저장된 상태 {rule.status} · 응답 {rule.data.length / 2} B</span>
        <Button size="sm" variant="ghost" disabled={busy} onClick={() => changeCommand(commandText(rule))}>명령 복원</Button>
      </div>
      <Field label="검사할 명령 (JSON)" hint="프로파일의 최신 저장본으로 검사합니다. 입력한 명령은 저장하거나 장치에 전송하지 않습니다.">
        <textarea className="ss-textarea ss-input--mono" spellCheck={false} rows={3} disabled={busy}
          value={command} onChange={(e) => changeCommand(e.target.value)} />
      </Field>
      <div className="ss-vm-dock__row">
        <Button busy={busy} disabled={!command.trim()} onClick={() => void replay()}>재생 검사</Button>
        {result && <span role="status">{ACTIONS[result.action]}{result.status !== null && ` · 상태 ${result.status}`}
          {result.source && ` · ${SOURCES[result.source]}`}</span>}
      </div>
      {error != null && <InlineError error={error} title="재생 검사 실패" />}
      {(result ? result.data : rule.data) && <Field label={result ? "검사 결과 (hex)" : "저장된 응답 (hex)"}>
        <textarea className="ss-textarea ss-input--mono" readOnly rows={4} value={result ? result.data : rule.data} />
      </Field>}
    </Dialog>
  );
}
