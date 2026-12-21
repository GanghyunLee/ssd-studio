import { Download, GitCompareArrows, PanelsTopLeft } from "lucide-react";
import { useEffect, useMemo, useRef, useState, type RefObject } from "react";
import {
  Group,
  Panel,
  Separator,
  useDefaultLayout,
  usePanelRef,
  type PanelImperativeHandle,
} from "react-resizable-panels";
import { useSelection } from "../../state/selection";
import { useUpdates } from "../../state/updates";
import type { PlanViewHost } from "../agent/AgentPlanView";
import { AgentSidebar } from "../agent/AgentSidebar";
import { ReviewTargetProvider } from "../agent/reviewTarget";
import { BrowserPreview } from "../preview/BrowserPreview";
import { ProjectSidebar } from "../projects/ProjectSidebar";
import { WorktreeReview } from "../review/WorktreeReview";
import { SettingsDialog, type SettingsSection } from "../settings/SettingsDialog";
import { TerminalWorkspace } from "../terminal/TerminalWorkspace";
import { Button } from "../ui/Button";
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
  const { activeProject, activeWorkspace } = useSelection();
  const updates = useUpdates();
  const scope = activeProject && activeWorkspace && activeWorkspace.project_id === activeProject.id
    ? JSON.stringify([activeProject.id, activeWorkspace.id])
    : null;
  const reviewScope = activeProject?.is_git ? scope : null;
  const [opened, setOpened] = useState<{ scope: string; view: "review" | "browser" } | null>(null);
  const reviewOpen = opened?.view === "review" && opened.scope === reviewScope;
  const browserOpen = opened?.view === "browser" && opened.scope === scope;
  if (opened && !reviewOpen && !browserOpen) setOpened(null);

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
  const reviewToggle = useRef<HTMLButtonElement>(null);
  const browserToggle = useRef<HTMLButtonElement>(null);
  const planHost = useMemo<PlanViewHost | null>(() => centrePane && ({
    container: centrePane,
    covered: reviewOpen || browserOpen,
    reveal: () => setOpened(null),
    focusAgentToggle: () => agentToggle.current?.focus({ preventScroll: true }),
  }), [centrePane, reviewOpen, browserOpen]);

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

  function closeReview() {
    setOpened(null);
    reviewToggle.current?.focus({ preventScroll: true });
  }

  function closeBrowser() {
    setOpened(null);
    browserToggle.current?.focus({ preventScroll: true });
  }

  return (
    <ReviewTargetProvider onReveal={() => rightRef.current?.expand()}>
      <ShellContext.Provider value={shell}>
        <div className="ss-app">
          <TopBar
            leftCollapsed={collapsed.left}
            rightCollapsed={collapsed.right}
            onToggleLeft={() => toggle(leftRef)}
            onToggleRight={() => toggle(rightRef)}
            agentToggleRef={agentToggle}
            updateAction={updates.update && (
              <Button size="sm" icon={<Download size={14} aria-hidden />} onClick={() => setSettings("about")}>
                v{updates.update.version} 업데이트
              </Button>
            )}
            workspaceAction={scope && <>
              {reviewScope && (
                <Button
                  ref={reviewToggle}
                  className="ss-review-toggle"
                  size="sm"
                  variant={reviewOpen ? "primary" : "secondary"}
                  icon={<GitCompareArrows size={15} aria-hidden />}
                  aria-expanded={reviewOpen}
                  aria-controls={reviewOpen ? "ss-worktree-review" : undefined}
                  onClick={() => reviewOpen ? closeReview() : setOpened({ scope, view: "review" })}
                >
                  변경분
                </Button>
              )}
              <Button
                ref={browserToggle}
                className="ss-preview-toggle"
                size="sm"
                variant={browserOpen ? "primary" : "secondary"}
                icon={<PanelsTopLeft size={15} aria-hidden />}
                aria-label="브라우저 미리보기"
                title="브라우저 미리보기"
                aria-expanded={browserOpen}
                onClick={() => browserOpen ? closeBrowser() : setOpened({ scope, view: "browser" })}
              >
                미리보기
              </Button>
            </>}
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
                <div className="ss-centre-pane" ref={setCentrePane} data-review-open={reviewOpen || undefined}
                  data-preview-open={browserOpen || undefined}>
                  <TerminalWorkspace covered={reviewOpen || browserOpen} />
                  {browserOpen && activeProject && activeWorkspace && (
                    <BrowserPreview
                      key={scope}
                      projectId={activeProject.id}
                      workspaceId={activeWorkspace.id}
                      onClose={closeBrowser}
                    />
                  )}
                  {reviewOpen && activeProject && activeWorkspace && (
                    <WorktreeReview
                      key={reviewScope}
                      project={activeProject}
                      workspace={activeWorkspace}
                      onClose={closeReview}
                    />
                  )}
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
        {settings && <SettingsDialog initialSection={settings} onClose={() => setSettings(null)} updates={updates} />}
      </ShellContext.Provider>
    </ReviewTargetProvider>
  );
}
