import { memo, useMemo, useState } from "react";
import type { SsdRule } from "../../api";
import { Button } from "../ui/Button";
import { Field } from "../ui/Field";

// A deliberately small grammar. Text is never sent to a model, shell or device.
export function vendorTransition(text: string) {
  const match = /^(?:상태\s*(\d{1,5})에서|항상)\s+(?:응답|(\d{1,5})(?:으)?로\s*변경)$/.exec(text.trim());
  if (!match || Number(match[1]) > 65535 || Number(match[2]) > 65535) return null;
  return {
    state: match[1] === undefined ? null : Number(match[1]),
    next_state: match[2] === undefined ? null : Number(match[2]),
  };
}

type Props = {
  rules: SsdRule[];
  onChange: (rules: SsdRule[]) => void;
};
type Candidate = { rule: SsdRule; index: number };

const PAGE = 8;
const hex = (n: number) => "0x" + n.toString(16).toUpperCase();
const uint = (n: number, max = 0xffffffff) => Number.isInteger(n) && n >= 0 && n <= max;
const vendor = (rule: SsdRule) => uint(rule?.opcode, 255) && rule.opcode >= 0xc0;
const bytes = (s: string, length: number) => typeof s === "string" && s.length === 2 * length && !/[^a-f\d]/i.test(s);

// The JSON editor passes unvalidated drafts, including incomplete fields during typing.
function editable(rule: SsdRule) {
  const direction = rule.opcode & 3;
  return direction !== 3 && uint(rule.nsid) && uint(rule.status, 32767) &&
    (rule.result === undefined || uint(rule.result)) && rule.offset === 0 && uint(rule.length, 1024 ** 2) &&
    (direction !== 0 || !rule.length) && Array.isArray(rule.cdw) && rule.cdw.length === 6 &&
    rule.cdw.every((n) => uint(n)) && (rule.state == null || uint(rule.state, 65535)) &&
    (rule.next_state == null || uint(rule.next_state, 65535)) &&
    bytes(rule.payload, direction === 1 ? rule.length : 0) &&
    bytes(rule.data, direction === 2 && !rule.status ? rule.length : 0);
}

function matchQuery(query: string) {
  const filters = query.toLowerCase().trim().split(/\s+/).filter(Boolean).map((token) => {
    const parts = /^(?:(opcode|nsid|cdw1[0-5])=)?(0x[a-f\d]{1,8}|\d{1,10}|[a-f\d]{1,8})$/.exec(token);
    if (!parts) return () => false;
    const [, field, raw] = parts;
    const n = Number.parseInt(raw!, /[a-fx]/.test(raw!) ? 16 : 10);
    return (rule: SsdRule) => {
      if (field === "opcode") return rule.opcode === n;
      if (field === "nsid") return rule.nsid === n;
      if (field) return rule.cdw[Number(field.slice(3)) - 10] === n;
      return rule.opcode === n || rule.nsid === n || rule.cdw.includes(n);
    };
  });
  return ({ rule }: Candidate) => filters.every((test) => test(rule));
}

// Check even rows outside the search results. The backend rejects duplicate
// states and mixing unconditional/conditional variants of a single request.
function conflict(group: Candidate[], targets: Set<number>, state: number | null) {
  const lengths = new Map<string, number>();
  const states = new Map<string, Set<number | null>>();
  for (const { rule, index } of group) {
    const command = [rule.nsid, ...rule.cdw].join(",");
    if (lengths.has(command) && lengths.get(command) !== rule.length) return "같은 명령의 전송 길이가 다릅니다.";
    lengths.set(command, rule.length);
    const key = command + "/" + rule.payload.toLowerCase();
    const next = targets.has(index) ? state : rule.state ?? null;
    const seen = states.get(key) ?? new Set<number | null>();
    if (seen.has(next) || seen.has(null) || (next === null && seen.size)) {
      return "같은 요청의 상태 조건이 겹칩니다. 규칙별로 다른 상태를 지정하세요.";
    }
    seen.add(next);
    states.set(key, seen);
  }
  return null;
}

export const SsdVendorEditor = memo(function SsdVendorEditor(props: Props) {
  const [open, setOpen] = useState(false);
  if (!Array.isArray(props.rules) || !props.rules.some(vendor)) return null;
  return <details className="ss-ssd-help" onToggle={(event) => setOpen(event.currentTarget.open)}>
    <summary>Vendor 명령 동작 설명</summary>
    {open && <VendorRules {...props} />}
  </details>;
});

function VendorRules({ rules, onChange }: Props) {
  const [query, setQuery] = useState("");
  const [page, setPage] = useState(0);
  const [index, setIndex] = useState(-1);
  const [edit, setEdit] = useState<{ rules: SsdRule[]; text: string; bulk: boolean }>();
  const { text, bulk } = edit?.rules === rules ? edit : { text: "", bulk: false };
  const { choices, invalid } = useMemo(() => {
    const choices: Candidate[] = [];
    const invalid = new Set<number>();
    rules.forEach((rule, index) => {
      if (!vendor(rule)) return;
      if (editable(rule)) choices.push({ rule, index });
      else invalid.add(rule.opcode);
    });
    return { choices, invalid };
  }, [rules]);
  const matches = useMemo(() => choices.filter(matchQuery(query)), [choices, query]);
  const start = page * PAGE < matches.length ? page * PAGE : 0;
  const shown = matches.slice(start, start + PAGE);
  const selected = shown.find((item) => item.index === index) ?? shown[0];
  const opcode = selected?.rule.opcode;
  const group = matches.filter(({ rule }) => rule.opcode === opcode);
  const targets = new Set(bulk ? group.map((item) => item.index) : selected ? [selected.index] : []);
  const transition = vendorTransition(text);
  const errors = group.filter(({ rule, index }) => targets.has(index) && rule.status).length;
  const issue = !transition ? "예시 문장과 상태 번호(0~65535)를 확인하세요." :
    errors && transition.next_state != null ? "오류 응답은 상태를 변경할 수 없습니다." :
    conflict(choices.filter(({ rule }) => rule.opcode === opcode), targets, transition.state);

  function browse(nextPage: number, nextIndex = -1) {
    setPage(nextPage);
    setIndex(nextIndex);
    setEdit(undefined);
  }

  return <>
    <p>동작 지정은 선택 사항입니다. VM마다 상태 0에서 시작하며 같은 컨트롤러의 Vendor 규칙은 상태를 공유합니다. 조건이 맞지 않으면 명령이 중단됩니다.</p>
    {invalid.size > 0 && <p role="alert">형식이 잘못된 Vendor 규칙이 있습니다. 해당 opcode는 JSON을 수정한 후 편집하세요.</p>}
    <Field label="Vendor 규칙 검색" hint="opcode, NSID, CDW10~15의 값을 10진수 또는 16진수로 입력하세요. 공백으로 조건을 추가합니다.">
      <input className="ss-input" type="search" value={query} maxLength={128} placeholder="opcode=0xc2 nsid=1 cdw10=0xff"
        onChange={(e) => { setQuery(e.target.value); browse(0); }} />
    </Field>
    <div className="ss-vm-dock__row">
      <span>검색 결과 {matches.length}개 / 전체 {choices.length}개</span>
      {matches.length > PAGE && <>
        <span>{start + 1}–{start + shown.length}</span>
        <Button size="sm" disabled={!start} onClick={() => browse(start / PAGE - 1)}>이전 보기</Button>
        <Button size="sm" disabled={start + PAGE >= matches.length} onClick={() => browse(start / PAGE + 1)}>다음 보기</Button>
      </>}
    </div>
    {selected && <>
      <Field label="동작을 지정할 Vendor 규칙">
        <select className="ss-select" value={selected.index} onChange={(e) => browse(start / PAGE, Number(e.target.value))}>
          {shown.map(({ rule, index }) => <option key={index} value={index}>
            {index + 1}. {hex(rule.opcode)} · NSID {rule.nsid} · CDW10 {hex(rule.cdw[0])} · 상태 {rule.state ?? "무관"} → {rule.next_state ?? "유지"}
          </option>)}
        </select>
      </Field>
      <p className="ss-muted">CDW10~15 · {selected.rule.cdw.map(hex).join(" ")} · {selected.rule.length} B · 완료 {hex(selected.rule.status)} · DW0 {hex(selected.rule.result ?? 0)}</p>
      {group.length > 1 && <label className="ss-vm-disk-confirm">
        <input type="checkbox" checked={bulk} onChange={(e) => setEdit({ rules, text, bulk: e.target.checked })} />
        모든 페이지의 검색 결과 중 opcode {hex(selected.rule.opcode)} 규칙 {group.length}개에 적용
      </label>}
      <Field label="동작 설명" hint="정해진 문장만 해석합니다. 예) 상태 0에서 1로 변경, 상태 1에서 응답, 항상 0으로 변경, 항상 응답">
        <input className="ss-input" maxLength={60} value={text} placeholder="상태 0에서 1로 변경"
          onChange={(event) => setEdit({ rules, text: event.target.value, bulk })} />
      </Field>
      {text && <p role="status">대상 {targets.size}개 · 오류 응답 {errors}개 · {issue ?? (
        "조건 " + (transition?.state ?? "모든 상태") + " / 성공 후 " + (transition?.next_state ?? "현재 상태 유지") + " / 응답 데이터 유지"
      )}</p>}
      <Button size="sm" disabled={!!issue || invalid.has(selected.rule.opcode)} onClick={() => {
        if (!transition || issue || invalid.has(selected.rule.opcode)) return;
        onChange(rules.map((rule, i) => targets.has(i) ? { ...rule, ...transition, source: "defined" } : rule));
        setEdit(undefined);
      }}>설명을 규칙 초안에 반영</Button>
    </>}
  </>;
}
