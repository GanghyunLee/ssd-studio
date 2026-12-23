import { Cpu, Layers, Pencil, Plus, Trash2, X, type LucideIcon } from "lucide-react";
import { useState } from "react";
import { useEnvironments } from "../../state/catalog";
import { isRecord, readStored, writeStored } from "../../state/storage";
import { useTerminals } from "../../state/terminals";
import { groupEnvironments, LOCATION_META } from "../terminal/environment";
import { Button, IconButton } from "../ui/Button";
import { ConfirmDialog, Dialog } from "../ui/Dialog";

export interface TargetGroup {
  name: string;
  environments: { id: string; version: string | null }[];
  consoles: { id: string; vm_id: string }[];
}

interface Choice {
  key: string;
  label: string;
  detail: string;
  Icon: LucideIcon;
  available: boolean;
  target: TargetGroup["environments"][number] | TargetGroup["consoles"][number];
}

function parseGroups(value: unknown): TargetGroup[] | null {
  if (!Array.isArray(value)) return null;
  return value.filter((g): g is TargetGroup =>
    isRecord(g) && typeof g.name === "string" && g.name.trim() !== "" && g.name.length <= 40 &&
    Array.isArray(g.environments) && Array.isArray(g.consoles) &&
    g.environments.every((e) => isRecord(e) && typeof e.id === "string" &&
      (e.version === null || typeof e.version === "string")) &&
    g.consoles.every((t) => isRecord(t) && typeof t.id === "string" && typeof t.vm_id === "string") &&
    g.environments.length + g.consoles.length > 0 && g.environments.length + g.consoles.length <= 32,
  );
}

export function requireSavedGroup(workspaceId: string, group: TargetGroup) {
  const groups = readStored(`target-groups.${workspaceId}`, parseGroups);
  if (!groups?.some((saved) => JSON.stringify(saved) === JSON.stringify(group))) {
    throw new Error("다른 화면에서 그룹이 변경되거나 삭제됐습니다. 환경 그룹을 다시 선택하세요.");
  }
}

function keys(group: TargetGroup) {
  return [
    ...group.environments.map((e) => JSON.stringify(["env", e.id, e.version])),
    ...group.consoles.map((c) => JSON.stringify(["vm", c.id, c.vm_id])),
  ];
}

function useChoices(workspaceId: string): Choice[] {
  const environments = useEnvironments();
  const { terminals } = useTerminals();
  const choices: Choice[] = [];
  for (const group of groupEnvironments(environments.data ?? [])) {
    for (const env of group.environments) {
      const version = env.connection_version ?? null;
      choices.push({
        key: JSON.stringify(["env", env.id, version]),
        label: env.label,
        detail: [group.label, env.detail, !env.available && "사용 불가"].filter(Boolean).join(" · "),
        Icon: LOCATION_META[group.location].Icon,
        available: env.available,
        target: { id: env.id, version },
      });
    }
  }
  for (const t of terminals) {
    if (!t.vm_id || t.workspace_id !== workspaceId || t.status !== "running" || t.host_changed) continue;
    choices.push({
      key: JSON.stringify(["vm", t.id, t.vm_id]),
      label: t.title,
      detail: `VM 시리얼 · ${t.environment.label} · ${t.vm_id}`,
      Icon: Cpu,
      available: true,
      target: { id: t.id, vm_id: t.vm_id },
    });
  }
  return choices;
}

interface Props {
  workspaceId: string;
  selected: TargetGroup | null;
  onChange: (group: TargetGroup | null) => void;
  disabled: boolean;
}

function describe(group: TargetGroup, choices: Choice[]) {
  const members = keys(group).map((key) => choices.find((c) => c.key === key && c.available));
  return {
    stale: members.some((c) => !c),
    summary: members.map((c) => c ? c.label : "대상 변경 또는 종료").join(" · "),
  };
}

export function TargetGroups({ workspaceId, selected, onChange, disabled }: Props) {
  const [open, setOpen] = useState(false);
  const choices = useChoices(workspaceId);
  const info = selected && describe(selected, choices);
  return (
    <span className="ss-target-groups" data-selected={!!selected || undefined} data-stale={info?.stale || undefined}>
      <Button variant="ghost" size="sm" disabled={disabled} icon={<Layers size={14} aria-hidden />}
        title={info?.summary ?? "여러 환경에 한 번에 요청하기"} onClick={() => setOpen(true)}>
        {selected ? `${selected.name} · ${keys(selected).length}개${info?.stale ? " · 재선택 필요" : ""}` : "환경 그룹"}
      </Button>
      {selected && <IconButton size="sm" label="그룹 선택 해제" icon={<X size={13} />} disabled={disabled}
        onClick={() => onChange(null)} />}
      {open && !disabled && <GroupDialog
        storageKey={`target-groups.${workspaceId}`} choices={choices} selected={selected}
        onClose={() => setOpen(false)} onChange={onChange} />}
    </span>
  );
}

const empty: TargetGroup = { name: "", environments: [], consoles: [] };

function GroupDialog({ storageKey, choices, selected, onClose, onChange }: {
  storageKey: string;
  choices: Choice[];
  selected: TargetGroup | null;
  onClose: () => void;
  onChange: Props["onChange"];
}) {
  const [groups, setGroups] = useState(() => readStored(storageKey, parseGroups) ?? []);
  const [editing, setEditing] = useState<TargetGroup | null>(groups.length ? null : empty);
  const [deleting, setDeleting] = useState<TargetGroup | null>(null);
  const [error, setError] = useState("");

  function save(next: TargetGroup[]) {
    writeStored(storageKey, next);
    if (JSON.stringify(readStored(storageKey, parseGroups)) !== JSON.stringify(next)) {
      setError("그룹을 저장하지 못했습니다. 브라우저 저장소를 확인하세요.");
      return false;
    }
    setGroups(next);
    return true;
  }

  function choose(group: TargetGroup) {
    onChange(group);
    onClose();
  }

  if (editing) return <GroupEditor initial={editing} choices={choices} error={error}
    onClose={onClose} onCancel={() => groups.length ? setEditing(null) : onClose()}
    onSave={(group) => {
      if (groups.some((g) => g !== editing && g.name.toLowerCase() === group.name.toLowerCase())) {
        setError("이미 사용 중인 그룹 이름입니다.");
        return;
      }
      if (save(editing === empty ? [...groups, group] : groups.map((g) => g === editing ? group : g))) choose(group);
    }} />;
  if (deleting) return <ConfirmDialog title="환경 그룹 삭제" confirmLabel="삭제"
    message={`‘${deleting.name}’ 그룹을 삭제합니다. 실행 환경과 열린 터미널은 유지됩니다.`}
    onClose={() => setDeleting(null)} onConfirm={() => {
      if (!save(groups.filter((g) => g !== deleting))) return;
      if (selected?.name === deleting.name) onChange(null);
    }} />;

  return <Dialog title="환경 그룹" description="그룹을 선택한 뒤 채팅에 요청을 입력하세요. 선택을 해제할 때까지 이 대화에 적용됩니다."
    onClose={onClose} footer={<Button variant="primary" icon={<Plus size={15} />}
      onClick={() => { setError(""); setEditing(empty); }}>새 그룹</Button>}>
    {error && <p className="ss-field__error" role="alert">{error}</p>}
    {groups.map((g) => {
      const { stale, summary } = describe(g, choices);
      return <div className="ss-group-row" key={g.name}>
        <button type="button" className="ss-group-option" disabled={stale} aria-pressed={g.name === selected?.name}
          onClick={() => choose(g)}>
          <strong>{g.name} · {keys(g).length}개</strong>
          <span>{summary}{stale && " · 수정에서 다시 선택하세요"}</span>
        </button>
        <IconButton label={`${g.name} 수정`} icon={<Pencil size={15} />} onClick={() => { setError(""); setEditing(g); }} />
        <IconButton label={`${g.name} 삭제`} tone="danger" icon={<Trash2 size={15} />} onClick={() => setDeleting(g)} />
      </div>;
    })}
  </Dialog>;
}

function GroupEditor({ initial, choices, error, onSave, onClose, onCancel }: {
  initial: TargetGroup;
  choices: Choice[];
  error: string;
  onSave: (group: TargetGroup) => void;
  onClose: () => void;
  onCancel: () => void;
}) {
  const [name, setName] = useState(initial.name);
  const [query, setQuery] = useState("");
  const filter = query.trim().toLowerCase();
  const visible = choices.filter((c) => `${c.label} ${c.detail}`.toLowerCase().includes(filter));
  const [checked, setChecked] = useState(() => new Set(keys(initial)));
  const members = choices.filter((c) => checked.has(c.key) && c.available);
  const stale = checked.size - members.length;
  const enabled = visible.filter((c) => c.available);
  const all = enabled.every((c) => checked.has(c.key));
  const combined = new Set([...checked, ...enabled.map((c) => c.key)]);
  const group: TargetGroup = { name: name.trim(), environments: [], consoles: [] };
  for (const { target } of members) {
    if ("vm_id" in target) group.consoles.push(target);
    else group.environments.push(target);
  }
  return <Dialog title={initial === empty ? "환경 그룹 만들기" : "환경 그룹 수정"} onClose={onClose}
    description="이 브라우저의 현재 Workspace에 저장합니다. 같은 환경의 탭이 여러 개여도 한 번만 요청합니다."
    footer={<>
      <Button variant="ghost" onClick={onCancel}>취소</Button>
      <Button variant="primary" disabled={!group.name || !members.length || members.length > 32 || stale > 0}
        onClick={() => onSave(group)}>저장하고 선택</Button>
    </>}>
    <label className="ss-field">
      <span className="ss-field__label">그룹 이름</span>
      <input className="ss-input" placeholder="예: 빌드 서버" maxLength={40} value={name}
        onChange={(e) => setName(e.target.value)} />
    </label>
    <div className="ss-group-count">
      실행 대상 · {members.length} / 32개 선택
      <Button size="sm" variant="ghost" disabled={!enabled.length || (!all && combined.size - stale > 32)}
        onClick={() => {
          if (all) {
            for (const c of enabled) combined.delete(c.key);
          }
          setChecked(combined);
        }}>
        {filter ? "검색 결과" : "전체"} {all && enabled.length ? "해제" : "선택"}
      </Button>
    </div>
    {(choices.length > 5 || query) && <input className="ss-input" type="search" aria-label="실행 대상 검색"
      placeholder="이름, 유형, 주소 검색" value={query} onChange={(e) => setQuery(e.target.value)} />}
    {!visible.length && <p className="ss-field__hint">{filter ? "검색 결과가 없습니다." : "선택할 실행 환경이 없습니다."}</p>}
    {!!stale && <div className="ss-group-row" role="alert">
      변경되거나 종료된 대상이 {stale}개 있습니다.
      <Button size="sm" onClick={() => setChecked(new Set(members.map((c) => c.key)))}>목록에서 제외</Button>
    </div>}
    {visible.map(({ key, label, detail, Icon, available }) =>
      <label className="ss-group-row" key={key}>
        <input type="checkbox" checked={checked.has(key)} disabled={!available || (!checked.has(key) && members.length >= 32)}
          onChange={() => {
            const next = new Set(checked);
            if (next.has(key)) next.delete(key);
            else next.add(key);
            setChecked(next);
          }} />
        <Icon size={16} aria-hidden />
        <span className="ss-group-option"><strong>{label}</strong><span>{detail}</span></span>
      </label>)}
    <p className="ss-field__hint">VM은 이 Workspace에서 시리얼 콘솔을 열고 POSIX 셸에 로그인한 뒤 선택하세요. 게스트 명령은 매번 승인이 필요합니다.</p>
    {error && <p role="alert" className="ss-field__error">{error}</p>}
  </Dialog>;
}
