import { HardDrive, Monitor, Plus, SquareTerminal } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import type { Environment } from "../../api";
import { useEnvironments } from "../../state/catalog";
import { usePcTargets, useSelection } from "../../state/selection";
import { useShell } from "../layout/shellContext";
import { Button, IconButton } from "../ui/Button";
import { EmptyState, InlineError } from "../ui/Feedback";
import { LoadingBlock } from "../ui/Spinner";
import { PcDiskDashboard } from "./PcDiskDashboard";

const MAX_TARGETS = 32;

function target(host: Environment) {
  return { id: host.id, version: host.connection_version ?? null };
}

export function PcList({ onSelect, onOpenSelected, busy, unread }: {
  onSelect: (id: string) => void;
  unread: ReadonlySet<string>;
  onOpenSelected: (hosts: Environment[]) => Promise<void>;
  busy: boolean;
}) {
  const { pcs, selectedPc, activeWorkspace } = useSelection();
  const [dashboard, setDashboard] = useState(false);
  const { pcTargets, stale, setPcTargets, locked } = usePcTargets(activeWorkspace?.id ?? "");
  const { openSettings } = useShell();
  const targets = pcTargets ?? [];
  const checked = new Set(targets.map(({ id }) => id));
  const available = pcs.flatMap(({ host, registered }) => registered && host?.available ? [host] : []);
  const hosts = available.filter((host) => checked.has(host.id));
  const tooMany = available.length > MAX_TARGETS;
  const selected = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    selected.current?.scrollIntoView?.({ block: "nearest" });
  }, [selectedPc?.id]);

  return (
    <nav className="ss-pcs" aria-label="PC 목록">
      <div className="ss-pcs__header">
        <strong>PC 목록</strong>
        <IconButton size="sm" label="SSH 호스트 추가" icon={<Plus size={15} aria-hidden />}
          onClick={() => openSettings("ssh-add")} />
      </div>
      <Button size="sm" className="ss-pcs__dashboard" icon={<HardDrive size={14} aria-hidden />}
        title="이 PC와 등록된 SSH 호스트의 디스크 목록" onClick={() => setDashboard(true)}>
        PC 통합 대시보드
      </Button>
      {dashboard && <PcDiskDashboard onClose={() => setDashboard(false)} />}
      <div className="ss-pcs__actions">
        <Button size="sm" variant="ghost" disabled={!available.length || tooMany || busy || locked}
          title={tooMany ? `최대 ${MAX_TARGETS}대까지 선택할 수 있습니다` : "사용 가능한 SSH 호스트 전체 선택"}
          onClick={() => setPcTargets(available.map(target))}>전체 선택</Button>
        <Button size="sm" variant="ghost" disabled={!targets.length || busy || locked}
          onClick={() => setPcTargets([])}>전체 해제</Button>
      </div>
      <div className="ss-pcs__list">
        {pcs.map(({ id, host, registered, terminals }) => {
          const label = host?.label ?? "이 PC";
          const detail = !host ? "로컬 · WSL" : registered ? host.detail : `등록 해제 · ${host.detail}`;
          const isChecked = checked.has(id);
          const activity = terminals.some((t) => t.status === "running" && (t.sudo_prompt || t.ssh_password_attempt))
            ? "인증 확인" : terminals.some((t) => unread.has(t.id)) ? "새 출력" : null;
          return (
            <div key={id} className="ss-pcs__row">
              {host ? (
                <input type="checkbox" aria-label={`${label} (${detail}) 선택`}
                  checked={isChecked}
                  disabled={busy || locked || (!isChecked && (!registered || !host.available || targets.length >= MAX_TARGETS))}
                  onChange={() => setPcTargets(isChecked
                    ? targets.filter((item) => item.id !== id)
                    : [...targets, target(host)])} />
              ) : <Monitor size={14} aria-hidden />}
              <button type="button" ref={id === selectedPc?.id ? selected : undefined}
                aria-pressed={id === selectedPc?.id}
                title={`${label}\n${detail}`} onClick={() => onSelect(id)}>
                <span className="ss-truncate">{label}</span>
                <span className="ss-pcs__count" aria-label={`열린 터미널 ${terminals.length}개`}>{terminals.length}</span>
                <span className="ss-pcs__detail ss-truncate">{detail}</span>
                {activity && <span className="ss-pcs__activity">{activity}</span>}
              </button>
            </div>
          );
        })}
      </div>
      {locked && <div className="ss-pcs__selection" role="status">예약·끼어들기 대기 중에는 PC 선택을 바꿀 수 없습니다.</div>}
      {pcTargets !== null && (
        <div className="ss-pcs__selection">
          <div className="ss-pcs__actions">
            <strong role="status">{targets.length}대 선택</strong>
            <Button size="sm" variant="ghost" disabled={busy || locked} onClick={() => setPcTargets(null)}>선택 종료</Button>
          </div>
          {stale ? <span role="alert">선택한 PC를 확인할 수 없습니다. 다시 선택하세요.</span>
            : !targets.length ? <span>제어할 PC를 선택하세요.</span>
            : <span>최대 {MAX_TARGETS}대{activeWorkspace && " · 새 요청의 Studio 터미널 명령은 선택한 PC로 제한됩니다."}</span>}
          <Button size="sm" busy={busy} disabled={stale || !hosts.length || hosts.length !== targets.length}
            onClick={() => void onOpenSelected(hosts)}>선택 PC 터미널 열기</Button>
        </div>
      )}
    </nav>
  );
}

export function PcOpenButton({ host, onOpen, compact = false }: {
  host: Environment;
  onOpen: (environment: Environment) => Promise<void>;
  compact?: boolean;
}) {
  const [busy, setBusy] = useState(false);
  const title = host.available ? `${host.label} 터미널 열기` : host.detail;
  function open() {
    setBusy(true);
    void onOpen(host).finally(() => setBusy(false));
  }
  return compact ? (
    <button type="button" className="ss-tabs__new" aria-label="터미널 열기" title={title}
      disabled={busy || !host.available} onClick={open}>
      <SquareTerminal size={16} aria-hidden />
    </button>
  ) : (
    <Button variant="primary" icon={<Plus size={15} aria-hidden />} busy={busy}
      disabled={!host.available} title={title} onClick={open}>터미널 열기</Button>
  );
}

export function PcEmpty({ onOpen }: { onOpen: (environment: Environment) => Promise<void> }) {
  const { selectedPc } = useSelection();
  const environments = useEnvironments();
  const { openSettings } = useShell();
  if (environments.status === "loading") return <LoadingBlock>SSH 호스트를 불러오는 중…</LoadingBlock>;
  if (environments.status === "error") {
    return <InlineError title="SSH 호스트를 불러오지 못했습니다" error={environments.error} onRetry={environments.reload} />;
  }
  if (!selectedPc?.host) {
    return (
      <EmptyState icon={<Monitor size={20} aria-hidden />} title="등록된 SSH 호스트가 없습니다">
        <Button onClick={() => openSettings("ssh-add")}>SSH 호스트 추가…</Button>
      </EmptyState>
    );
  }
  const { host } = selectedPc;
  return (
    <EmptyState icon={<Monitor size={20} aria-hidden />} title="열린 터미널이 없습니다"
      description={`${host.label} · ${host.detail}`}>
      <PcOpenButton key={host.id} host={host} onOpen={onOpen} />
    </EmptyState>
  );
}
