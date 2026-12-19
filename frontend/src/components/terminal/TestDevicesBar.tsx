import { HardDrive, Plus, TriangleExclamationPoint, X } from "lucide-react";
import { useState, type FormEvent } from "react";
import type { Terminal, TestDevicesClearedReason } from "../../api";
import { Button } from "../ui/Button";
import { environmentRole, RoleBadge } from "./environment";

/** Toast text for `test_devices_cleared` (the server cleared the list, not the user). */
export const TEST_DEVICES_CLEARED_MESSAGES: Record<TestDevicesClearedReason, string> = {
  container_hop: "에이전트가 컨테이너·VM 셸로 들어가 테스트 SSD 지정을 지웠습니다",
  remote_hop: "에이전트가 다른 호스트로 접속하는 산출물을 실행해 테스트 SSD 지정을 지웠습니다",
  exited: "셸이 종료되어 테스트 SSD 지정을 지웠습니다",
  role_changed: "실행 환경이 개발 PC로 바뀌어 테스트 SSD 지정을 지웠습니다",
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

/**
 * Whether the terminal gets the test-device bar: a shell on a test PC. Artifact terminals run one
 * command, not a shell, and cannot have test devices (409 `not_shell_terminal`).
 */
export function hasTestDeviceBar(terminal: Terminal): boolean {
  return terminal.artifact_id == null && environmentRole(terminal.environment) === "test";
}

export interface TestDevicesBarProps {
  terminal: Terminal;
  /** Replaces the whole list. Rejects on failure (the caller reports it). */
  onChange: (devices: string[]) => Promise<void>;
}

/**
 * Row above a test-PC terminal: its role and the test SSDs the user designated. Only the user
 * designates devices, here; the list is per terminal and the server clears it on reconnect, exit,
 * container hop and role change. Takes a real row, so the xterm below is refitted to what is left.
 */
export function TestDevicesBar({ terminal, onChange }: TestDevicesBarProps) {
  const [draft, setDraft] = useState("");
  const [busy, setBusy] = useState(false);
  const devices = terminal.test_devices ?? [];
  const exited = terminal.status === "exited";
  const locked = exited || busy;
  const value = draft.trim();
  const duplicate = value !== "" && devices.includes(value);

  async function update(next: string[]): Promise<boolean> {
    setBusy(true);
    try {
      await onChange(next);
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
    if (await update([...devices, value])) setDraft("");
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
                <code className="ss-test-devices__path" title={device}>
                  {device}
                </code>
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
        {exited ? (
          <span className="ss-test-devices__locked">종료된 터미널은 지정을 바꿀 수 없습니다</span>
        ) : (
          <form className="ss-test-devices__form" onSubmit={(event) => void add(event)}>
            <input
              className="ss-input ss-input--mono ss-test-devices__input"
              value={draft}
              onChange={(event) => setDraft(event.currentTarget.value)}
              aria-label="테스트 SSD 장치 경로"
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
      <p className="ss-test-devices__notice">
        <TriangleExclamationPoint size={12} aria-hidden className="ss-test-devices__notice-icon" />
        <span>
          '모두 허용' 모드에서는 에이전트가 지정한 장치에 대한 위험 작업(포맷, 덮어쓰기 등)을 묻지 않고 실행할 수
          있습니다. 재접속하거나 새 터미널을 열면 지정이 지워집니다.
        </span>
      </p>
    </section>
  );
}
