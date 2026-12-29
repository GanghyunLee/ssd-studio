import { NetworkSettingsPanel } from "@agent-loom/chat-ui";
import { Bot, Cpu, Info, KeyRound, Network, Package, Server, SlidersHorizontal, SquareTerminal, type LucideIcon } from "lucide-react";
import { useId, useRef, useState, type KeyboardEvent } from "react";
import { useBootstrap } from "../../state/catalog";
import { usePreferences } from "../../state/preferences";
import { useStudioDeps } from "../../state/StudioContext";
import type { StudioUpdates } from "../../state/updates";
import { Dialog } from "../ui/Dialog";
import { AboutSettings } from "./AboutSettings";
import { ArtifactsSettings } from "./ArtifactsSettings";
import { CliSettings } from "./CliSettings";
import { EnvironmentsSettings } from "./EnvironmentsSettings";
import { GeneralSettings } from "./GeneralSettings";
import { ModelsSettings } from "./ModelsSettings";
import { ProvidersSettings } from "./ProvidersSettings";
import { SshHostsSettings } from "./SshHostsSettings";

type SettingsSection = "general" | "network" | "ssh" | "environments" | "artifacts" | "providers" | "models" | "cli" | "about";
export type SettingsTarget = SettingsSection | "ssh-add" | { sshHostId: string };

const SECTIONS: { id: SettingsSection; label: string; Icon: LucideIcon }[] = [
  { id: "general", label: "일반", Icon: SlidersHorizontal },
  { id: "network", label: "네트워크", Icon: Network },
  { id: "ssh", label: "SSH 호스트", Icon: KeyRound },
  { id: "environments", label: "실행 환경", Icon: Server },
  { id: "artifacts", label: "실행 파일", Icon: Package },
  { id: "providers", label: "Provider", Icon: Bot },
  { id: "models", label: "모델", Icon: Cpu },
  { id: "cli", label: "sds CLI", Icon: SquareTerminal },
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
  const [networkSaving, setNetworkSaving] = useState(false);
  const { features } = useBootstrap();
  const { fetch } = useStudioDeps();
  const { resolvedTheme } = usePreferences();
  const sections = SECTIONS.filter(({ id }) => id !== "cli" || features.sds_cli);
  const addingSshHost = target === "ssh-add";
  const editingSshHost = typeof target === "object" ? target.sshHostId : undefined;
  const active = typeof target === "object" || addingSshHost ? "ssh" : target;
  const baseId = useId();
  const tabRefs = useRef<Partial<Record<SettingsSection, HTMLButtonElement | null>>>({});
  const initialTabRef = useRef<HTMLButtonElement | null>(null);
  const sshNameRef = useRef<HTMLInputElement | null>(null);

  const tabId = (id: SettingsSection) => `${baseId}-tab-${id}`;
  const panelId = (id: SettingsSection) => `${baseId}-panel-${id}`;

  function select(id: SettingsSection) {
    if (networkSaving) return;
    setTarget(id);
    tabRefs.current[id]?.focus();
  }

  function handleKeyDown(event: KeyboardEvent<HTMLDivElement>) {
    const index = sections.findIndex((section) => section.id === active);
    let next: number | null = null;
    switch (event.key) {
      case "ArrowDown":
        next = (index + 1) % sections.length;
        break;
      case "ArrowUp":
        next = (index - 1 + sections.length) % sections.length;
        break;
      case "Home":
        next = 0;
        break;
      case "End":
        next = sections.length - 1;
        break;
      default:
        return;
    }
    event.preventDefault();
    const section = sections[next];
    if (section) select(section.id);
  }

  return (
    <Dialog
      title="설정"
      onClose={onClose}
      closeDisabled={networkSaving}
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
        {sections.map(({ id, label, Icon }) => (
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
            disabled={networkSaving}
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
        {active === "network" && <NetworkSettingsPanel fetch={fetch} theme={resolvedTheme} restartTarget="앱"
          onSavingChange={setNetworkSaving} />}
        {active === "ssh" && (
          <SshHostsSettings
            initialAddFormFocusRef={addingSshHost ? sshNameRef : undefined}
            initialEditHostId={editingSshHost}
          />
        )}
        {active === "environments" && <EnvironmentsSettings />}
        {active === "artifacts" && <ArtifactsSettings />}
        {active === "providers" && <ProvidersSettings />}
        {active === "models" && <ModelsSettings openProviders={() => select("providers")} />}
        {active === "cli" && features.sds_cli && <CliSettings />}
        {active === "about" && <AboutSettings updates={updates} />}
      </div>
    </Dialog>
  );
}
