import { HardDrive, List, Plus, TriangleExclamationPoint, X } from "lucide-react";
import { useId, useMemo, useRef, useState, type FormEvent } from "react";
import type { Terminal, TestDevicesClearedReason } from "../../api";
import type { DiskList } from "../../state/disks";
import { Button } from "../ui/Button";
import { Spinner } from "../ui/Spinner";
import { describeDisk, diskIndex, type DiskIndex } from "./disks";
import { DiskListPanel, diskListFailure, DiskWarning, SYSTEM_DISK_WARNING } from "./DiskListPanel";
import { SshDiskQueryDialog } from "./SshDiskQueryDialog";
import { environmentRole, RoleBadge } from "./environment";

/** Toast text for `test_devices_cleared` (the server cleared the list, not the user). */
export const TEST_DEVICES_CLEARED_MESSAGES: Record<TestDevicesClearedReason, string> = {
  container_hop: "에이전트가 컨테이너·VM 셸로 들어가 테스트 SSD 지정을 지웠습니다",
  remote_hop: "에이전트가 다른 호스트로 접속하는 산출물을 실행해 테스트 SSD 지정을 지웠습니다",
  exited: "셸이 종료되어 테스트 SSD 지정을 지웠습니다",
  role_changed: "실행 환경이 개발 PC로 바뀌어 테스트 SSD 지정을 지웠습니다",
  device_changed: "디스크 목록을 다시 조회했더니 지정한 장치가 없어졌거나 바뀌어 테스트 SSD 지정을 지웠습니다",
  host_changed: "SSH 호스트 접속 설정이 바뀌어 테스트 SSD 지정을 지웠습니다. 새 터미널을 열어 지정하세요",
};

export function testDevicesClearedMessage(reason: unknown, terminalTitle: string | null): string {
  const text =
    typeof reason === "string" && reason in TEST_DEVICES_CLEARED_MESSAGES
      ? TEST_DEVICES_CLEARED_MESSAGES[reason as TestDevicesClearedReason]
      : "테스트 SSD 지정이 지워졌습니다";
  return terminalTitle ? `'${terminalTitle}' 터미널: ${text}` : text;
}

/** Toast text when the designation PUT was made from a stale list (409 `test_devices_changed`). */
export const TEST_DEVICES_CHANGED_MESSAGE =
  "그사이 테스트 SSD 지정이 바뀌어 반영하지 않았습니다. 새로 불러온 목록을 확인하고 다시 지정하세요";

/** Toast text for 409 `environment_changed`: the terminal predates an SSH host connection edit. */
export const ENVIRONMENT_CHANGED_MESSAGE =
  "SSH 호스트 접속 설정을 바꾸기 전에 연 터미널이라 테스트 SSD를 지정할 수 없습니다. 새 터미널을 열어 지정하세요";

/** Toast text for 409 `disks_changed`: the disk list on screen was queried again since. */
export const DISKS_CHANGED_MESSAGE =
  "그사이 디스크 목록이 바뀌어 반영하지 않았습니다. 새 목록을 확인하고 다시 고르세요";

/**
 * Whether the terminal gets the test-device bar: a shell on a test PC. Artifact terminals run one
 * command, not a shell, and cannot have test devices (409 `not_shell_terminal`).
 */
export function hasTestDeviceBar(terminal: Terminal): boolean {
  return terminal.artifact_id == null && environmentRole(terminal.environment) === "test";
}

export interface TestDevicesBarProps {
  terminal: Terminal;
  /** The disk list of the terminal's environment. */
  disks: DiskList | undefined;
  onRefreshDisks: () => void;
  onReloadDisks?: () => void;
  /**
   * Replaces the whole list. Adding sends `disksVersion`, that of the disk list on screen if it
   * has no `error`; removing never does. Rejects on failure (the caller reports it).
   */
  onChange: (devices: string[], disksVersion: number | undefined) => Promise<void>;
}

/**
 * Row above a test-PC terminal: its role and the test SSDs the user designated. Only the user
 * designates devices, here; the list is per terminal and the server clears it on reconnect, exit,
 * container hop, role change, SSH host connection edits and when a disk list query finds a
 * designated device gone or changed.
 * Takes a real row, so the xterm below is refitted to what is left; the disk list floats over it.
 */
export function TestDevicesBar({ terminal, disks, onRefreshDisks, onReloadDisks, onChange }: TestDevicesBarProps) {
  const [draft, setDraft] = useState("");
  const [busy, setBusy] = useState(false);
  const [open, setOpen] = useState(false);
  const [sshQueryOpen, setSshQueryOpen] = useState(false);
  const toggleRef = useRef<HTMLButtonElement>(null);
  const panelId = useId();
  const warningId = useId();
  const devices = terminal.test_devices ?? [];
  const exited = terminal.status === "exited";
  const locked = exited || busy;
  const value = draft.trim();
  const duplicate = value !== "" && devices.includes(value);
  const inventory = disks?.inventory ?? null;
  const gitbash = terminal.environment.id === "gitbash";
  const listed = inventory !== null && !inventory.error;
  const listVersion = listed ? inventory.version : undefined;
  // System disks still come from the last successful list when the current one failed.
  const detection = listed ? inventory : (inventory?.last_good ?? null);
  const index = useMemo(() => diskIndex(detection, gitbash), [detection, gitbash]);
  const ssh = terminal.environment.kind === "ssh";
  const failure = diskListFailure(disks, ssh);
  const typedSystem = value !== "" && index.system(value).length > 0;

  async function update(next: string[], disksVersion?: number): Promise<boolean> {
    setBusy(true);
    try {
      await onChange(next, disksVersion);
      return true;
    } catch {
      return false;
    } finally {
      setBusy(false);
    }
  }

  async function add(event: FormEvent) {
    event.preventDefault();
    if (locked || value === "" || duplicate) return;
    if (await update([...devices, value], listVersion)) setDraft("");
  }

  return (
    <section className="ss-test-devices" aria-label="테스트 SSD">
      <div className="ss-test-devices__row">
        <RoleBadge role="test" />
        <span className="ss-test-devices__label">
          <HardDrive size={13} aria-hidden />
          테스트 SSD
        </span>
        {devices.length === 0 ? (
          <span className="ss-test-devices__empty">지정한 장치 없음</span>
        ) : (
          <ul className="ss-test-devices__list" aria-label="지정한 테스트 SSD">
            {devices.map((device) => (
              <li key={device} className="ss-test-devices__chip">
                <DeviceName device={device} index={index} />
                <button
                  type="button"
                  className="ss-test-devices__remove"
                  aria-label={`${device} 지정 해제`}
                  title="지정 해제"
                  disabled={locked}
                  onClick={() => void update(devices.filter((item) => item !== device))}
                >
                  <X size={11} aria-hidden />
                </button>
              </li>
            ))}
          </ul>
        )}
        {!exited && (
          <Button
            ref={toggleRef}
            size="sm"
            variant="ghost"
            className="ss-test-devices__end"
            icon={disks?.loading && !inventory ? <Spinner size={12} /> : <List size={12} aria-hidden />}
            aria-expanded={open}
            aria-controls={open ? panelId : undefined}
            title={failure ?? "디스크 목록에서 고르기"}
            onClick={() => setOpen((shown) => !shown)}
          >
            목록
          </Button>
        )}
        {open && !exited && (
          <DiskListPanel
            id={panelId}
            list={disks}
            index={index}
            devices={devices}
            locked={locked}
            onPick={(path) => void update([...devices, path], listVersion)}
            onRefresh={onRefreshDisks}
            onSshLogin={ssh ? () => setSshQueryOpen(true) : undefined}
            onClose={() => {
              setOpen(false);
              toggleRef.current?.focus();
            }}
          />
        )}
        {sshQueryOpen && (
          <SshDiskQueryDialog
            terminal={terminal}
            onFinished={() => onReloadDisks?.()}
            onClose={() => setSshQueryOpen(false)}
          />
        )}
        {exited ? (
          <span className="ss-test-devices__locked">종료된 터미널은 지정을 바꿀 수 없습니다</span>
        ) : (
          <form className="ss-test-devices__form" onSubmit={(event) => void add(event)}>
            <input
              className="ss-input ss-input--mono ss-test-devices__input"
              value={draft}
              onChange={(event) => setDraft(event.currentTarget.value)}
              aria-label="테스트 SSD 장치 경로"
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
        )}
      </div>
      {typedSystem && !exited && <DiskWarning id={warningId}>{SYSTEM_DISK_WARNING}</DiskWarning>}
      <p className="ss-test-devices__notice">
        <TriangleExclamationPoint size={12} aria-hidden className="ss-test-devices__notice-icon" />
        <span>
          '모두 허용' 모드에서는 에이전트가 지정한 장치에 대한 위험 작업(포맷, 덮어쓰기 등)을 묻지 않고 실행할 수
          있습니다. 재접속하거나 새 터미널을 열면 지정이 지워집니다.
          {detection
            ? " 디스크 목록에서 시스템 디스크로 확인된 장치는 지정해도 묻습니다."
            : failure && " 디스크 목록을 확인할 수 없어 시스템 디스크 여부는 판별할 수 없습니다."}
        </span>
      </p>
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
