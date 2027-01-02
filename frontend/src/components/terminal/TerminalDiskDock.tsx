import { useState } from "react";
import type { Terminal, TestDevicesInput } from "../../api";
import { isDisksChanged, useDiskLists } from "../../state/disks";
import { useBootstrap } from "../../state/catalog";
import { LOCATION_META } from "./environment";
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

export function useTerminalDiskDock({ dev, activeTerminal, onOpen }: {
  dev: boolean;
  activeTerminal: Terminal | null;
  onOpen: (environment: Terminal["environment"]) => void;
}) {
  const terminals = useTerminals();
  const { host } = useBootstrap();
  const notify = useNotify();
  const [changingAllowlist, setChangingAllowlist] = useState(false);
  const diskTerminal = !dev && activeTerminal && canManageDisks(activeTerminal) ? activeTerminal : null;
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

  if (!diskTerminal) {
    return {
      available: false,
      status: <span>허용 디스크 사용 불가</span>,
      body: <p className="ss-test-devices__notice">실행 중인 셸 터미널을 선택하면 허용 디스크를 설정할 수 있습니다.</p>,
    };
  }

  const enabled = diskTerminal.disk_allowlist_enabled;
  const hostChanged = diskTerminal.host_changed;
  const warning = hostChanged ? "SSH 호스트 접속 설정 변경"
    : inventoryId === null ? "SSH 자동 조회 꺼짐"
    : diskList?.failure || inventory?.error ? "디스크 조회 실패"
    : diskList && !diskList.loading && !detection?.disks.some((disk) => disk.system) ? "시스템 디스크 미확인"
    : null;
  const warningDetail = hostChanged ? ENVIRONMENT_CHANGED_MESSAGE : enabled
    ? "허용 디스크 탭에서 디스크 목록을 확인하세요."
    : "‘모두 허용’에서 시스템 디스크 작업이 확인 없이 실행될 수 있습니다. 허용 디스크를 켜서 목록을 확인하세요.";
  const status = (
    <div className="ss-terminal-dock__disk-status">
      <span className="ss-truncate" title={`${diskTerminal.title}\n${diskTerminal.environment.detail}`}>
        {diskTerminal.title}
      </span>
      <span>{enabled ? `허용 디스크 켜짐 · ${diskTerminal.test_devices?.length ?? 0}개` : "허용 디스크 꺼짐"}</span>
      {warning && (
        <span className="ss-test-devices__notice ss-test-devices__warning" title={warningDetail}>
          {warning}
        </span>
      )}
    </div>
  );
  const { environment } = diskTerminal;
  const target = environment.location === "local" ? host.hostname
    : environment.detail || environment.label;
  const body = (
    <div className="ss-test-devices">
      <div className="ss-terminal-disk-target" role="group" aria-label="대상 터미널">
        <span className="ss-muted">{LOCATION_META[environment.location].short}</span>
        <strong>{diskTerminal.title}</strong>
        {target !== diskTerminal.title && <code>{target}</code>}
        {!hostChanged && (
          <label className="ss-dock__switch" title={enabled
            ? "끄면 ‘모두 허용’에서 시스템 디스크로 확인된 장치 작업만 묻습니다."
            : "이 셸에서만 적용됩니다. 새 셸은 꺼진 상태로 시작합니다."}>
            <input
              type="checkbox"
              role="switch"
              checked={enabled}
              disabled={changingAllowlist}
              onChange={() => void toggleAllowlist(diskTerminal)}
            />
            허용 디스크 사용
          </label>
        )}
      </div>
      {hostChanged ? (
        <div className="ss-test-devices__row">
          <p role="status">{ENVIRONMENT_CHANGED_MESSAGE}</p>
          <Button size="sm" variant="secondary" onClick={() => void onOpen(diskTerminal.environment)}>
            새 SSH 터미널 열기
          </Button>
        </div>
      ) : !enabled ? (
        <div className="ss-test-devices__notice">
          <p>‘모두 허용’에서는 시스템 디스크로 확인된 장치에만 추가 승인을 요청합니다. 미확인 장치 작업은 승인 없이 실행될 수 있습니다.</p>
          {!!diskTerminal.test_devices?.length && (
            <p>이 셸에 남은 지정은 다시 켜면 적용됩니다. <code>{diskTerminal.test_devices.join(", ")}</code></p>
          )}
        </div>
      ) : (
        <AllowedDisks
          key={diskTerminal.id}
          terminal={diskTerminal}
          disks={diskList}
          onRefreshDisks={() => disks.refresh(diskTerminal.environment.id)}
          onReloadDisks={() => disks.reload(diskTerminal.environment.id, true)}
          onChange={(devices, disksVersion, requireInventory) => setTestDevices(diskTerminal, {
            devices, disks_version: disksVersion, require_disk_inventory: requireInventory,
          })}
        />
      )}
    </div>
  );
  return { available: true, status, body };
}
