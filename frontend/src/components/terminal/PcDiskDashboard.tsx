import { CornerDownRight, HardDrive, Monitor, RotateCw } from "lucide-react";
import { useState } from "react";
import { errorMessage, type Disk, type DiskInventory, type Environment } from "../../api";
import { useBootstrap, useEnvironments } from "../../state/catalog";
import { useDiskLists } from "../../state/disks";
import { Button, IconButton } from "../ui/Button";
import { Dialog } from "../ui/Dialog";
import { Badge, InlineError } from "../ui/Feedback";
import { LoadingBlock } from "../ui/Spinner";
import { groupDisks } from "./diskGroups";
import { describeDisk, formatSize, formatTime } from "./disks";
import { SshDiskQueryDialog } from "./SshDiskQueryDialog";

function DiskRow({ disk, grouped }: { disk: Disk; grouped: boolean }) {
  const controllers = disk.nvme?.controllers ?? [];
  const letters = disk.partitions.flatMap((part) => part.drive_letter ? [part.drive_letter] : []);
  return (
    <li className="ss-pc-disks__disk" data-system={disk.system || undefined}>
      <div className="ss-pc-disks__line">
        <code>{disk.path}</code>
        {disk.system && <Badge tone="danger">시스템 디스크</Badge>}
        {letters.length > 0 && <span>{letters.join(" ")}</span>}
        <span>{describeDisk(disk) || disk.wwn || "식별 정보 없음"}</span>
        <span className="ss-pc-disks__size">{[disk.bus, formatSize(disk.size)].filter(Boolean).join(" · ")}</span>
      </div>
      {disk.system && disk.system_reasons.length > 0 &&
        <p className="ss-pc-disks__reason">{disk.system_reasons.join(" · ")}</p>}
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

function DiskRows({ inventory }: { inventory: DiskInventory }) {
  const { disks, warnings } = inventory;
  return (
    <>
      {warnings.map((warning, i) => <p key={i} className="ss-pc-disks__warning">{warning}</p>)}
      {disks.length === 0 ? <p>디스크가 없습니다.</p> : (
        <>
          {!disks.some((disk) => disk.system) &&
            <p className="ss-pc-disks__warning">시스템 디스크를 확인하지 못했습니다.</p>}
          <ul>
            {groupDisks(inventory).map(({ disks: members, inferred }) => {
              const first = members[0]!;
              if (members.length === 1) return <DiskRow key={first.path} disk={first} grouped={false} />;
              return (
                <li key={first.path} className="ss-pc-disks__group">
                  <div className="ss-pc-disks__line">
                    <HardDrive size={14} aria-hidden />
                    <strong>{inferred ? "모델·일련번호 일치 (추정)" : first.nvme?.subsystem || "동일 장치 경로"}</strong>
                    <span>경로 {members.length}개</span>
                    {members.some((disk) => disk.system) && <Badge tone="danger">시스템 디스크 포함</Badge>}
                  </div>
                  <ul>{members.map((disk) => <DiskRow key={disk.path} disk={disk} grouped />)}</ul>
                </li>
              );
            })}
          </ul>
        </>
      )}
    </>
  );
}

function PcInventories({ hosts }: { hosts: Environment[] }) {
  const ids = hosts.filter((host) => host.available).map((host) => host.id);
  const { lists, refresh, reload } = useDiskLists(ids);
  const [login, setLogin] = useState<Environment | null>(null);
  const { host: local } = useBootstrap();
  const loading = ids.some((id) => lists[id]?.loading);
  return (
    <>
      <div className="ss-pc-disks__toolbar">
        <strong>PC {hosts.length}대</strong>
        <span>이 PC와 등록된 SSH 호스트 · WSL 제외</span>
        <Button size="sm" icon={<RotateCw size={13} aria-hidden />}
          disabled={!ids.length} aria-disabled={loading}
          onClick={() => { if (!loading) ids.forEach(refresh); }}>전체 새로고침</Button>
      </div>
      {hosts.map((host) => {
        const ssh = host.kind === "ssh";
        const name = ssh ? host.label : "이 PC";
        const detail = ssh ? host.detail : local.hostname;
        const list = lists[host.id];
        const inventory = list?.inventory;
        const failure = inventory?.error || (list?.failure ? errorMessage(list.failure) : null);
        const date = inventory?.fetched_at;
        return (
          <section key={host.id} aria-label={`${name} · ${detail}`}>
            <header className="ss-pc-disks__line">
              <Monitor size={15} aria-hidden />
              <h3>{name}</h3>
              <span>{detail}</span>
              {date && <time dateTime={date} title={new Date(date).toLocaleString()}>
                조회 {new Date(date).toLocaleDateString()} {formatTime(date)}
              </time>}
              <IconButton size="sm" label={`${name} (${detail}) 새로고침`} icon={<RotateCw size={13} aria-hidden />}
                disabled={!host.available} aria-disabled={list?.loading}
                onClick={() => { if (!list?.loading) refresh(host.id); }} />
            </header>
            {!host.available ? <p className="ss-pc-disks__warning">사용할 수 없는 실행 환경입니다.</p>
              : !list || list.loading ? <LoadingBlock>디스크 조회 중…</LoadingBlock>
              : failure ? (
                <div className="ss-pc-disks__line">
                  <span className="ss-pc-disks__warning">디스크 조회 실패 · {failure}</span>
                  {ssh && (host.shared_login ? <span>공유 터미널에서 SSH 로그인 후 다시 조회하세요.</span>
                    : <Button size="sm" onClick={() => setLogin(host)}>SSH로 로그인해 조회</Button>)}
                </div>
              ) : inventory && <DiskRows inventory={inventory} />}
          </section>
        );
      })}
      {login && <SshDiskQueryDialog target={login} onFinished={() => reload(login.id)} onClose={() => setLogin(null)} />}
    </>
  );
}

export function PcDiskDashboard({ onClose }: { onClose: () => void }) {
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
        : <PcInventories key={key} hosts={hosts} />}
    </Dialog>
  );
}
