import { Pencil, Plus, RotateCw } from "lucide-react";
import { memo, useMemo, useState } from "react";
import type { AgentProvider, ModelEdit, ProviderModels as ModelData } from "../../api";
import { useAgentProviders, useProviderModels } from "../../state/catalog";
import { useModelSnapshot } from "../../state/providerModels";
import { Button } from "../ui/Button";
import { Badge, InlineError } from "../ui/Feedback";
import { Field } from "../ui/Field";
import { LoadingBlock } from "../ui/Spinner";
import { LocalLLMEditor } from "./LocalLLMsSettings";
import { SettingsHeader } from "./settingsCommon";

export function ModelsSettings({ openProviders }: { openProviders: () => void }) {
  const providers = useAgentProviders();
  const [selected, select] = useState("");
  const list = providers.data?.providers.filter((item) => item.available) ?? [];
  const provider = list.find((item) => item.id === selected) ?? list[0];
  return <>
    <SettingsHeader title="모델" description="실행할 때 한 번 불러옵니다. 로그인이나 서버 설정이 바뀌면 목록을 새로고침하세요." />
    {providers.status === "loading" ? <LoadingBlock>Provider를 불러오는 중…</LoadingBlock>
      : provider ? <>
        <Field label="Provider">
          <select className="ss-select" value={provider.id} onChange={(e) => select(e.target.value)}>
            {list.map((item) => <option key={item.id} value={item.id}>{item.label} ({item.id})</option>)}
          </select>
        </Field>
        <ProviderModels key={provider.id} provider={provider} />
      </> : <Button onClick={openProviders}>사용 가능한 Provider 설정하기</Button>}
  </>;
}

type ModelDraft = ModelEdit & { original?: string; revision: string; expected: ModelEdit[] };

function ProviderModels({ provider }: { provider: AgentProvider }) {
  const list = useProviderModels(provider.id);
  const providers = useAgentProviders();
  const [editingLocal, editLocal] = useState(false);
  const { data, pending, error } = useModelSnapshot(list);
  const [draft, edit] = useState<ModelDraft | null>(null);
  const edits = data?.models ?? [];
  const catalog = data?.catalog;
  const models = useMemo(() => indexModels(data), [data]);
  const id = draft?.id.trim() ?? "";
  const duplicate = id !== draft?.original && models.ids.has(id);
  const invalid = !!draft?.added && !!id && (/\s/.test(id) || id.startsWith("-"));
  const save = async (item?: ModelEdit) => {
    if (!draft) return;
    const next = draft.expected.filter((entry) => entry.id !== draft.original);
    if (item) next.push(item);
    try {
      await list.save(provider.kind, draft.revision, draft.expected, next);
      edit(null);
    } catch {
      // Keep the draft and show the shared request error.
    }
  };
  const local = provider.kind === "local";
  if (editingLocal && provider.local_llm_id) {
    return <section className="ss-settings-group ss-settings-card ss-settings-card--padded">
      <LocalLLMEditor localLlmId={provider.local_llm_id} label={provider.label}
        onCancel={() => editLocal(false)} onSaved={() => { editLocal(false); providers.reload(); }} />
    </section>;
  }
  return <section className="ss-settings-group">
    <div className="ss-settings-group__head">
      <h4 className="ss-settings-group__title">모델 목록</h4>
      <Button size="sm" variant="ghost" icon={<RotateCw size={13} />} disabled={!!draft}
        busy={pending && !draft} onClick={() => void list.refresh()}>새로고침</Button>
      {local ? provider.local_llm_id &&
        <Button size="sm" disabled={pending || !!draft} onClick={() => editLocal(true)}>모델 추가·수정 (YAML)</Button> :
        <Button size="sm" icon={<Plus size={13} />} disabled={pending || !!draft || !data}
          onClick={() => data && edit({ id: "", label: "", added: true, revision: data.revision, expected: edits })}>모델 추가</Button>}
    </div>
    {local && !provider.local_llm_id &&
      <p className="ss-settings-llm-form__note">모델 ID는 providers.yaml에 연결된 Local LLM 파일에서 편집하세요.</p>}
    {error != null && <InlineError title="모델 정보를 처리하지 못했습니다" error={error} />}
    {catalog?.model_discovery?.map((item) => item.error &&
      <p key={item.endpoint} className="ss-field__error" role="alert">{item.endpoint} · {item.error}</p>)}
    {draft && <form className="ss-settings-card ss-settings-card--padded ss-settings-llm-form"
      onKeyDown={(e) => {
        if (e.key === "Escape" && !pending) { e.stopPropagation(); edit(null); }
      }}
      onSubmit={(e) => {
        e.preventDefault();
        if (id && !duplicate && !invalid && !pending) void save({ id, label: draft.label.trim() || id, added: draft.added });
      }}>
      <div className="ss-settings-llm-form__grid">
        <Field label="모델 ID" error={duplicate ? "이미 있는 모델 ID입니다." : invalid ? "모델 ID를 확인하세요." : undefined}>
          <input className="ss-input ss-input--mono" required maxLength={128} readOnly={!draft.added} disabled={pending}
            autoFocus={draft.added} value={draft.id} onChange={(e) => edit({ ...draft, id: e.target.value })} />
        </Field>
        <Field label="표시 이름">
          <input className="ss-input" maxLength={128} disabled={pending} placeholder={id || "모델 ID와 동일"} autoFocus={!draft.added}
            value={draft.label} onChange={(e) => edit({ ...draft, label: e.target.value })} />
        </Field>
      </div>
      <p className="ss-settings-llm-form__note">{!draft.added ? "제공자가 지정한 모델 ID는 변경할 수 없습니다." :
        provider.kind === "codex" ? "계정에서 확인된 모델만 선택할 수 있습니다." :
        "서버가 지원하는 정확한 ID를 입력하세요. 저장할 때 모델을 실행하지 않습니다."}</p>
      <div className="ss-settings-llm-form__actions">
        {draft.original !== undefined && models.custom.has(draft.original) &&
          <Button variant="ghost" disabled={pending} onClick={() => void save()}>{draft.added ? "목록에서 제거" : "이름 초기화"}</Button>}
        <Button disabled={pending} onClick={() => edit(null)}>취소</Button>
        <Button variant="primary" type="submit" busy={pending} disabled={!id || duplicate || invalid}>저장</Button>
      </div>
    </form>}
    {pending && !data && <LoadingBlock>모델을 불러오는 중…</LoadingBlock>}
    <ModelRows data={data} models={models} disabled={pending || !!draft} edit={edit} />
  </section>;
}

function indexModels(data?: ModelData) {
  const rows = new Map(data?.catalog?.models.map(item => [item.id, item]));
  const custom = new Map(data?.models?.map(item => [item.id, item]));
  return { rows, custom, ids: new Set([...rows.keys(), ...custom.keys()]) };
}

const ModelRows = memo(function ModelRows({ data, models, disabled, edit }: {
  data?: ModelData;
  models: ReturnType<typeof indexModels>;
  disabled: boolean;
  edit: (draft: ModelDraft) => void;
}) {
  return (
    <ul className="ss-settings-card ss-settings-list" aria-label="모델 목록">
      {[...models.ids].map((key) => {
        const row = models.rows.get(key);
        const custom = models.custom.get(key);
        const label = custom?.label ?? row?.label ?? key;
        return <li key={key} className="ss-settings-row">
          <div className="ss-settings-row__main">
            <div className="ss-settings-row__title">
              <span className="ss-truncate">{label}</span>
              {data?.catalog?.defaults.model === key && <Badge tone="neutral">기본</Badge>}
              {custom?.added && <Badge tone="neutral">직접 추가</Badge>}
            </div>
            {label !== key && <div className="ss-settings-row__meta ss-mono">{key}</div>}
            {(!row || row.available === false) &&
              <div className="ss-settings-row__reason">{row?.detail || "제공자 목록에서 확인되지 않았습니다."}</div>}
          </div>
          <Button size="sm" variant="ghost" icon={<Pencil size={13} />} disabled={disabled}
            aria-label={label + " 수정"} onClick={() => data && edit({
              original: key, id: key, label, added: !!custom?.added, revision: data.revision, expected: data.models ?? [],
            })}>수정</Button>
        </li>;
      })}
    </ul>
  );
});
