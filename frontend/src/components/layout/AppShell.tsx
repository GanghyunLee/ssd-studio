import { useEffect, useMemo, useRef, useState, type RefObject } from "react";
import {
  Group,
  Panel,
  Separator,
  useDefaultLayout,
  usePanelRef,
  type PanelImperativeHandle,
} from "react-resizable-panels";
import { AgentSidebar } from "../agent/AgentSidebar";
import type { PlanViewHost } from "../agent/AgentPlanView";
import { ProjectSidebar } from "../projects/ProjectSidebar";
import { SettingsDialog, type SettingsSection } from "../settings/SettingsDialog";
import { TerminalWorkspace } from "../terminal/TerminalWorkspace";
import { ShellContext, type ShellActions } from "./shellContext";
import { TopBar } from "./TopBar";

/**
 * Saved split of the old terminals / artifacts centre column (architecture.md §9.1). No longer
 * read; dropped on start. `useDefaultLayout` stored it under its own prefix.
 */
export const OBSOLETE_LAYOUT_KEYS = [
  "ssd-studio.layout.centre",
  "react-resizable-panels:ssd-studio.layout.centre",
] as const;

type CollapsiblePanel = "left" | "right";

function toggle(ref: RefObject<PanelImperativeHandle | null>): void {
  const panel = ref.current;
  if (!panel) return;
  if (panel.isCollapsed()) panel.expand();
  else panel.collapse();
}

/**
 * Top bar + three resizable, collapsible columns. Sizes and collapsed states are stored in
 * localStorage by `useDefaultLayout` (a collapsed panel is stored at its collapsed size).
 */
export function AppShell() {
  const leftRef = usePanelRef();
  const rightRef = usePanelRef();
  const columns = useDefaultLayout({ id: "ssd-studio.layout.columns" });
  const [collapsed, setCollapsed] = useState<Record<CollapsiblePanel, boolean>>({
    left: false,
    right: false,
  });
  const [settings, setSettings] = useState<SettingsSection | null>(null);
  const [centrePane, setCentrePane] = useState<HTMLDivElement | null>(null);
  const agentToggle = useRef<HTMLButtonElement>(null);
  const planHost = useMemo<PlanViewHost | null>(() => centrePane && ({
    container: centrePane,
    focusAgentToggle: () => agentToggle.current?.focus({ preventScroll: true }),
  }), [centrePane]);

  const track = (key: CollapsiblePanel, ref: RefObject<PanelImperativeHandle | null>) => () => {
    const isCollapsed = ref.current?.isCollapsed() ?? false;
    setCollapsed((previous) => (previous[key] === isCollapsed ? previous : { ...previous, [key]: isCollapsed }));
  };

  useEffect(() => {
    try {
      for (const key of OBSOLETE_LAYOUT_KEYS) window.localStorage.removeItem(key);
    } catch {
      // Storage disabled: nothing to clean up.
    }
  }, []);

  const shell = useMemo<ShellActions>(
    () => ({ openSettings: (section = "general") => setSettings(section) }),
    [],
  );

  return (
    <ShellContext.Provider value={shell}>
      <div className="ss-app">
        <TopBar
          leftCollapsed={collapsed.left}
          rightCollapsed={collapsed.right}
          onToggleLeft={() => toggle(leftRef)}
          onToggleRight={() => toggle(rightRef)}
          agentToggleRef={agentToggle}
        />
        <div className="ss-columns">
          <Group
            id="ssd-studio-columns"
            className="ss-panel-group"
            orientation="horizontal"
            defaultLayout={columns.defaultLayout}
            onLayoutChanged={columns.onLayoutChanged}
          >
            <Panel
              id="left"
              panelRef={leftRef}
              className="ss-column ss-column--left"
              collapsible
              collapsedSize={0}
              defaultSize={264}
              minSize={200}
              maxSize={480}
              groupResizeBehavior="preserve-pixel-size"
              onResize={track("left", leftRef)}
            >
              <ProjectSidebar hidden={collapsed.left} />
            </Panel>
            <Separator className="ss-separator ss-separator--vertical" />
            <Panel id="centre" className="ss-column ss-column--centre" minSize={360}>
              <div className="ss-centre-pane" ref={setCentrePane}>
                <TerminalWorkspace />
              </div>
            </Panel>
            <Separator className="ss-separator ss-separator--vertical" />
            <Panel
              id="right"
              panelRef={rightRef}
              className="ss-column ss-column--right"
              collapsible
              collapsedSize={0}
              defaultSize={392}
              minSize={300}
              maxSize={760}
              groupResizeBehavior="preserve-pixel-size"
              onResize={track("right", rightRef)}
            >
              <AgentSidebar hidden={collapsed.right} planHost={planHost} />
            </Panel>
          </Group>
        </div>
      </div>
      {settings && <SettingsDialog initialSection={settings} onClose={() => setSettings(null)} />}
    </ShellContext.Provider>
  );
}
