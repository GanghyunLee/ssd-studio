import { Activity, Circle, FileInput, Play, RefreshCw, Save } from "lucide-react";
import { useCallback, useMemo, useState } from "react";
import { ApiError } from "../../api";
import type { SsdCollection, SsdCommand, SsdProfile, SsdProfileSummary, SsdReplay, SsdRule } from "../../api";
import { useBootstrap, useEnvironments, usePosixSshHosts } from "../../state/catalog";
import { useApi } from "../../state/StudioContext";
import { useResource } from "../../state/useResource";
import { Button, IconButton } from "../ui/Button";
import { ConfirmDialog, Dialog } from "../ui/Dialog";
import { InlineError } from "../ui/Feedback";
import { Field } from "../ui/Field";
import { LoadingBlock, Spinner } from "../ui/Spinner";

import { Observations, SsdCollector } from "./SsdCollector";
import { SsdCaptureControls, type CaptureSource } from "./SsdCaptureControls";
import { SsdPager } from "./SsdPager";
import { SsdProfileFileDialog } from "./SsdProfileFileDialog";
import { SsdRuleList } from "./SsdRuleList";
import { originalSerial, parseJson, ruleDraft, ruleText } from "./ssdProfileJson";
import { SsdTraceDialog, type TraceImport } from "./SsdTraceDialog";
import { SsdVendorEditor } from "./SsdVendorEditor";

const HEX_PAGE_BYTES = 4096;

const EXAMPLE: SsdRule = {
  opcode: 2, nsid: 4294967295, cdw: [2, 0, 0, 0, 0, 0], offset: 0, length: 4,
  payload: "", status: 0, data: "002c0100",
};

const SOURCES = { captured: "장치 수집", defined: "직접 정의" };
const ACTIONS = { respond: "규칙 응답", emulate: "QEMU 기본 처리", abort: "명령 중단 (Abort)" };

export type SsdProfileAction =
  | { page: CaptureSource; profile?: SsdProfile }
  | { page: "open"; id: string; intent?: "append" | "export" }
  | { page: "import" }
  | { page: "delete"; profile: SsdProfileSummary }
  | { page: "edit" };

type View =
  | Exclude<SsdProfileAction, { page: "edit" }>
  | { page: "export"; profile: SsdProfile }
  | { page: "edit"; profile?: SsdProfile }
  | { page: "detail"; profile: SsdProfile; captured?: boolean };

function commandText({ opcode, nsid, cdw, offset, length, payload }: SsdRule, state = 0) {
  const input = payload.length > 2 * HEX_PAGE_BYTES ? undefined : payload;
  return JSON.stringify({ opcode, nsid, cdw, offset, length, payload: input, ...(opcode >= 192 ? { state } : {}) });
}

export function SsdProfilesDialog({ action, onClose }: { action: SsdProfileAction; onClose: () => void }) {
  const api = useApi();
  const [view, setView] = useState<View>(action);
  const [attempt, setAttempt] = useState(0);
  const opening = view.page === "open" ? view.id : null;
  const detail = useResource(opening ? opening + "/" + attempt : null, (signal) => api.getSsdProfile(opening!, signal));

  function inspect(profile: SsdProfile) {
    setView({ page: "detail", profile });
  }

  if (view.page === "import") return <SsdProfileFileDialog onClose={onClose} onImported={inspect} />;
  if (view.page === "export") return <SsdProfileFileDialog profile={view.profile} onClose={() => inspect(view.profile)} />;

  if (view.page === "delete") {
    const { id, name, revision } = view.profile;
    return <ConfirmDialog title="SSD 프로파일 삭제" tone="danger" confirmLabel="프로파일 삭제" onClose={onClose}
      message={<p><strong>{name}</strong> ({id.slice(0, 8)})의 모든 응답 규칙을 삭제합니다. 실행 중인 VM에는 변경이 적용되지 않습니다.</p>}
      onConfirm={() => api.deleteSsdProfile(id, revision)} />;
  }
  function captured(profile: SsdProfile) {
    setView({ page: "detail", profile, captured: true });
  }
  if (view.page === "remote" || view.page === "capture") {
    const { profile } = view;
    const props = {
      profile, onCancel: onClose, onSaved: captured,
      reloadProfile: profile ? () => setView({ page: "open", id: profile.id, intent: "append" }) : undefined,
    };
    return view.page === "remote" ? <RemoteCapture {...props} /> : <ProfileEditor capture {...props} />;
  }
  if (view.page === "collector" || view.page === "trace") {
    const { profile } = view;
    return <ProfileEditor profile={profile} initialImport={view.page} onCancel={onClose} onSaved={inspect}
      reloadProfile={profile ? () => setView({ page: "open", id: profile.id, intent: "append" }) : undefined} />;
  }
  if (view.page === "edit") {
    const { profile } = view;
    return <ProfileEditor profile={profile} onCancel={() => profile ? inspect(profile) : onClose()} onSaved={inspect}
      reloadProfile={profile ? () => setView({ page: "open", id: profile.id }) : undefined} />;
  }
  const profile = view.page === "detail" ? view.profile : detail.data;
  if (profile && view.page === "open" && view.intent === "export") {
    return <SsdProfileFileDialog profile={profile} onClose={onClose} />;
  }
  if (profile && view.page === "open" && view.intent === "append") {
    return <Dialog title="녹화 추가" onClose={onClose}>
      <p><strong>{profile.name}</strong> · {profile.rules.length}개 규칙</p>
      <p>새 명령은 추가하고 같은 명령의 응답은 최신 기록으로 교체합니다.</p>
      <div className="ss-ssd-profile-panel__row">
        <SsdCaptureControls onSelect={page => setView({ page, profile })} />
      </div>
      <p className="ss-muted">응답 캡처는 장치를 확인한 뒤 한 번 읽고 바로 저장합니다.
        Linux 녹화 세션과 외부 기록은 병합 결과를 검토한 뒤 저장합니다.</p>
    </Dialog>;
  }
  if (profile) {
    return <ProfileDetail key={profile.revision} profile={profile} onBack={onClose} captured={view.page === "detail" && view.captured}
      onEdit={() => setView({ page: "edit", profile })}
      onExport={() => setView({ page: "export", profile })}
      onReload={() => {
        setAttempt((n) => n + 1);
        setView({ page: "open", id: profile.id });
      }} />;
  }
  if (opening) {
    return <Dialog key={opening} title="SSD 프로파일 조회" onClose={onClose}>
      {detail.error != null ? <InlineError error={detail.error} onRetry={detail.reload} />
        : <LoadingBlock>응답 규칙을 읽는 중…</LoadingBlock>}
    </Dialog>;
  }
  return null;
}

interface EditorProps {
  capture?: boolean;
  reloadProfile?: () => void;
  initialImport?: "collector" | "trace";
  remote?: { id: string; version: string; label: string };
  profile?: SsdProfile;
  onCancel: () => void;
  onSaved: (profile: SsdProfile) => void;
}

function RemoteCapture({ onCancel, onSaved, profile, reloadProfile, collector }: EditorProps & {
  collector?: { base: SsdRule[]; onImported: (result: SsdCollection) => void };
}) {
  const environments = useEnvironments();
  const hosts = usePosixSshHosts();
  const [choice, setChoice] = useState("");
  const options = (environments.data ?? []).filter((env) =>
    env.kind === "ssh" && env.available && env.connection_version && hosts.data?.has(env.id));
  const key = (env: typeof options[number]) => `${env.id}/${env.connection_version}`;
  const selected = options.find((env) => key(env) === choice);
  if (selected && collector) return <SsdCollector key={choice} base={collector.base}
    onImported={collector.onImported} onCancel={() => setChoice("")}
    remote={{ id: selected.id, version: selected.connection_version!, label: selected.label }} />;
  if (selected) return <ProfileEditor capture key={choice} profile={profile} reloadProfile={reloadProfile}
    remote={{ id: selected.id, version: selected.connection_version!, label: selected.label }}
    onSaved={onSaved} onCancel={profile ? onCancel : () => setChoice("")} />;
  return <Dialog title={collector ? "명령 녹화 세션" : "SSH 응답 캡처"} onClose={onCancel}
    description={collector
      ? "관리자가 Linux 6.12에서 ssd_capture를 실행하면 녹화가 시작됩니다. 녹화 상태를 확인할 SSH 호스트를 선택하세요."
      : "Python 3와 NVMe 읽기 권한이 있는 Linux 호스트를 선택하세요. 공유 로그인이 필요하면 먼저 SSH 터미널을 여세요."}>
    {collector && <p>Linux 드라이버에서 NVMe 관리 명령과 응답을 기록합니다. PCIe 원본 패킷은 수집하지 않습니다.</p>}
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

function ProfileEditor({ capture, initialImport, remote, profile, reloadProfile, onCancel, onSaved }: EditorProps) {
  const api = useApi();
  const { host } = useBootstrap();
  const target = remote ? { environment_id: remote.id, connection_version: remote.version } : undefined;
  const location = remote ? "SSH" : "로컬";
  const inventory = useResource(capture ? "devices" : null, signal => api.listSsdDevices(signal, target), { reloadMode: "clear" });
  const [deviceId, setDeviceId] = useState("");
  const [confirmed, setConfirmed] = useState(false);
  const [name, setName] = useState(profile?.name ?? "");
  const [serial, setSerial] = useState(profile?.serial ?? "");
  const serialError = serial && (!/^[ -~]{1,20}$/.test(serial) || !serial.trim())
    ? "일련번호는 공백만으로 구성할 수 없습니다. 출력 가능한 ASCII 문자 1~20자를 입력하세요." : null;
  const [rules, setRules] = useState<SsdRule[] | string>(() => capture ? "" : profile?.rules ?? "");
  const [importing, setImporting] = useState<"initial" | "collector" | "trace" | null>(initialImport ? "initial" : null);
  const source = importing === "initial" ? initialImport : importing;
  const cancelImport = importing === "initial" ? onCancel : () => setImporting(null);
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
  const [conflict, setConflict] = useState<"changed" | "deleted" | null>(null);
  const selected = inventory.data?.devices.find((d) => d.id === deviceId);
  const ready = name.trim() && (capture ? selected && confirmed : hasRules && !serialError);

  function refresh() {
    inventory.reload();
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
        onSaved(profile ? await api.appendSsdCapture(profile.id, profile.revision, deviceId, target)
          : await api.captureSsdProfile(deviceId, name.trim(), target));
      } else {
        if (!draft) throw new Error("규칙의 JSON 형식과 배열을 확인하세요.");
        const input = { name: name.trim(), rules: draft, serial: serial || undefined };
        onSaved(profile && !conflict ? await api.updateSsdProfile(profile.id, { ...input, revision: profile.revision })
          : await api.createSsdProfile(input));
      }
    } catch (caught) {
      if (profile && !capture && !conflict && caught instanceof ApiError) {
        if (caught.status === 409) setConflict("changed");
        if (caught.status === 404) setConflict("deleted");
      }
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

  if (capture && profile && error instanceof ApiError && error.status === 404) {
    return <Dialog title="녹화 추가" onClose={onCancel} footer={<Button onClick={onCancel}>목록으로</Button>}>
      <InlineError error={error} />
      <p>녹화를 추가할 대상을 찾을 수 없습니다. 목록에서 다시 선택하세요.</p>
    </Dialog>;
  }
  if (capture && reloadProfile && error instanceof ApiError && error.code === "profile_revision_conflict") {
    return <Dialog title="녹화 추가" onClose={onCancel} footer={<>
      <Button variant="ghost" onClick={onCancel}>취소</Button>
      <Button icon={<RefreshCw size={15} />} onClick={reloadProfile}>프로파일 다시 조회</Button>
    </>}>
      <InlineError error={error} />
      <p>프로파일을 다시 불러온 뒤 캡처할 장치를 확인하세요.</p>
    </Dialog>;
  }
  if (source === "collector" && draft) {
    return <RemoteCapture onCancel={cancelImport} onSaved={onSaved}
      collector={{ base: draft, onImported: (result) => imported({
        ...result,
        counts: `읽기 ${result.reads}회 · 쓰기 ${result.writes}회 · 기타 I/O ${result.other_io}회 · 응답 수집 ${result.captured}건 · 제외 ${result.skipped}건`,
      }) }} />;
  }
  if (source === "trace") {
    return <SsdTraceDialog draft={draft} onCancel={cancelImport} onImported={imported} />;
  }

  return (
    <Dialog size={capture ? "md" : "lg"} title={capture ? `${location} 응답 캡처` : profile ? "SSD 프로파일 편집" : "SSD 프로파일 만들기"}
      description="프로파일에는 일련번호와 보안 데이터가 포함될 수 있습니다. Studio의 로컬 데이터 폴더에 저장됩니다."
      onClose={onCancel}
      closeDisabled={busy}
      footer={<>
        {conflict === "changed" && <Button disabled={busy} onClick={reloadProfile}>초안 버리고 다시 조회</Button>}
        <Button variant="ghost" disabled={busy} onClick={onCancel}>취소</Button>
        {capture ? <IconButton label={busy ? "캡처 중…" : "캡처 시작"} className="ss-ssd-transport"
          disabled={!ready || busy} aria-busy={busy} onClick={() => void save()}
          icon={busy ? <Spinner size={16} /> : <Circle className="ss-ssd-record" size={16} fill="currentColor" />} />
          : <Button variant="primary" disabled={!ready} busy={busy} onClick={() => void save()}>
            {conflict ? "새 프로파일로 저장" : "저장"}</Button>}
      </>}>
      {conflict && <p role="status">{conflict === "deleted" ? "원본이 삭제되었습니다." : "원본이 변경되었습니다."}
        {" "}현재 초안을 별도 프로파일로 저장하면 규칙은 직접 정의로 표시됩니다.
        {conflict === "changed" && " 최신 원본에 추가하려면 다시 조회한 뒤 기록을 가져오세요."}</p>}
      {capture && profile ? <p>녹화 추가 · <strong>{profile.name}</strong> ({profile.id.slice(0, 8)})</p> : <Field label="프로파일 이름">
        <input className="ss-input" maxLength={64} disabled={busy} value={name} onChange={(e) => setName(e.target.value)} />
      </Field>}
      {capture ? <>
        <p>{remote ? "SSH 호스트" : "Studio 서버"} <strong>{remote?.label ?? host.hostname}</strong>의 SSD에서
          장치 정보(Identify Controller), 상태(SMART/Health), 펌웨어 슬롯(지원 시)을 한 번 읽고 프로파일로 자동 저장합니다.</p>
        <p className="ss-muted">로그는 비동기 알림을 유지하며 읽고, 같은 응답을 RAE=0과 RAE=1 규칙으로 각각 저장합니다.</p>
        {inventory.status === "loading" && <LoadingBlock>{location} NVMe를 찾는 중…</LoadingBlock>}
        {inventory.error != null && <InlineError error={inventory.error} onRetry={refresh} />}
        {inventory.data && <>
          {inventory.data.message && <p role="status">{inventory.data.message}</p>}
          <Field label={`${location} NVMe 장치`} action={<IconButton label="장치 새로고침" icon={<RefreshCw size={15} />} disabled={busy} onClick={refresh} />}>
            <select className="ss-select" disabled={busy || !inventory.data.devices.length} value={deviceId}
              onChange={(e) => { setDeviceId(e.target.value); setConfirmed(false); setError(null); }}>
              <option value="">{inventory.data.devices.length ? "장치 선택" : "수집 가능한 장치 없음"}</option>
              {inventory.data.devices.map((d) => <option key={d.id} value={d.id}>{d.path} · {d.model} · S/N {d.serial}</option>)}
            </select>
          </Field>
          {selected && <p className="ss-vm-disk-summary">{selected.path} · {selected.model} · S/N {selected.serial}</p>}
          <label className="ss-vm-disk-confirm">
            <input type="checkbox" disabled={busy || !selected} checked={confirmed} onChange={(e) => setConfirmed(e.target.checked)} />
            {profile ? "기존 프로파일에 추가하고 같은 명령의 응답을 교체합니다" : "선택한 장치에서 응답을 읽고 저장합니다"}
          </label>
        </>}
      </> : <>
        <Field label="일련번호 (Serial Number)" error={serialError}
          hint="Identify Controller 응답에 사용할 ASCII 문자 1~20자입니다. 비워 두면 원래 값을 사용합니다. 수집 원본은 유지되며 실행 중인 VM에는 적용되지 않습니다.">
          <input className="ss-input ss-input--mono" disabled={busy} value={serial} spellCheck={false}
            placeholder={placeholder} onChange={(e) => setSerial(e.target.value)} />
        </Field>
        <div className="ss-vm-dock__row">
          <IconButton label="SSH 수집 기록 가져오기" icon={<Activity size={17} />} disabled={busy || !draft}
            onClick={() => { setError(null); setImporting("collector"); }} />
          <IconButton label="외부 명령 기록 추가" icon={<FileInput size={17} />} disabled={busy}
            onClick={() => { setError(null); setImporting("trace"); }} />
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
        <Field label="응답 규칙 (JSON 배열)"
          hint={`${draft ? `현재 ${draft.length.toLocaleString("ko-KR")}개 · ` : ""}1~16,384개 · 명령당 1 MiB, 총 64 MiB 이내. 새 규칙과 수정한 규칙은 직접 정의로 저장됩니다.`}>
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
      {error != null && <InlineError error={error} title={capture ? "캡처하지 못했습니다" : "저장하지 못했습니다"} />}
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

function ProfileDetail({ profile, captured, onBack, onEdit, onExport, onReload }: {
  profile: SsdProfile; captured?: boolean; onBack: () => void; onEdit: () => void; onExport: () => void; onReload: () => void;
}) {
  const api = useApi();
  const vmEnabled = useBootstrap().features.vm;
  const [selected, setSelected] = useState(0);
  const [vendorState, setVendorState] = useState(0);
  const [stale, setStale] = useState(false);
  const rule = profile.rules[selected]!;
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
        <IconButton label="프로파일을 파일로 저장" icon={<Save size={17} />} disabled={busy || stale} onClick={onExport} />
        <Button variant="primary" disabled={busy || stale} onClick={onEdit}>프로파일 편집</Button>
      </>}>
      <div className="ss-vm-dock__row">
        <strong>{profile.name}</strong><code className="ss-muted" title={profile.revision}>버전 {profile.revision.slice(0, 12)}</code>
        <span>Identify S/N <code>{serial}</code></span>
      </div>
      {captured && <p role="status">캡처 완료 · 응답 규칙 {profile.rules.length}개를 저장했습니다.
        {vmEnabled && " 동결건조를 지원하는 Linux 호스트의 정지된 VM(Windows 11 제외)에서 ‘SSD 프로파일 연결 후 시작’을 선택하세요."}</p>}
      <SsdRuleList rules={profile.rules} selected={selected} disabled={busy} onSelect={selectRule} />
      <div className="ss-vm-dock__row">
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
        <IconButton label="재생 검사" className="ss-ssd-transport" icon={busy ? <Spinner size={14} /> : <Play size={16} fill="currentColor" />}
          aria-busy={busy} disabled={busy || stale || !command.trim()} onClick={() => void replay()} />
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
