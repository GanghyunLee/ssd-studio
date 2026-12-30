import { HardDrive } from "lucide-react";
import { useState } from "react";
import type { Terminal, TestDevicesInput } from "../../api";
import { isDisksChanged, useDiskLists } from "../../state/disks";
import { useStudioEvents } from "../../state/events";
import { isEnvironmentChanged, isTestDevicesChanged, useTerminals } from "../../state/terminals";
import { Button } from "../ui/Button";
import { useNotify } from "../ui/Toasts";
import {
  DISKS_CHANGED_MESSAGE,
  ENVIRONMENT_CHANGED_MESSAGE,
  canManageDisks,
  TEST_DEVICES_CHANGED_MESSAGE,
  AllowedDisks,
  testDevicesClearedMessage,
} from "./AllowedDisks";

export function TerminalDiskDock({ dev, activeTerminal, onOpen }: {
  dev: boolean;
  activeTerminal: Terminal | null;
  onOpen: (environment: Terminal["environment"]) => void;
}) {
  const terminals = useTerminals();
  const notify = useNotify();
  const [changingAllowlist, setChangingAllowlist] = useState(false);
  const diskTerminal = !dev && activeTerminal && canManageDisks(activeTerminal) ? activeTerminal : null;
  const showDiskPanel = diskTerminal?.disk_allowlist_enabled || diskTerminal?.host_changed;
  // An uncached SSH inventory starts a remote command, even without an explicit refresh.
  const inventoryId = diskTerminal && !diskTerminal.host_changed
    && (diskTerminal.environment.kind !== "ssh" || diskTerminal.disk_allowlist_enabled)
    ? diskTerminal.environment.id : null;
  const disks = useDiskLists(inventoryId ? [inventoryId] : []);
  const diskList = inventoryId ? disks.listFor(inventoryId) : undefined;
  const inventory = diskList?.inventory;
  const detection = inventory?.error ? inventory.last_good : inventory;

  // The server cleared an allowed disk designation: say
  // why, since the list just empties. The list itself refetches through `terminals_changed`.
  useStudioEvents(["test_devices_cleared"], (event) => {
    if (!event || dev) return;
    const terminalId = typeof event.terminal_id === "string" ? event.terminal_id : null;
    const terminal = terminals.terminals.find((item) => item.id === terminalId);
    notify.info(testDevicesClearedMessage(event.reason, terminal?.title ?? null));
  });

  async function setTestDevices(terminal: Terminal, input: Omit<TestDevicesInput, "version">) {
    try {
      await terminals.setTestDevices(terminal.id, { ...input, version: terminal.test_devices_version });
    } catch (error) {
      if (isTestDevicesChanged(error)) {
        // The list on screen was stale (the server cleared or changed it); it has been refetched.
        notify.info(`'${terminal.title}' 터미널: ${TEST_DEVICES_CHANGED_MESSAGE}`);
      } else if (isDisksChanged(error)) {
        // The machine's disks were queried again since the list on screen was loaded.
        notify.info(`'${terminal.title}' 터미널: ${DISKS_CHANGED_MESSAGE}`);
        disks.reload(terminal.environment.id);
      } else if (isEnvironmentChanged(error)) {
        notify.info(`'${terminal.title}' 터미널: ${ENVIRONMENT_CHANGED_MESSAGE}`);
      } else {
        notify.error("허용 디스크 설정을 바꾸지 못했습니다", error);
      }
      throw error;
    }
  }

  async function toggleAllowlist(terminal: Terminal) {
    setChangingAllowlist(true);
    try {
      await setTestDevices(terminal, {
        devices: terminal.test_devices,
        disk_allowlist_enabled: !terminal.disk_allowlist_enabled,
      });
    } catch {
      // setTestDevices already reported the error. Keep the server-side setting.
    } finally {
      setChangingAllowlist(false);
    }
  }

  if (!diskTerminal) return null;
  return (
    <section className="ss-terminal-dock" data-collapsed={!showDiskPanel || undefined} aria-label="터미널 도크">
      <div className="ss-terminal-dock__header">
        <h2 className="ss-terminal-dock__title">
          <HardDrive size={15} aria-hidden />
          허용 디스크{" "}
          <span className="ss-truncate" title={`${diskTerminal.title}\n${diskTerminal.environment.detail}`}>
            {diskTerminal.title}
          </span>
        </h2>
        {!showDiskPanel && (inventoryId === null || (diskList && !diskList.loading && !detection?.disks.some((disk) => disk.system))) && (
          <span
            className="ss-test-devices__notice ss-test-devices__warning"
            title="‘모두 허용’에서 시스템 디스크 쓰기도 승인 없이 실행될 수 있습니다. 허용 디스크를 켜서 목록을 확인하세요."
          >
            {inventoryId === null ? "SSH 자동 조회 꺼짐" : "시스템 디스크 미확인"}
          </span>
        )}
        {!diskTerminal.host_changed && (
          <label className="ss-dock__switch" title="끄면 ‘모두 허용’에서 시스템 디스크로 확인된 장치 작업만 묻습니다.">
            <input
              type="checkbox"
              role="switch"
              aria-label="허용 디스크 사용"
              checked={diskTerminal.disk_allowlist_enabled}
              disabled={changingAllowlist}
              onChange={() => void toggleAllowlist(diskTerminal)}
            />
            {diskTerminal.disk_allowlist_enabled ? "켜짐" : "꺼짐"}
          </label>
        )}
      </div>
      {showDiskPanel && <div className="ss-terminal-dock__body">
        {diskTerminal.host_changed ? (
          <div className="ss-test-devices" role="status">
            <p>{ENVIRONMENT_CHANGED_MESSAGE}</p>
            <Button size="sm" variant="secondary" onClick={() => void onOpen(diskTerminal.environment)}>
              새 SSH 터미널 열기
            </Button>
          </div>
        ) : <AllowedDisks
          key={diskTerminal.id}
          terminal={diskTerminal}
          disks={diskList}
          onRefreshDisks={() => disks.refresh(diskTerminal.environment.id)}
          onReloadDisks={() => disks.reload(diskTerminal.environment.id, true)}
          onChange={(devices, disksVersion, requireInventory) => setTestDevices(diskTerminal, {
            devices, disks_version: disksVersion, require_disk_inventory: requireInventory,
          })}
        />}
      </div>}
    </section>
  );
}
