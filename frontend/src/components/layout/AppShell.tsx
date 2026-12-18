import { useMemo, useState, type RefObject } from "react";
import {
  Group,
  Panel,
  Separator,
  useDefaultLayout,
  usePanelRef,
  type PanelImperativeHandle,
} from "react-resizable-panels";
import { AgentSidebar } from "../agent/AgentSidebar";
import { ArtifactsPanel } from "../artifacts/ArtifactsPanel";
import { ProjectSidebar } from "../projects/ProjectSidebar";
import { SettingsDialog, type SettingsSection } from "../settings/SettingsDialog";
import { TerminalWorkspace } from "../terminal/TerminalWorkspace";
import { ShellContext, type ShellActions } from "./shellContext";
import { TopBar } from "./TopBar";

/** Height of the artifacts header; the panel collapses down to it. */
const ARTIFACTS_HEADER_PX = 32;

type CollapsiblePanel = "left" | "right" | "artifacts";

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
  const artifactsRef = usePanelRef();
  const columns = useDefaultLayout({ id: "ssd-studio.layout.columns" });
  const centre = useDefaultLayout({ id: "ssd-studio.layout.centre" });
  const [collapsed, setCollapsed] = useState<Record<CollapsiblePanel, boolean>>({
    left: false,
    right: false,
    artifacts: false,
  });
  const [settings, setSettings] = useState<SettingsSection | null>(null);

  const track = (key: CollapsiblePanel, ref: RefObject<PanelImperativeHandle | null>) => () => {
    const isCollapsed = ref.current?.isCollapsed() ?? false;
    setCollapsed((previous) => (previous[key] === isCollapsed ? previous : { ...previous, [key]: isCollapsed }));
  };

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
              <Group
                id="ssd-studio-centre"
                className="ss-panel-group"
                orientation="vertical"
                defaultLayout={centre.defaultLayout}
                onLayoutChanged={centre.onLayoutChanged}
              >
                <Panel id="terminals" className="ss-centre-pane" minSize={140}>
                  <TerminalWorkspace />
                </Panel>
                <Separator className="ss-separator ss-separator--horizontal" />
                <Panel
                  id="artifacts"
                  panelRef={artifactsRef}
                  className="ss-centre-pane ss-centre-pane--artifacts"
                  collapsible
                  collapsedSize={ARTIFACTS_HEADER_PX}
                  defaultSize="32%"
                  minSize={140}
                  onResize={track("artifacts", artifactsRef)}
                >
                  <ArtifactsPanel
                    collapsed={collapsed.artifacts}
                    onToggleCollapsed={() => toggle(artifactsRef)}
                  />
                </Panel>
              </Group>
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
              <AgentSidebar hidden={collapsed.right} />
            </Panel>
          </Group>
        </div>
      </div>
      {settings && <SettingsDialog initialSection={settings} onClose={() => setSettings(null)} />}
    </ShellContext.Provider>
  );
}
