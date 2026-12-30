import { useCallback, useMemo, useState } from "react";
import { ApiError } from "../../api";
import type { SsdCollection, SsdCommand, SsdProfile, SsdProfileSummary, SsdReplay, SsdRule } from "../../api";
import { useBootstrap, useEnvironments } from "../../state/catalog";
import { useApi } from "../../state/StudioContext";
import { useResource } from "../../state/useResource";
import { Button } from "../ui/Button";
import { ConfirmDialog, Dialog } from "../ui/Dialog";
import { Badge, InlineError } from "../ui/Feedback";
import { Field } from "../ui/Field";
import { LoadingBlock } from "../ui/Spinner";

import { Observations, SsdCollector } from "./SsdCollector";
import { SsdPager } from "./SsdPager";
import { originalSerial, parseJson, ruleDraft, ruleText } from "./ssdProfileJson";
import { SsdTraceDialog, type TraceImport } from "./SsdTraceDialog";
import { SsdVendorEditor } from "./SsdVendorEditor";

const RULE_PAGE = 32;
const HEX_PAGE_BYTES = 4096;

const EXAMPLE: SsdRule = {
  opcode: 2, nsid: 4294967295, cdw: [2, 0, 0, 0, 0, 0], offset: 0, length: 4,
  payload: "", status: 0, data: "002c0100",
};

const OPERATIONS: Record<number, string> = {
  2: "Get Log Page", 6: "Identify", 129: "Security Send", 130: "Security Receive",
};

const SOURCES = { captured: "장치 수집", defined: "직접 정의" };
const ACTIONS = { respond: "규칙 응답", emulate: "QEMU 기본 처리", abort: "명령 중단 (Abort)" };

type View =
  | { page: "list" | "capture" | "remote" }
  | { page: "open"; id: string }
  | { page: "delete"; profile: SsdProfileSummary }
  | { page: "edit"; profile?: SsdProfile }
  | { page: "detail"; profile: SsdProfile };

function commandText({ opcode, nsid, cdw, offset, length, payload }: SsdRule, state = 0) {
  const input = payload.length > 2 * HEX_PAGE_BYTES ? undefined : payload;
  return JSON.stringify({ opcode, nsid, cdw, offset, length, payload: input, ...(opcode >= 192 ? { state } : {}) });
}

export function SsdProfilesDialog({ onClose }: { onClose: () => void }) {
  const api = useApi();
  const [view, setView] = useState<View>({ page: "list" });
  const [attempt, setAttempt] = useState(0);
  const opening = view.page === "open" ? view.id : null;
  const list = useResource(view.page === "list" ? "profiles" : null, (signal) => api.listSsdProfiles(signal));
  const detail = useResource(opening ? opening + "/" + attempt : null, (signal) => api.getSsdProfile(opening!, signal));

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
  if (view.page === "remote") return <RemoteCapture onCancel={back} onSaved={inspect} />;
  if (view.page === "capture") return <ProfileEditor capture onCancel={back} onSaved={inspect} />;
  if (view.page === "edit") {
    const { profile } = view;
    return <ProfileEditor profile={profile} onCancel={() => profile ? inspect(profile) : back()} onSaved={inspect} />;
  }
  const profile = view.page === "detail" ? view.profile : detail.data;
  if (profile) {
    return <ProfileDetail key={profile.revision} profile={profile} onBack={back}
      onEdit={() => setView({ page: "edit", profile })}
      onReload={() => {
        setAttempt((n) => n + 1);
        setView({ page: "open", id: profile.id });
      }} />;
  }
  if (opening) {
    return <Dialog key={opening} title="SSD 프로파일 조회" onClose={back}>
      {detail.error != null ? <InlineError error={detail.error} onRetry={detail.reload} />
        : <LoadingBlock>응답 규칙을 읽는 중…</LoadingBlock>}
    </Dialog>;
  }
  return (
    <Dialog title="SSD 프로파일 관리" size="lg" onClose={onClose}
      description="수정과 삭제는 실행 중인 VM에 영향을 주지 않습니다.">
      <div className="ss-vm-dock__row">
        <Button variant="primary" onClick={() => setView({ page: "capture" })}>로컬 NVMe 수집</Button>
        <Button onClick={() => setView({ page: "remote" })}>SSH Linux 수집</Button>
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
  remote?: { id: string; version: string; label: string };
  profile?: SsdProfile;
  onCancel: () => void;
  onSaved: (profile: SsdProfile) => void;
}

function RemoteCapture({ onCancel, onSaved, collector }: EditorProps & {
  collector?: { base: SsdRule[]; onImported: (result: SsdCollection) => void };
}) {
  const api = useApi();
  const environments = useEnvironments();
  const hosts = useResource("ssh", (signal) => api.listSshHosts(signal));
  const [choice, setChoice] = useState("");
  const options = (environments.data ?? []).filter((env) =>
    env.kind === "ssh" && env.available && env.connection_version &&
    hosts.data?.some((host) => env.id === `ssh:${host.id}` && host.remote_shell === "posix"));
  const key = (env: typeof options[number]) => `${env.id}/${env.connection_version}`;
  const selected = options.find((env) => key(env) === choice);
  if (selected && collector) return <SsdCollector key={choice} base={collector.base}
    onImported={collector.onImported} onCancel={() => setChoice("")}
    remote={{ id: selected.id, version: selected.connection_version!, label: selected.label }} />;
  if (selected) return <ProfileEditor capture key={choice}
    remote={{ id: selected.id, version: selected.connection_version!, label: selected.label }}
    onSaved={onSaved} onCancel={() => setChoice("")} />;
  return <Dialog title="SSH Linux 수집" onClose={onCancel}
    description="Python 3와 NVMe 읽기 권한이 있는 Linux 호스트를 선택하세요. 공유 로그인이 필요하면 먼저 SSH 터미널을 여세요.">
    {hosts.error != null && <InlineError error={hosts.error} onRetry={hosts.reload} />}
    {environments.error != null && <InlineError error={environments.error} onRetry={environments.reload} />}
    {hosts.status === "loading" || environments.status === "loading" ?
      <LoadingBlock>SSH 호스트를 찾는 중…</LoadingBlock> :
      <Field label="수집 호스트">
        <select className="ss-select" value="" onChange={(event) => setChoice(event.target.value)}>
          <option value="">{options.length ? "호스트 선택" : "사용 가능한 POSIX SSH 호스트 없음"}</option>
          {options.map((env) => <option key={key(env)} value={key(env)}>{env.label} · {env.detail}</option>)}
        </select>
      </Field>}
  </Dialog>;
}

function ProfileEditor({ capture, remote, profile, onCancel, onSaved }: EditorProps) {
  const api = useApi();
  const { host } = useBootstrap();
  const [attempt, setAttempt] = useState(0);
  const target = remote ? { environment_id: remote.id, connection_version: remote.version } : undefined;
  const location = remote ? "SSH" : "로컬";
  const inventory = useResource(capture ? String(attempt) : null, (signal) => api.listSsdDevices(signal, target));
  const [deviceId, setDeviceId] = useState("");
  const [confirmed, setConfirmed] = useState(false);
  const [name, setName] = useState(profile?.name ?? "");
  const [serial, setSerial] = useState(profile?.serial ?? "");
  const serialError = serial && (!/^[ -~]{1,20}$/.test(serial) || !serial.trim())
    ? "일련번호는 공백만으로 구성할 수 없습니다. 출력 가능한 ASCII 문자 1~20자를 입력하세요." : null;
  const [rules, setRules] = useState<SsdRule[] | string>(() => profile?.rules ?? "");
  const [importing, setImporting] = useState<"ssh" | "trace" | null>(null);
  const [summary, setSummary] = useState({
    added: 0, preserved: 0, observations: [] as SsdCollection["observations"], counts: "",
  });
  const { added, preserved, observations, counts } = summary;
  const [showLarge, setShowLarge] = useState(false);
  const { draft, hasRules, placeholder, hasVendor } = useMemo(() => ruleDraft(rules), [rules]);
  const editorText = useMemo(() => ruleText(rules, showLarge), [rules, showLarge]);
  const updateVendor = useCallback((updated: SsdRule[]) => {
    setRules(updated);
    setShowLarge(false);
    setSummary((previous) => ({ ...previous, added: 0 }));
  }, []);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const selected = inventory.data?.devices.find((d) => d.id === deviceId);
  const ready = name.trim() && (capture ? selected && confirmed : hasRules && !serialError);

  function refresh() {
    setAttempt((n) => n + 1);
    setDeviceId("");
    setConfirmed(false);
    setError(null);
  }

  async function save() {
    if (!ready || busy) return;
    setBusy(true);
    setError(null);
    try {
      if (capture) {
        onSaved(await api.captureSsdProfile(deviceId, name.trim(), target));
      } else {
        if (!draft) throw new Error("규칙의 JSON 형식과 배열을 확인하세요.");
        const input = { name: name.trim(), rules: draft, serial: serial || undefined };
        onSaved(profile ? await api.updateSsdProfile(profile.id, { ...input, revision: profile.revision })
          : await api.createSsdProfile(input));
      }
    } catch (caught) {
      setConfirmed(false);
      setError(caught);
      setBusy(false);
    }
  }

  function imported({ rules, preserved, counts, observations }: TraceImport) {
    if (rules) {
      if (rules.length) setRules(rules);
      setShowLarge(false);
    }
    setSummary((previous) => ({
      added: rules?.length ?? previous.added,
      preserved: rules ? preserved ?? 0 : previous.preserved,
      observations, counts,
    }));
    setImporting(null);
  }

  if (importing === "ssh" && draft) {
    return <RemoteCapture onCancel={() => setImporting(null)} onSaved={onSaved}
      collector={{ base: draft, onImported: (result) => imported({
        ...result,
        counts: `읽기 ${result.reads}회 · 쓰기 ${result.writes}회 · 기타 I/O ${result.other_io}회 · 응답 수집 ${result.captured}건 · 제외 ${result.skipped}건`,
      }) }} />;
  }
  if (importing === "trace") {
    return <SsdTraceDialog draft={draft} onCancel={() => setImporting(null)} onImported={imported} />;
  }

  return (
    <Dialog size={capture ? "md" : "lg"} title={capture ? `${location} NVMe 수집` : profile ? "SSD 프로파일 편집" : "SSD 프로파일 만들기"}
      description="프로파일에는 일련번호와 보안 데이터가 포함될 수 있습니다. Studio의 로컬 데이터 폴더에 저장됩니다."
      onClose={onCancel}
      closeDisabled={busy}
      footer={<>
        <Button variant="ghost" disabled={busy} onClick={onCancel}>취소</Button>
        <Button variant="primary" disabled={!ready} busy={busy} onClick={() => void save()}>{capture ? "수집하고 저장" : "저장"}</Button>
      </>}>
      <Field label="프로파일 이름">
        <input className="ss-input" maxLength={64} disabled={busy} value={name} onChange={(e) => setName(e.target.value)} />
      </Field>
      {capture ? <>
        <p>{remote ? "SSH 호스트" : "Studio 서버"} <strong>{remote?.label ?? host.hostname}</strong>에서 Identify Controller, SMART/Health 로그와 지원되는 경우 Firmware Slot 로그를 읽습니다.</p>
        <p className="ss-muted">각 로그는 비동기 알림을 유지하며 읽고, 같은 응답을 RAE=0과 RAE=1 규칙으로 각각 저장합니다.</p>
        {inventory.status === "loading" && <LoadingBlock>{location} NVMe를 찾는 중…</LoadingBlock>}
        {inventory.error != null && <InlineError error={inventory.error} onRetry={refresh} />}
        {inventory.data && <>
          {inventory.data.message && <p role="status">{inventory.data.message}</p>}
          <Field label={`${location} NVMe 장치`} action={<Button disabled={busy} onClick={refresh}>장치 새로고침</Button>}>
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
        <Field label="일련번호 (Serial Number)" error={serialError}
          hint="Identify Controller 응답에 사용할 ASCII 문자 1~20자입니다. 비워 두면 원래 값을 사용합니다. 수집 원본은 유지되며 실행 중인 VM에는 적용되지 않습니다.">
          <input className="ss-input ss-input--mono" disabled={busy} value={serial} spellCheck={false}
            placeholder={placeholder} onChange={(e) => setSerial(e.target.value)} />
        </Field>
        <div className="ss-vm-dock__row">
          <Button size="sm" disabled={busy || !draft} onClick={() => { setError(null); setImporting("ssh"); }}>SSH 수집 기록 가져오기</Button>
          <Button size="sm" disabled={busy} onClick={() => { setError(null); setImporting("trace"); }}>외부 명령 기록 추가</Button>
          {!hasRules && <Button size="sm" variant="ghost" disabled={busy}
            onClick={() => setRules(JSON.stringify([EXAMPLE], null, 2))}>SMART 예시 넣기</Button>}
          {added > 0 && <span role="status">병합 후 규칙 {added}개입니다. 한 번에 저장할 수 있습니다.</span>}
        </div>
        {preserved > 0 && <p role="status">직접 지정한 상태 동작이 있는 명령 {preserved}종은 기존 응답을 유지했습니다.</p>}
        {hasVendor &&
          <p>Vendor Send는 입력 데이터까지 일치할 때만 재생합니다. 상태 변화는 저장 후에도 프로파일 편집에서 지정할 수 있습니다.</p>}
        {counts && <p role="status">{counts}</p>}
        <Observations items={observations} />
        {!busy && draft && <SsdVendorEditor rules={draft} onChange={updateVendor} />}
        {editorText === null ?
          <Button size="sm" disabled={busy} onClick={() => setShowLarge(true)}>전체 JSON 편집 · {draft?.length}개 규칙</Button> :
        <Field label="응답 규칙 (JSON 배열)" hint="1~16,384개 · 명령당 1 MiB, 총 64 MiB 이내. 새 규칙과 수정한 규칙은 직접 정의로 저장됩니다.">
          <textarea className="ss-textarea ss-input--mono" spellCheck={false} rows={11} disabled={busy}
            placeholder="규칙을 입력하거나 위에서 예시 또는 외부 기록을 추가하세요."
            value={editorText} onChange={(e) => { setRules(e.target.value); setSummary({ ...summary, added: 0, preserved: 0 }); setShowLarge(true); }} />
        </Field>}
        <details className="ss-ssd-help">
          <summary>NVMe 규칙 작성 방법</summary>
          <p>opcode는 Get Log Page(2), Identify(6), Security Send(129), Security Receive(130), 단방향 또는 무전송 Vendor(192~255)를 지원합니다. Vendor 읽기 실패 기록에는 요청 길이(length)가 필요합니다. nsid와 cdw(CDW10~15의 정수 6개)는 부호 없는 32비트 정수입니다.</p>
          <p>offset과 length는 바이트 단위입니다. 로그는 NUMD 및 CDW12~13을 0으로 두고 위치와 길이를 4의 배수로 입력하세요. 나머지는 offset 0, Identify 길이 4096, 보안 명령 CDW11은 0입니다.</p>
          <p>result는 CQE DW0(기본 0)입니다. status는 phase를 제외한 상태(0~32767)입니다. Send 입력은 payload, 성공한 읽기 응답은 data에 길이와 일치하는 16진수를 입력하고 나머지는 빈 문자열로 두세요. 실제 장치에 입력한 규칙을 전송하지 않습니다.</p>
        </details>
      </>}
      {error != null && <InlineError error={error} title={capture ? "수집하지 못했습니다" : "저장하지 못했습니다"} />}
    </Dialog>
  );
}

function HexPreview({ data, label }: { data: string; label: string }) {
  const [start, setStart] = useState(0);
  return <>
    <SsdPager label={label + " 바이트"} count={data.length / 2} start={start} size={HEX_PAGE_BYTES} onChange={setStart} />
    <Field label={label}>
      <textarea className="ss-textarea ss-input--mono" readOnly rows={4}
        value={data.slice(2 * start, 2 * (start + HEX_PAGE_BYTES))} />
    </Field>
  </>;
}

function ProfileDetail({ profile, onBack, onEdit, onReload }: {
  profile: SsdProfile; onBack: () => void; onEdit: () => void; onReload: () => void;
}) {
  const api = useApi();
  const [selected, setSelected] = useState(0);
  const [vendorState, setVendorState] = useState(0);
  const [stale, setStale] = useState(false);
  const rule = profile.rules[selected]!;
  const start = Math.floor(selected / RULE_PAGE) * RULE_PAGE;
  const externalPayload = rule.payload.length > 2 * HEX_PAGE_BYTES;
  const [command, setCommand] = useState(() => commandText(rule));
  const [result, setResult] = useState<SsdReplay | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);
  const serial = useMemo(() => profile.serial ?? originalSerial(profile.rules), [profile]);
  const response = result ? result.data : rule.data;

  function selectRule(index: number) {
    setSelected(index);
    changeCommand(commandText(profile.rules[index]!, vendorState));
  }

  function changeCommand(text: string) {
    setResult(null);
    setError(null);
    setCommand(text);
  }

  async function replay() {
    if (busy || stale) return;
    setError(null);
    setResult(null);
    setBusy(true);
    try {
      const input: SsdCommand = parseJson(command);
      const request = externalPayload && input.payload === undefined ? { ...input, payload: rule.payload } : input;
      const reply = await api.replaySsdCommand(profile.id, request, profile.revision);
      setResult(reply);
      if (input.opcode >= 192) {
        const next = reply.next_state ?? 0;
        setVendorState(next);
        setCommand(JSON.stringify({ ...input, state: next }));
      }
    } catch (caught) {
      if (caught instanceof ApiError && caught.status === 409) {
        setStale(true);
        setVendorState(0);
        setCommand(commandText(rule));
      } else {
        setError(caught);
      }
    } finally {
      setBusy(false);
    }
  }

  return (
    <Dialog title="SSD 응답 규칙" size="lg" onClose={onBack}
      footer={<>
        <Button variant="ghost" onClick={onBack}>목록으로</Button>
        <Button variant="primary" disabled={busy || stale} onClick={onEdit}>프로파일 편집</Button>
      </>}>
      <div className="ss-vm-dock__row">
        <strong>{profile.name}</strong><code className="ss-muted" title={profile.revision}>버전 {profile.revision.slice(0, 12)}</code>
        <span>Identify S/N <code>{serial}</code></span>
      </div>
      <SsdPager label="규칙" count={profile.rules.length} start={start} size={RULE_PAGE} disabled={busy} onChange={selectRule} />
      <Field label="저장된 규칙">
        <select className="ss-select" disabled={busy} value={selected} onChange={(e) => selectRule(Number(e.target.value))}>
          {profile.rules.slice(start, start + RULE_PAGE).map((item, offset) => {
            const i = start + offset;
            return (
            <option key={i} value={i}>{i + 1}. {OPERATIONS[item.opcode] ?? `Vendor 0x${item.opcode.toString(16)}`}
              {item.opcode === 2 && ` · LID ${item.cdw[0] & 255} · RAE=${(item.cdw[0] >> 15) & 1}`}
              {" · "}NSID {item.nsid} · {item.offset} B부터 {item.length} B · {SOURCES[item.source ?? "defined"]}</option>
            );
          })}
        </select>
      </Field>
      <div className="ss-vm-dock__row">
        <Badge tone={rule.source === "captured" ? "success" : "subtle"}>{SOURCES[rule.source ?? "defined"]}</Badge>
        <span>저장된 상태 {rule.status} · DW0 {rule.result ?? 0} · 응답 {rule.data.length / 2} B</span>
        <Button size="sm" variant="ghost" disabled={busy} onClick={() => changeCommand(commandText(rule, vendorState))}>명령 복원</Button>
      </div>
      {rule.opcode >= 192 && <p>검사 상태 {vendorState} · 규칙 조건 {rule.state ?? "무관"} · 성공 후 {rule.next_state ?? "유지"}
        <Button size="sm" disabled={busy} onClick={() => { setVendorState(0); changeCommand(commandText(rule)); }}>상태 초기화</Button>
      </p>}
      {externalPayload && <>
        <p>payload를 생략하면 선택한 규칙의 입력 {rule.length}바이트 전체를 사용합니다.</p>
        <HexPreview key={selected} data={rule.payload} label="저장된 입력 (hex)" />
      </>}
      <Field label="검사할 명령 (JSON)" hint="화면에 표시된 프로파일 버전으로 검사합니다. 입력한 명령은 저장하거나 장치에 전송하지 않습니다.">
        <textarea className="ss-textarea ss-input--mono" spellCheck={false} rows={3} disabled={busy}
          value={command} onChange={(e) => changeCommand(e.target.value)} />
      </Field>
      <div className="ss-vm-dock__row">
        <Button busy={busy} disabled={stale || !command.trim()} onClick={() => void replay()}>재생 검사</Button>
        {result && <span role="status">{ACTIONS[result.action]}{result.status !== null && ` · 상태 ${result.status}`}
          {result.result ? ` · DW0 ${result.result}` : ""}{result.source && ` · ${SOURCES[result.source]}`}</span>}
      </div>
      {stale && <div role="alert">저장된 프로파일이 변경되어 검사 상태를 초기화했습니다.
        <Button size="sm" onClick={onReload}>프로파일 다시 조회</Button>
      </div>}
      {error != null && <InlineError error={error} title="재생 검사 실패" />}
      {response && <HexPreview key={selected + (result ? "-replay" : "-saved")} data={response}
        label={result ? "검사 결과 (hex)" : "저장된 응답 (hex)"} />}
    </Dialog>
  );
}
