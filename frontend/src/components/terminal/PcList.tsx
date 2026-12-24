import { Monitor, Plus } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import type { Environment } from "../../api";
import { useEnvironments } from "../../state/catalog";
import { useSelection } from "../../state/selection";
import { useShell } from "../layout/shellContext";
import { Button } from "../ui/Button";
import { EmptyState, InlineError } from "../ui/Feedback";
import { LoadingBlock } from "../ui/Spinner";

export function PcList({ dev = false }: { dev?: boolean }) {
  const { pcs, selectedPc, selectPc } = useSelection(dev);
  const selected = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    selected.current?.scrollIntoView?.({ block: "nearest" });
  }, [selectedPc?.host.id]);
  return (
    <nav className="ss-pcs" aria-label="SSH 호스트">
      {pcs.map(({ host, terminals }) => (
        <button
          type="button"
          key={host.id}
          ref={host.id === selectedPc?.host.id ? selected : undefined}
          aria-pressed={host.id === selectedPc?.host.id}
          title={`${host.label}\n${host.detail}`}
          onClick={() => selectPc(host.id)}
        >
          <span className="ss-truncate">{host.label}</span>
          <span className="ss-pcs__count" aria-label={`열린 터미널 ${terminals.length}개`}>{terminals.length}</span>
          <span className="ss-pcs__detail ss-truncate">{host.detail}</span>
        </button>
      ))}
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
      <Plus size={16} aria-hidden />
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
  if (!selectedPc) {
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
