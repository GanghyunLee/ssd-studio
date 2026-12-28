import { Plus, TriangleExclamationPoint, X } from "lucide-react";
import { useId, useMemo, useState, type FormEvent } from "react";
import type { Terminal, TestDevicesClearedReason } from "../../api";
import type { DiskList } from "../../state/disks";
import { useShell } from "../layout/shellContext";
import { Button } from "../ui/Button";
import { describeDisk, diskIndex, type DiskIndex } from "./disks";
import { DiskListPanel, DiskWarning, SYSTEM_DISK_WARNING } from "./DiskListPanel";
import { SshDiskQueryDialog } from "./SshDiskQueryDialog";

/** Toast text for `test_devices_cleared` (the server cleared the list, not the user). */
export const TEST_DEVICES_CLEARED_MESSAGES: Record<TestDevicesClearedReason, string> = {
  container_hop: "에이전트가 컨테이너·VM 셸로 들어가 허용 디스크 지정을 해제했습니다",
  remote_hop: "다른 호스트로 접속하는 산출물을 실행해 허용 디스크 지정을 해제했습니다",
  exited: "셸이 종료되어 허용 디스크 지정을 해제했습니다",
  device_changed: "조회한 장치가 바뀌거나 없어져 허용 디스크 지정을 해제했습니다",
  disk_in_use: "다른 PC나 VM과 디스크가 겹치거나 중복 여부를 확인할 수 없어 허용 디스크 지정을 해제했습니다",
  host_changed: "SSH 접속 설정이 바뀌어 허용 디스크 지정을 해제했습니다. 새 터미널을 열어 지정하세요",
};

export function testDevicesClearedMessage(reason: unknown, terminalTitle: string | null): string {
  const text =
    typeof reason === "string" && reason in TEST_DEVICES_CLEARED_MESSAGES
      ? TEST_DEVICES_CLEARED_MESSAGES[reason as TestDevicesClearedReason]
      : "허용 디스크 지정이 해제되었습니다";
  return terminalTitle ? `'${terminalTitle}' 터미널: ${text}` : text;
}

/** Toast text when the designation PUT was made from a stale list (409 `test_devices_changed`). */
export const TEST_DEVICES_CHANGED_MESSAGE =
  "그사이 허용 디스크 설정이 바뀌었습니다. 새로 불러온 목록을 확인하고 다시 저장하세요";

/** Toast text for 409 `environment_changed`: the terminal predates an SSH host connection edit. */
export const ENVIRONMENT_CHANGED_MESSAGE =
  "SSH 호스트 접속 설정이 바뀌었습니다. 새 터미널을 열어 허용 디스크를 지정하세요";

/** Toast text for 409 `disks_changed`: the disk list on screen was queried again since. */
export const DISKS_CHANGED_MESSAGE =
  "그사이 디스크 목록이 바뀌어 반영하지 않았습니다. 새 목록을 확인하고 다시 고르세요";

/** Disk designations apply only to running shell terminals. */
export function canManageDisks(terminal: Terminal): boolean {
  return terminal.vm_id == null && terminal.artifact_id == null && terminal.status === "running";
}

export interface AllowedDisksProps {
  terminal: Terminal;
  /** The disk list of the terminal's environment. */
  disks: DiskList | undefined;
  onRefreshDisks: () => void;
  onReloadDisks: () => void;
  onChange: (devices: string[], disksVersion?: number, requireDiskInventory?: boolean) => Promise<void>;
}

export function AllowedDisks({ terminal, disks, onRefreshDisks, onReloadDisks, onChange }: AllowedDisksProps) {
  const { openSettings } = useShell();
  const [draft, setDraft] = useState("");
  const [busy, setBusy] = useState(false);
  const [sshQueryOpen, setSshQueryOpen] = useState(false);
  const warningId = useId();
  const checkHintId = useId();
  const devices = terminal.test_devices ?? [];
  const requireInventory = terminal.require_disk_inventory;
  const value = draft.trim();
  const duplicate = value !== "" && devices.includes(value);
  const inventory = disks?.inventory ?? null;
  const gitbash = terminal.environment.id === "gitbash";
  const listed = inventory !== null && !inventory.error;
  const listVersion = listed ? inventory.version : undefined;
  // System disks still come from the last successful list when the current one failed.
  const detection = listed ? inventory : (inventory?.last_good ?? null);
  const index = useMemo(() => diskIndex(detection, gitbash), [detection, gitbash]);
  const basicSsh = terminal.environment.kind === "ssh" && !terminal.environment.shared_login;
  const typedSystem = value !== "" && index.system(value).length > 0;

  async function update(next: string[], disksVersion?: number, requireDiskInventory?: boolean): Promise<boolean> {
    setBusy(true);
    try {
      await onChange(next, disksVersion, requireDiskInventory);
      return true;
    } catch {
      return false;
    } finally {
      setBusy(false);
    }
  }

  async function add(event: FormEvent) {
    event.preventDefault();
    if (busy || requireInventory || value === "" || duplicate) return;
    if (await update([...devices, value])) setDraft("");
  }

  return (
    <section className="ss-test-devices" aria-label="허용 디스크 관리">
      <div className="ss-test-devices__row">
        {devices.length > 0 && <span className="ss-test-devices__label">지정된 디스크</span>}
        {devices.length === 0 ? (
          <span className="ss-test-devices__empty">지정한 장치 없음</span>
        ) : (
          <ul className="ss-test-devices__list" aria-label="사용자가 허용한 디스크">
            {devices.map((device) => (
              <li key={device} className="ss-test-devices__chip">
                <DeviceName device={device} index={index} />
                <button
                  type="button"
                  className="ss-test-devices__remove"
                  aria-label={`${device} 지정 해제`}
                  title="지정 해제"
                  disabled={busy}
                  onClick={() => void update(devices.filter((item) => item !== device))}
                >
                  <X size={11} aria-hidden />
                </button>
              </li>
            ))}
          </ul>
        )}
        <label className="ss-dock__switch">
          <input
            type="checkbox"
            role="switch"
            checked={requireInventory}
            disabled={busy}
            aria-describedby={checkHintId}
            onChange={(event) => void update(devices, undefined, event.currentTarget.checked)}
          />
          디스크 목록 확인
        </label>
      </div>
      <p id={checkHintId} className="ss-test-devices__notice">
        {requireInventory
          ? "‘모두 허용’에서도 목록에서 대상을 확인할 수 없거나 조회에 실패하면 승인을 요청합니다."
          : "‘모두 허용’에서 직접 입력한 경로도 허용합니다. 시스템 디스크 여부는 조회 결과로 판단합니다."}
      </p>
      {!requireInventory && (
        <>
          <form className="ss-test-devices__form" onSubmit={(event) => void add(event)}>
            <input
              className="ss-input ss-input--mono ss-test-devices__input"
              value={draft}
              onChange={(event) => setDraft(event.currentTarget.value)}
              aria-label="허용 디스크 경로"
              aria-describedby={typedSystem ? warningId : undefined}
              placeholder="/dev/nvme1n1, \\.\PhysicalDrive2, disk:2"
              title={duplicate ? "이미 지정한 장치입니다" : undefined}
              maxLength={256}
              disabled={busy}
              autoComplete="off"
              spellCheck={false}
            />
            <Button
              type="submit"
              size="sm"
              variant="secondary"
              icon={<Plus size={12} aria-hidden />}
              busy={busy}
              disabled={value === "" || duplicate}
            >
              추가
            </Button>
          </form>
          {typedSystem && <DiskWarning id={warningId}>{SYSTEM_DISK_WARNING}</DiskWarning>}
        </>
      )}
      <DiskListPanel
        list={disks}
        index={index}
        devices={devices}
        locked={busy || Boolean(disks?.refreshing)}
        requireInventory={requireInventory}
        onPick={(path) => void update([...devices, path], listVersion)}
        onRefresh={onRefreshDisks}
        onSshLogin={basicSsh ? () => setSshQueryOpen(true) : undefined}
        onSshSettings={basicSsh ? () => openSettings({ sshHostId: terminal.environment.id.slice("ssh:".length) }) : undefined}
      />
      {sshQueryOpen && (
        <SshDiskQueryDialog target={terminal.environment} onFinished={onReloadDisks} onClose={() => setSshQueryOpen(false)} />
      )}
    </section>
  );
}

/** A designated name, titled with the disk it is in the loaded list; system disks are marked. */
function DeviceName({ device, index }: { device: string; index: DiskIndex }) {
  const system = index.system(device);
  const title =
    system.length > 0
      ? `${device}\n시스템 디스크: ${system.flatMap((disk) => disk.system_reasons).join(", ")}\n${SYSTEM_DISK_WARNING}`
      : [device, ...index.resolve(device).map(describeDisk)].filter(Boolean).join("\n");
  return (
    <>
      {system.length > 0 && (
        <TriangleExclamationPoint size={11} role="img" aria-label="시스템 디스크" className="ss-test-devices__notice-icon" />
      )}
      <code className="ss-test-devices__path" title={title}>
        {device}
      </code>
    </>
  );
}
