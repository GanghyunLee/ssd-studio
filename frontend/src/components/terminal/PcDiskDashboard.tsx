import { CornerDownRight, HardDrive, Monitor, RotateCw } from "lucide-react";
import { memo, useState } from "react";
import { errorMessage, type Disk, type DiskInventory, type Environment } from "../../api";
import { useBootstrap, useEnvironments } from "../../state/catalog";
import { useDiskLists, type DiskList } from "../../state/disks";
import { Button, IconButton } from "../ui/Button";
import { Dialog } from "../ui/Dialog";
import { Badge, InlineError } from "../ui/Feedback";
import { LoadingBlock } from "../ui/Spinner";
import { diskChanges, type DiskChange } from "./diskChanges";
import { groupDisks } from "./diskGroups";
import { describeDisk, formatSize, formatTime } from "./disks";
import { SshDiskQueryDialog } from "./SshDiskQueryDialog";

const labels = { added: "신규", removed: "제거", replaced: "교체", moved: "경로 변경" };

function summary(changes: Map<Disk, DiskChange>) {
  const counts = { added: 0, removed: 0, replaced: 0, moved: 0 };
  for (const { kind } of changes.values()) counts[kind]++;
  return (Object.keys(counts) as DiskChange["kind"][])
    .filter((kind) => counts[kind])
    .map((kind) => `${labels[kind]} ${counts[kind]}`).join(" · ");
}

function deviceName(disk: Disk, showId = false) {
  const name = describeDisk(disk);
  return [name, (showId || !name) && disk.wwn].filter(Boolean).join(" · ") || "식별 정보 없음";
}

function DiskRow({ disk, grouped, change }: { disk: Disk; grouped: boolean; change?: DiskChange }) {
  const controllers = disk.nvme?.controllers ?? [];
  const letters = disk.partitions.flatMap((part) => part.drive_letter ? [part.drive_letter] : []);
  return (
    <li className="ss-pc-disks__disk" data-system={disk.system || undefined}>
      <div className="ss-pc-disks__line">
        {change && <span className="ss-badge ss-pc-disks__change" data-kind={change.kind}>
          {change.kind === "removed" ? "제거됨" : labels[change.kind]}
          {"inferred" in change && change.inferred && " (추정)"}
        </span>}
        {change?.kind === "moved" && <><code>{change.before.path}</code> →</>}
        <code>{disk.path}</code>
        {disk.system && <Badge tone="danger" title={disk.system_reasons.join("\n")}>시스템 디스크</Badge>}
        {letters.length > 0 && <span>{letters.join(" ")}</span>}
        <span>{change?.kind === "replaced"
          ? `${deviceName(change.before, true)} → ${deviceName(disk, true)}`
          : deviceName(disk)}</span>
        <span className="ss-pc-disks__size">{[disk.bus, formatSize(disk.size)].filter(Boolean).join(" · ")}</span>
      </div>
      {controllers.length > 0 && (
        <div className="ss-pc-disks__controllers" data-indent={(!grouped && controllers.length > 1) || undefined}>
          {controllers.map((controller) => (
            <span key={controller.path}>
              <CornerDownRight size={12} aria-hidden /> 컨트롤러 <code>{controller.path}</code>
              {controller.transport && ` · ${controller.transport}`}
              {controller.firmware && ` · FW ${controller.firmware}`}
            </span>
          ))}
        </div>
      )}
    </li>
  );
}

function DiskRows({ inventory, changes, filter }: {
  inventory: DiskInventory;
  changes: Map<Disk, DiskChange>;
  filter: boolean;
}) {
  return (
    <ul>
      {groupDisks(inventory).map(({ disks, inferred }) => {
        const visible = filter ? disks.filter((disk) => changes.has(disk)) : disks;
        if (!visible.length) return null;
        const first = disks[0]!;
        const rows = visible.map((disk) =>
          <DiskRow key={disk.path} disk={disk} grouped={disks.length > 1} change={changes.get(disk)} />);
        if (disks.length === 1) return rows;
        return (
          <li key={first.path} className="ss-pc-disks__group">
            <div className="ss-pc-disks__line">
              <HardDrive size={14} aria-hidden />
              <strong>{inferred ? "모델·일련번호 일치 (추정)" : first.nvme?.subsystem || "동일 장치 경로"}</strong>
              <span>경로 {disks.length}개</span>
              {disks.some((disk) => disk.system) && <Badge tone="danger">시스템 디스크 포함</Badge>}
            </div>
            <ul>{rows}</ul>
          </li>
        );
      })}
    </ul>
  );
}

function diskBusy(list?: DiskList) {
  return list?.loading || list?.refreshing;
}

// A response from another PC should not repeat disk matching and grouping for this one.
const PcInventory = memo(function PcInventory({ host, list, onlyChanges, refresh, setLogin }: {
  host: Environment;
  list: DiskList | undefined;
  onlyChanges: boolean;
  refresh: (id: string) => void;
  setLogin: (host: Environment) => void;
}) {
  const { host: local } = useBootstrap();
  const ssh = host.kind === "ssh";
  const name = ssh ? host.label : "이 PC";
  const detail = ssh ? host.detail : local.hostname;
  const inventory = list?.inventory;
  const failure = inventory?.error || (list?.failure ? errorMessage(list.failure) : null);
  const date = inventory?.fetched_at;
  const pending = diskBusy(list);
  const changes = inventory && !pending && !failure ? diskChanges(inventory) : null;
  const previous = inventory?.previous_success;
  const removed = previous?.disks.filter((disk) => changes?.get(disk)?.kind === "removed");
  return (
    <section aria-label={`${name} · ${detail}`}>
      <header className="ss-pc-disks__line">
        <Monitor size={15} aria-hidden />
        <h3>{name}</h3>
        {changes && <strong className="ss-pc-disks__summary">
          {summary(changes) || (previous ? "변경 없음" : "최초 조회")}
        </strong>}
        <span>{detail}</span>
        {date && <time dateTime={date} title={new Date(date).toLocaleString()}>
          조회 {new Date(date).toLocaleDateString()} {formatTime(date)}
        </time>}
        <IconButton size="sm" label={`${name} (${detail}) 새로고침`} icon={<RotateCw size={13} aria-hidden />}
          disabled={!host.available} aria-disabled={pending}
          onClick={() => { if (!pending) refresh(host.id); }} />
      </header>
      {!host.available ? <p className="ss-pc-disks__warning">사용할 수 없는 실행 환경입니다.</p>
        : !list || pending ? <LoadingBlock>디스크 조회 중…</LoadingBlock>
        : failure ? (
          <div className="ss-pc-disks__line">
            <span className="ss-pc-disks__warning">디스크 조회 실패 · {failure}</span>
            {ssh && (host.shared_login ? <span>공유 터미널에서 SSH 로그인 후 다시 조회하세요.</span>
              : <Button size="sm" onClick={() => setLogin(host)}>SSH로 로그인해 조회</Button>)}
          </div>
        ) : inventory && changes && (
          <>
            {inventory.warnings.map((warning, i) =>
              <p key={i} className="ss-pc-disks__warning">{warning}</p>)}
            {!inventory.disks.length ? <p>디스크가 없습니다.</p>
              : !inventory.disks.some((disk) => disk.system) ?
                <p className="ss-pc-disks__warning">시스템 디스크를 확인하지 못했습니다.</p>
              : onlyChanges && inventory.disks.some((disk) => disk.system && !changes.has(disk)) &&
                <p className="ss-pc-disks__warning">변경 없는 시스템 디스크는 숨겨져 있습니다.</p>}
            <DiskRows inventory={inventory} changes={changes} filter={onlyChanges} />
            {previous && removed && removed.length > 0 && (
              <div className="ss-pc-disks__removed">
                <DiskRows inventory={{ ...previous, disks: removed }} changes={changes} filter={false} />
              </div>
            )}
          </>
        )}
    </section>
  );
});

function PcInventories({ hosts, onlyChanges, setOnlyChanges }: {
  hosts: Environment[];
  onlyChanges: boolean;
  setOnlyChanges: (checked: boolean) => void;
}) {
  const ids = hosts.filter((host) => host.available).map((host) => host.id);
  const { listFor, refresh, reload } = useDiskLists(ids, { compare: true });
  const [login, setLogin] = useState<Environment | null>(null);
  const loading = ids.some((id) => diskBusy(listFor(id)));
  return (
    <>
      <div className="ss-pc-disks__toolbar">
        <strong>PC {hosts.length}대</strong>
        <span>이 PC와 등록된 SSH 호스트 · WSL 제외</span>
        <label><input type="checkbox" checked={onlyChanges}
          onChange={(event) => setOnlyChanges(event.target.checked)} />변경 내용만 보기</label>
        <Button size="sm" icon={<RotateCw size={13} aria-hidden />}
          disabled={!ids.length} aria-disabled={loading}
          onClick={() => { if (!loading) ids.forEach(refresh); }}>전체 새로고침</Button>
      </div>
      {hosts.map((host) => (
        <PcInventory key={host.id} host={host} list={listFor(host.id)} onlyChanges={onlyChanges}
          refresh={refresh} setLogin={setLogin} />
      ))}
      {login && <SshDiskQueryDialog target={login} onFinished={() => reload(login.id, true)} onClose={() => setLogin(null)} />}
    </>
  );
}

export function PcDiskDashboard({ onClose }: { onClose: () => void }) {
  const [onlyChanges, setOnlyChanges] = useState(false);
  const environments = useEnvironments();
  const all = environments.data ?? [];
  const shells = all.filter((env) => env.kind === "powershell" || env.kind === "bash");
  const local = shells.find((env) => env.available) ?? shells[0];
  const hosts = [...(local ? [local] : []), ...all.filter((env) => env.kind === "ssh")];
  // A reused SSH ID can now point to a different machine. Drop the previous view and login.
  const key = JSON.stringify(hosts.map((host) => [host.id, host.connection_version, host.available]));
  return (
    <Dialog title="PC 통합 대시보드" size="lg" className="ss-pc-disks" onClose={onClose}>
      {environments.status === "loading" ? <LoadingBlock /> : environments.error ?
        <InlineError title="PC 목록 조회 실패" error={environments.error} onRetry={environments.reload} />
        : <PcInventories key={key} hosts={hosts} onlyChanges={onlyChanges} setOnlyChanges={setOnlyChanges} />}
    </Dialog>
  );
}
