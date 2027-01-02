import { RotateCw, TriangleExclamationPoint } from "lucide-react";
import { useId, useState, type ReactNode } from "react";
import { errorMessage, type Disk } from "../../api";
import type { DiskList } from "../../state/disks";
import { Button } from "../ui/Button";
import { Badge } from "../ui/Feedback";
import { LoadingBlock } from "../ui/Spinner";
import { describeDisk, formatSize, formatTime, type DiskIndex } from "./disks";

export const SYSTEM_DISK_WARNING = "시스템 디스크입니다. 지정해도 '모두 허용'에서 장치 작업을 묻습니다";

/** Why there is no list to pick from (its own `error` or a failed request), as shown; else null. */
function diskListFailure(list: DiskList | undefined, sshLogin: boolean, requireInventory: boolean): string | null {
  const reason = list?.inventory?.error || (list?.failure ? errorMessage(list.failure) : null);
  if (!reason) return null;
  const hint = sshLogin
    ? "이 탭은 기본 OpenSSH로 열렸습니다. 디스크 목록만 조회하려면 SSH로 로그인해 조회를 선택하세요."
    : requireInventory ? "목록을 새로고침하세요." : "장치 경로를 직접 입력할 수 있습니다.";
  return `디스크 목록을 가져오지 못했습니다: ${reason.replace(/[.\s]+$/, "")}. ${hint}`;
}

export function DiskWarning({ id, children }: { id?: string; children: ReactNode }) {
  return (
    <p id={id} role={id ? "alert" : undefined} className="ss-test-devices__notice ss-test-devices__warning">
      <TriangleExclamationPoint size={12} aria-hidden className="ss-test-devices__notice-icon" />
      {children}
    </p>
  );
}

export interface DiskListPanelProps {
  list: DiskList | undefined;
  index: DiskIndex;
  devices: string[];
  /** A designation change is in flight. */
  locked: boolean;
  requireInventory: boolean;
  onPick: (path: string) => void;
  onRefresh: () => void;
  onSshLogin?: () => void;
  onSshSettings?: () => void;
}

/** Disks to pick from (a disk or NVMe controller `path`); a system disk takes a confirming click. */
export function DiskListPanel({ list, index, devices, locked, requireInventory, onPick, onRefresh, onSshLogin, onSshSettings }: DiskListPanelProps) {
  const [confirmation, setConfirmation] = useState<{ path: string; diskPath: string; version: number } | null>(null);
  const warningId = useId();
  const inventory = list?.inventory ?? null;
  // A new inventory can reuse a path for another disk.
  const confirming = confirmation && confirmation.version === inventory?.version ? confirmation : null;
  const failure = diskListFailure(list, Boolean(onSshLogin), requireInventory);
  const designated = new Set(devices.map(index.key));

  function pickButton(path: string, identified: boolean, diskPath: string) {
    const done = designated.has(index.key(path));
    const unknown = requireInventory && !identified;
    const asking = confirming?.diskPath === diskPath && confirming.path === path && !done;
    const label = done ? "지정됨" : unknown ? "식별 정보 없음" : asking ? "그래도 지정" : "지정";
    const pick = () => {
      const system = index.system(path).length > 0;
      setConfirmation(system && !asking && inventory ? { path, diskPath, version: inventory.version } : null);
      if (!system || asking) onPick(path);
    };
    return (
      <Button
        size="sm"
        variant={asking ? "danger" : "secondary"}
        className="ss-test-devices__end"
        aria-label={`${path} ${label}`}
        aria-describedby={asking ? warningId : undefined}
        disabled={locked || done || unknown}
        onClick={pick}
      >
        {label}
      </Button>
    );
  }

  function row(disk: Disk) {
    // A controller can be listed under multiple namespaces.
    const askingPath = confirming?.diskPath === disk.path ? confirming.path : null;
    const by = disk.by_id;
    const parts = disk.partitions.map((part) => {
      const where = [part.drive_letter, ...part.mountpoints].filter(Boolean).join(" ");
      return where ? `${part.path} (${where})` : part.path;
    });
    const controllers = disk.nvme?.controllers ?? [];
    return (
      <li key={disk.path} className="ss-test-devices__disk">
        <div className="ss-test-devices__row">
          <code className="ss-test-devices__path">{disk.path}</code>
          {disk.system && (
            <Badge tone="danger" title={disk.system_reasons.join("\n")}>
              시스템 디스크
            </Badge>
          )}
          {pickButton(disk.path, Boolean(disk.serial || disk.wwn), disk.path)}
        </div>
        {askingPath === disk.path && <DiskWarning id={warningId}>{SYSTEM_DISK_WARNING}</DiskWarning>}
        <p className="ss-test-devices__meta" title={disk.wwn ? `WWN ${disk.wwn}` : undefined}>
          {[describeDisk(disk), formatSize(disk.size), disk.bus, disk.wwn && `WWN ${disk.wwn}`]
            .filter(Boolean)
            .join(" · ")}
        </p>
        {disk.system && disk.system_reasons.length > 0 && (
          <p className="ss-test-devices__meta">근거: {disk.system_reasons.join(", ")}</p>
        )}
        {by.length === 1 && <code className="ss-test-devices__path">{by[0]}</code>}
        {by.length > 1 && (
          <details className="ss-test-devices__meta">
            <summary><code>{by[0]}</code> 외 {by.length - 1}개</summary>
            {by.slice(1).map((path) => <div key={path}><code>{path}</code></div>)}
          </details>
        )}
        {parts.length > 0 && <p className="ss-test-devices__meta">파티션: {parts.join(", ")}</p>}
        {controllers.map((controller) => (
          <div key={controller.path} className="ss-test-devices__row">
            <code className="ss-test-devices__path">{controller.path}</code>
            <span className="ss-test-devices__meta">
              {["NVMe 컨트롤러", controller.transport, describeDisk(controller)].filter(Boolean).join(" · ")}
            </span>
            {pickButton(controller.path, Boolean(controller.serial), disk.path)}
            {askingPath === controller.path && <DiskWarning id={warningId}>{SYSTEM_DISK_WARNING}</DiskWarning>}
          </div>
        ))}
      </li>
    );
  }

  return (
    <div
      className="ss-test-devices__panel"
      role="region"
      aria-label="디스크 목록"
    >
      <div className="ss-test-devices__row">
        <strong>디스크 목록</strong>
        {!failure && inventory && <span className="ss-test-devices__meta">총 {inventory.disks.length}개</span>}
        {inventory?.fetched_at && (
          <span className="ss-test-devices__meta" title={new Date(inventory.fetched_at).toLocaleString()}>
            조회: {formatTime(inventory.fetched_at)}
          </span>
        )}
        <Button
          size="sm"
          variant="ghost"
          className="ss-test-devices__end"
          icon={<RotateCw size={12} aria-hidden />}
          busy={list?.refreshing ?? false}
          onClick={onRefresh}
        >
          새로고침
        </Button>
        {onSshLogin && (
          <Button size="sm" variant="secondary" disabled={list?.loading} onClick={onSshLogin}>
            SSH로 로그인해 조회
          </Button>
        )}
        {failure && onSshSettings && (
          <Button size="sm" variant="secondary" onClick={onSshSettings}>
            SSH 호스트 설정
          </Button>
        )}
      </div>
      {inventory?.note && <p className="ss-test-devices__meta">{inventory.note}</p>}
      {inventory?.warnings.map((warning) => <DiskWarning key={warning}>{warning}</DiskWarning>)}
      {failure !== null ? (
        <>
          <DiskWarning>{failure}</DiskWarning>
          {inventory?.last_good && (
            <p className="ss-test-devices__meta">
              시스템 디스크 판별은 마지막으로 성공한 목록
              {inventory.last_good.fetched_at && `(조회: ${formatTime(inventory.last_good.fetched_at)})`}을 계속 씁니다.
            </p>
          )}
        </>
      ) : !inventory ? (
        <LoadingBlock>디스크 목록을 불러오는 중…</LoadingBlock>
      ) : inventory.disks.length === 0 ? (
        <p className="ss-test-devices__meta">디스크가 없습니다</p>
      ) : (
        <ul className="ss-test-devices__list ss-test-devices__disks" aria-label="디스크">
          {inventory.disks.map(row)}
        </ul>
      )}
    </div>
  );
}
