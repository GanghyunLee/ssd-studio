import { Cpu, HardDrive, Snowflake } from "lucide-react";
import { useId, useRef, useState, type ReactNode } from "react";
import { useBootstrap } from "../../state/catalog";
import { TabButton, tabDestination } from "../ui/Tabs";
import { useDockResize } from "./DockResize";
import { SsdProfilePanel } from "./SsdProfilePanel";
import { useTerminalDiskDock } from "./TerminalDiskDock";

const tabs = [
  { id: "vm", title: "가상 머신", Icon: Cpu },
  { id: "profiles", title: "SSD 동결건조", Icon: Snowflake },
  { id: "disks", title: "허용 디스크", Icon: HardDrive },
] as const;
type Panel = typeof tabs[number]["id"];

export function useTerminalDock(
  props: Parameters<typeof useTerminalDiskDock>[0],
  detail: boolean,
  leaveDetail: () => void,
) {
  const id = useId();
  const { features } = useBootstrap();
  const availableTabs = features.vm ? tabs : features.freeze_dry ? tabs.slice(1) : tabs.slice(2);
  const multiple = availableTabs.length > 1;
  const body = useRef<HTMLDivElement>(null);
  const buttons = useRef<Partial<Record<Panel, HTMLButtonElement | null>>>({});
  const disks = useTerminalDiskDock(props);
  const terminal = props.activeTerminal;
  const resize = useDockResize(!multiple && !!(terminal?.disk_allowlist_enabled || terminal?.host_changed));
  const [panel, setSelected] = useState<Panel>(availableTabs[0]!.id);
  const [create, setCreate] = useState(false);
  const expanded = !detail && !resize.collapsed;
  const visible = !props.dev && (multiple || disks.available);

  function show(next: Panel, requestCreate = false) {
    if (body.current) body.current.scrollTop = 0;
    if (detail) leaveDetail();
    setSelected(next);
    setCreate(requestCreate);
    if (resize.collapsed) resize.expand();
    buttons.current[next]?.focus();
  }

  function render(vmContent: ReactNode) {
    if (!visible) return null;
    return (
      <section className="ss-terminal-dock" aria-label="터미널 도크"
        data-detail={detail || undefined} style={detail ? undefined : resize.style}>
        {!detail && resize.handle}
        <div className="ss-terminal-dock__header">
          <div className="ss-terminal-dock__main">
            {multiple ? (
              <div className="ss-terminal-dock__tabs" role="tablist" aria-label="하단 패널">
                {availableTabs.map(({ id: key, title, Icon }, index) => (
                  <TabButton key={key} id={id + key} className="ss-terminal-dock__tab"
                    ref={node => { buttons.current[key] = node; }}
                    selected={expanded && panel === key} tabIndex={panel === key ? 0 : -1}
                    aria-controls={expanded && panel === key ? id : undefined}
                    onClick={() => show(key)}
                    onKeyDown={event => {
                      const next = tabDestination(event, availableTabs, index);
                      if (next) show(next.id);
                    }}>
                    <Icon size={14} aria-hidden />{title}
                  </TabButton>
                ))}
              </div>
            ) : (
              <button type="button" className="ss-terminal-dock__tab" aria-expanded={expanded}
                onClick={() => show("disks")}><HardDrive size={14} aria-hidden />허용 디스크</button>
            )}
            {!detail && disks.status}
          </div>
          {!detail && resize.buttons}
        </div>
        {/* The same VM component owns the selected host and pending operations in both views. */}
        <div ref={body} className="ss-terminal-dock__body" hidden={!detail && !expanded}
          id={id} role={multiple && expanded ? "tabpanel" : undefined}
          aria-labelledby={multiple && expanded ? id + panel : undefined}>
          {vmContent}
          {expanded && panel === "profiles" && <SsdProfilePanel />}
          {expanded && panel === "disks" && disks.body}
        </div>
      </section>
    );
  }

  return {
    render,
    openVm: (requestCreate = false) => show("vm", requestCreate),
    vmActive: detail || (expanded && panel === "vm"),
    createRequested: !detail && create,
    onCreatedDialog: () => setCreate(false),
    maximized: visible && !detail && resize.maximized,
    revealTerminal: () => { if (!props.dev) resize.revealTerminal(); },
  };
}
