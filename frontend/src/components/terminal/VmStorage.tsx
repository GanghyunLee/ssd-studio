import { memo } from "react";
import type { VmNvmeController, VmRun } from "../../api";
import { Badge } from "../ui/Feedback";
import { describeDisk, formatSize } from "./disks";

export function attachedControllers(run: VmRun) {
  return run.nvme_controllers?.length ? run.nvme_controllers : run.nvme_controller ? [run.nvme_controller] : [];
}

export function attachedDisks(run: VmRun) {
  return run.physical_disks?.length ? run.physical_disks : run.physical_disk ? [run.physical_disk] : [];
}

export function VmNamespaces({ controller }: { controller: VmNvmeController }) {
  return <span className="ss-vm-namespaces">{controller.namespaces.map((ns) => (
    <span key={ns.name}>{ns.name} · {ns.nsid ? "NSID " + ns.nsid + " · " : ""}{formatSize(ns.size)}</span>
  ))}</span>;
}

export const VmStorage = memo(function VmStorage({ run }: { run: VmRun }) {
  return <>
    {run.iso && <p>연결된 ISO · {run.iso}</p>}
    {run.ssd_profile && <p className="ss-vm-disk-summary">
      <Badge tone="accent">SSD 프로파일</Badge> {run.ssd_profile.name} · 버전 <code title={run.ssd_profile.revision}>{run.ssd_profile.revision.slice(0, 12)}</code>
      {" · "}1 GiB 가상 NVMe · 쓰기 미보존
    </p>}
    {attachedControllers(run).map((item) => (
      <details key={item.id} className="ss-vm-disk-summary">
        <summary>
          <Badge tone="warning">NVMe PCIe 직접 연결</Badge> {item.controller} {item.bdf} · {item.model} · {item.serial}
          {" · "}시작 시 네임스페이스 {item.namespaces.length}개
        </summary>
        {item.subsysnqn && <p>{item.subsysnqn} · CNTLID {item.cntlid}</p>}
        <VmNamespaces controller={item} />
        Windows 드라이버와 현재 구성은 게스트에서 확인하세요.
      </details>
    ))}
    {attachedDisks(run).map((disk, index) => (
      <p key={disk.id} className="ss-vm-disk-summary">
        <Badge tone="warning">원본 쓰기</Badge> 연결된 실제 디스크 · {disk.controllers?.length ? <>{disk.controllers.map((c) => c.path).join(", ")} → </> : null}
        <code>{disk.path}</code> · {[describeDisk(disk), formatSize(disk.size)].filter(Boolean).join(" · ")}
        {!!disk.alternate_paths?.length && <> · 함께 잠근 경로 {disk.alternate_paths.map((p) => p.path).join(", ")}</>}
        {" · "}게스트 일련번호 <code>SSD-STUDIO-DATA{index ? `-${index + 1}` : ""}</code>
      </p>
    ))}
  </>;
});
