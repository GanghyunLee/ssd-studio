import { Bot, Info, KeyRound, Package, Server, SlidersHorizontal, type LucideIcon } from "lucide-react";
import { useId, useRef, useState, type KeyboardEvent } from "react";
import type { StudioUpdates } from "../../state/updates";
import { Dialog } from "../ui/Dialog";
import { AboutSettings } from "./AboutSettings";
import { ArtifactsSettings } from "./ArtifactsSettings";
import { EnvironmentsSettings } from "./EnvironmentsSettings";
import { GeneralSettings } from "./GeneralSettings";
import { ProvidersSettings } from "./ProvidersSettings";
import { SshHostsSettings } from "./SshHostsSettings";

type SettingsSection = "general" | "ssh" | "environments" | "artifacts" | "providers" | "about";
export type SettingsTarget = SettingsSection | "ssh-add";

const SECTIONS: { id: SettingsSection; label: string; Icon: LucideIcon }[] = [
  { id: "general", label: "일반", Icon: SlidersHorizontal },
  { id: "ssh", label: "SSH 호스트", Icon: KeyRound },
  { id: "environments", label: "실행 환경", Icon: Server },
  { id: "artifacts", label: "실행 파일", Icon: Package },
  { id: "providers", label: "Provider", Icon: Bot },
  { id: "about", label: "정보", Icon: Info },
];

export interface SettingsDialogProps {
  initialTarget?: SettingsTarget;
  onClose: () => void;
  updates?: StudioUpdates;
}

/** Settings: a vertical tab list (roving tabindex) and the selected section's panel. */
export function SettingsDialog({ initialTarget = "general", onClose, updates }: SettingsDialogProps) {
  const [target, setTarget] = useState(initialTarget);
  const addingSshHost = target === "ssh-add";
  const active = addingSshHost ? "ssh" : target;
  const baseId = useId();
  const tabRefs = useRef<Partial<Record<SettingsSection, HTMLButtonElement | null>>>({});
  const initialTabRef = useRef<HTMLButtonElement | null>(null);
  const sshNameRef = useRef<HTMLInputElement | null>(null);

  const tabId = (id: SettingsSection) => `${baseId}-tab-${id}`;
  const panelId = (id: SettingsSection) => `${baseId}-panel-${id}`;

  function select(id: SettingsSection) {
    setTarget(id);
    tabRefs.current[id]?.focus();
  }

  function handleKeyDown(event: KeyboardEvent<HTMLDivElement>) {
    const index = SECTIONS.findIndex((section) => section.id === active);
    let next: number | null = null;
    switch (event.key) {
      case "ArrowDown":
        next = (index + 1) % SECTIONS.length;
        break;
      case "ArrowUp":
        next = (index - 1 + SECTIONS.length) % SECTIONS.length;
        break;
      case "Home":
        next = 0;
        break;
      case "End":
        next = SECTIONS.length - 1;
        break;
      default:
        return;
    }
    event.preventDefault();
    const section = SECTIONS[next];
    if (section) select(section.id);
  }

  return (
    <Dialog
      title="설정"
      onClose={onClose}
      size="lg"
      className="ss-settings"
      initialFocusRef={addingSshHost ? sshNameRef : initialTabRef}
    >
      <div
        className="ss-settings__nav"
        role="tablist"
        aria-orientation="vertical"
        aria-label="설정 항목"
        onKeyDown={handleKeyDown}
      >
        {SECTIONS.map(({ id, label, Icon }) => (
          <button
            key={id}
            ref={(element) => {
              tabRefs.current[id] = element;
              if (id === active) initialTabRef.current = element;
            }}
            id={tabId(id)}
            type="button"
            role="tab"
            className="ss-settings__tab"
            aria-selected={active === id}
            aria-controls={panelId(id)}
            tabIndex={active === id ? 0 : -1}
            onClick={() => select(id)}
          >
            <Icon size={15} aria-hidden className="ss-settings__tab-icon" />
            <span className="ss-truncate">{label}</span>
          </button>
        ))}
      </div>
      <div
        className="ss-settings__panel"
        role="tabpanel"
        id={panelId(active)}
        aria-labelledby={tabId(active)}
        tabIndex={0}
      >
        {active === "general" && <GeneralSettings />}
        {active === "ssh" && <SshHostsSettings initialAddFormFocusRef={addingSshHost ? sshNameRef : undefined} />}
        {active === "environments" && <EnvironmentsSettings />}
        {active === "artifacts" && <ArtifactsSettings />}
        {active === "providers" && <ProvidersSettings />}
        {active === "about" && <AboutSettings updates={updates} />}
      </div>
    </Dialog>
  );
}
