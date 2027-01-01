import { Download, ExternalLink, FilePenLine, GitCompareArrows, X } from "lucide-react";
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type RefObject } from "react";
import {
  Group,
  Panel,
  Separator,
  useGroupRef,
  usePanelRef,
  type PanelImperativeHandle,
} from "react-resizable-panels";
import { useBootstrap } from "../../state/catalog";
import { isWorkspaceGone, useProjects } from "../../state/projects";
import { useSelection } from "../../state/selection";
import { useUpdates } from "../../state/updates";
import type { PlanViewHost } from "../agent/AgentPlanView";
import { AgentCompletions } from "../agent/AgentCompletions";
import { AgentSidebar } from "../agent/AgentSidebar";
import { ReviewTargetProvider } from "../agent/reviewTarget";
import { DbWorkspace } from "../db/DbWorkspace";
import { ExcelWorkspace } from "../excel/ExcelWorkspace";
import { WorkspaceFileEditor, type WorkspaceFileTabs } from "../files/WorkspaceFileEditor";
import { WorkspaceFileTree } from "../files/WorkspaceFileTree";
import { useAgentFileDrop } from "../files/fileDrop";
import { GitWorkspace } from "../git/GitWorkspace";
import { EdgeWindowDialog } from "../preview/EdgeWindowDialog";
import { ProjectSidebar } from "../projects/ProjectSidebar";
import { WorktreeReview } from "../review/WorktreeReview";
import { SettingsDialog, type SettingsTarget } from "../settings/SettingsDialog";
import { TerminalWorkspace } from "../terminal/TerminalWorkspace";
import { Button, IconButton } from "../ui/Button";
import { CENTRE_MIN_WIDTH, LEFT_MIN_WIDTH, RIGHT_MIN_WIDTH, SEPARATOR_WIDTHS, defaultColumnWidths } from "./columnLayout";
import { RightSidebar, rightSidebarTabId, type RightSidebarTab } from "./RightSidebar";
import { ShellContext, type ShellActions } from "./shellContext";
import { TopBar, type StudioTab } from "./TopBar";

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
 * Top bar + three resizable, collapsible columns. Each window starts with the default layout.
 */
export function AppShell() {
  const { activeProject, activeWorkspace } = useSelection();
  const { projects, workspaces } = useProjects();
  const updates = useUpdates();
  const [studio, setStudio] = useState<StudioTab>("dev");
  const previousStudio = useRef(studio);
  useLayoutEffect(() => {
    // A newly visible file editor can focus its tab during the same render.
    if (previousStudio.current !== studio) {
      document.getElementById(`ss-studio-tab-${studio}`)?.focus({ preventScroll: true });
      previousStudio.current = studio;
    }
  }, [studio]);
  const dev = studio === "dev";
  const ssd = studio === "ssd";
  const coding = dev || ssd;
  // Remember which shell is mounted while a specialised workspace covers it.
  const [shellStudio, setShellStudio] = useState<"dev" | "ssd">("dev");
  const [edgeDialog, setEdgeDialog] = useState<{ scope: string | null; url: string; fromAgent?: boolean } | null>(null);
  const [edgeSuggestion, setEdgeSuggestion] = useState<{ scope: string; url: string } | null>(null);
  const db = studio === "db";
  const git = studio === "git";
  const [gitHost, setGitHost] = useState<HTMLElement | null>(null);
  const excel = studio === "excel";
  const [dbAgentHost, setDbAgentHost] = useState<HTMLElement | null>(null);
  const [excelAgentHost, setExcelAgentHost] = useState<HTMLElement | null>(null);
  const scope = activeProject && activeWorkspace && activeWorkspace.project_id === activeProject.id
    ? JSON.stringify([activeProject.id, activeWorkspace.id])
    : null;
  const reviewScope = activeProject?.is_git ? scope : null;
  const [opened, setOpened] = useState<{ scope: string; view: "review" | "file" } | null>(null);
  const windows = useBootstrap().host.os.toLowerCase() === "windows";
  const [rightTab, setRightTab] = useState<RightSidebarTab>("agent");
  const fileDrop = useAgentFileDrop(() => setRightTab("agent"));
  const [files, setFiles] = useState<ReadonlyMap<string, WorkspaceFileTabs>>(() => new Map());
  const [fileSaveVersions, setFileSaveVersions] = useState<ReadonlyMap<string, number>>(() => new Map());
  const currentFiles = scope ? files.get(scope) : undefined;
  const reviewOpen = opened?.view === "review" && opened.scope === reviewScope;
  if (edgeDialog && (edgeDialog.scope !== scope || !dev)) setEdgeDialog(null);
  if (edgeSuggestion && edgeSuggestion.scope !== scope) setEdgeSuggestion(null);
  const fileOpen = opened?.view === "file" && opened.scope === scope && currentFiles !== undefined;
  if (opened && !reviewOpen && !fileOpen) setOpened(null);
  const covered = reviewOpen || fileOpen;

  const leftRef = usePanelRef();
  const rightRef = usePanelRef();
  const [columnWidth, setColumnWidth] = useState(() => window.innerWidth);
  const widths = defaultColumnWidths(columnWidth);
  const groupRef = useGroupRef();
  const groupElement = useRef<HTMLDivElement>(null);
  const adjustedLayout = useRef(false);
  useLayoutEffect(() => {
    const element = groupElement.current;
    if (!element) return;
    let previousWidth = 0;
    const applyDefaults = () => {
      const width = element.clientWidth;
      const available = width - SEPARATOR_WIDTHS;
      if (width === previousWidth || available <= 0) return;
      previousWidth = width;
      // Double-click resets to the viewport defaults even after a manual resize.
      setColumnWidth(width);
      if (adjustedLayout.current) return;
      const sides = defaultColumnWidths(width);
      groupRef.current?.setLayout({
        left: 100 * sides.left / available,
        centre: 100 * (available - sides.left - sides.right) / available,
        right: 100 * sides.right / available,
      });
    };
    applyDefaults();
    const observer = new ResizeObserver(applyDefaults);
    observer.observe(element);
    return () => observer.disconnect();
  }, [groupRef]);
  const [collapsed, setCollapsed] = useState<Record<CollapsiblePanel, boolean>>({
    left: false,
    right: false,
  });
  const [settings, setSettings] = useState<SettingsTarget | null>(null);
  const [centrePane, setCentrePane] = useState<HTMLDivElement | null>(null);
  const agentToggle = useRef<HTMLButtonElement>(null);
  const reviewToggle = useRef<HTMLButtonElement>(null);
  const fileToggle = useRef<HTMLButtonElement>(null);
  const planHost = useMemo<PlanViewHost | null>(() => centrePane && ({
    container: centrePane,
    covered,
    reveal: () => setOpened(null),
    focusAgentToggle: () => agentToggle.current?.focus({ preventScroll: true }),
  }), [centrePane, covered]);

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

  useEffect(() => {
    setFiles((previous) => {
      const remaining = [...previous].filter(([, group]) =>
        !isWorkspaceGone(projects, workspaces, group.projectId, group.workspaceId));
      return remaining.length === previous.size ? previous : new Map(remaining);
    });
  }, [projects, workspaces]);

  const shell = useMemo<ShellActions>(
    () => ({
      dev,
      openSettings: (target = "general") => setSettings(target),
      openTerminalLink: dev && windows ? (url) => setEdgeDialog({ scope, url }) : undefined,
    }),
    [dev, windows, scope],
  );

  function closeReview() {
    setOpened(null);
    reviewToggle.current?.focus({ preventScroll: true });
  }

  const clearEdgeSuggestion = useCallback(() => setEdgeSuggestion(null), []);

  function suggestEdgeAddress(url: string) {
    if (!dev || !scope || !windows) return;
    setEdgeSuggestion({ scope, url });
  }

  const openFile = useCallback((path: string) => {
    if (!scope || !activeProject || !activeWorkspace) return;
    setFiles((previous) => {
      const current = previous.get(scope);
      const paths = current?.paths ?? [];
      return new Map(previous).set(scope, {
        projectId: activeProject.id,
        workspaceId: activeWorkspace.id,
        paths: paths.includes(path) ? paths : [...paths, path],
        activePath: path,
      });
    });
    setOpened({ scope, view: "file" });
  }, [scope, activeProject, activeWorkspace]);

  function closeFile(editorScope: string, group: WorkspaceFileTabs, path: string) {
    const index = group.paths.indexOf(path);
    const paths = group.paths.filter((item) => item !== path);
    setFiles((previous) => {
      const next = new Map(previous);
      if (paths.length) {
        const activePath = group.activePath === path ? paths[Math.min(index, paths.length - 1)]! : group.activePath;
        next.set(editorScope, { ...group, paths, activePath });
      } else next.delete(editorScope);
      return next;
    });
    if (editorScope === scope && paths.length === 0) {
      setOpened(null);
      if (collapsed.right) agentToggle.current?.focus({ preventScroll: true });
      else document.getElementById(rightSidebarTabId(rightTab))?.focus({ preventScroll: true });
    }
  }

  function returnToTerminal() {
    setOpened(null);
    fileToggle.current?.focus({ preventScroll: true });
  }

  function selectStudio(next: StudioTab) {
    if (next === "ssd" || next === "dev") setShellStudio(next);
    if (next !== "dev") setEdgeSuggestion(null);
    setStudio(next);
  }

  function revealAgent(studio: "dev" | "ssd") {
    // The conversation heading takes focus instead of the Studio tab for tree navigation.
    previousStudio.current = studio;
    selectStudio(studio);
    setRightTab("agent");
    rightRef.current?.expand();
  }

  return (
    <AgentCompletions reveal={(next) => { selectStudio(next); rightRef.current?.expand(); }}>
    <ReviewTargetProvider onReveal={() => { setRightTab("agent"); rightRef.current?.expand(); }}>
      <ShellContext.Provider value={shell}>
        <div className="ss-app" {...fileDrop}>
          <TopBar
            studio={studio}
            onSelectStudio={selectStudio}
            leftCollapsed={collapsed.left}
            rightCollapsed={collapsed.right}
            rightPanelLabel={git ? "변경 사항" : !coding || rightTab === "agent" ? "에이전트" : "파일"}
            onToggleLeft={() => { adjustedLayout.current = true; toggle(leftRef); }}
            onToggleRight={() => { adjustedLayout.current = true; toggle(rightRef); }}
            agentToggleRef={agentToggle}
            updateAction={updates.update && (
              <Button size="sm" icon={<Download size={14} aria-hidden />} onClick={() => setSettings("about")}>
                v{updates.update.version} 업데이트
              </Button>
            )}
            workspaceAction={coding && <>
              {scope && reviewScope && (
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
              {scope && currentFiles && (
                <Button ref={fileToggle} className="ss-editor-toggle" size="sm" variant={fileOpen ? "primary" : "secondary"}
                  icon={<FilePenLine size={15} aria-hidden />} aria-label="파일 편집기" title="파일 편집기"
                  aria-expanded={fileOpen} onClick={() => fileOpen ? returnToTerminal() : setOpened({ scope, view: "file" })}>
                  편집기
                </Button>
              )}
            </>}
          />
          <div className="ss-columns">
            <Group
              id="ssd-studio-columns"
              className="ss-panel-group"
              orientation="horizontal"
              groupRef={groupRef}
              elementRef={groupElement}
              onLayoutChanged={(_, meta) => {
                if (meta.isUserInteraction) adjustedLayout.current = true;
              }}
            >
              <Panel
                id="left"
                panelRef={leftRef}
                className="ss-column ss-column--left"
                collapsible
                collapsedSize={0}
                defaultSize={widths.left}
                minSize={LEFT_MIN_WIDTH}
                maxSize={480}
                groupResizeBehavior="preserve-pixel-size"
                onResize={track("left", leftRef)}
              >
                <ProjectSidebar hidden={collapsed.left} />
              </Panel>
              <Separator className="ss-separator ss-separator--vertical" />
              <Panel id="centre" className="ss-column ss-column--centre" minSize={CENTRE_MIN_WIDTH}>
                <div id="ss-studio-panel-code" role="tabpanel"
                  aria-labelledby={`ss-studio-tab-${shellStudio}`}
                  className="ss-centre-pane" ref={setCentrePane} hidden={!coding} inert={!coding} data-review-open={reviewOpen || undefined}
                  data-editor-open={fileOpen || undefined}>
                  <TerminalWorkspace dev={shellStudio === "dev"} covered={!coding || covered} />
                  {[...files].map(([editorScope, tabs]) => (
                    <WorkspaceFileEditor key={editorScope} tabs={tabs} visible={coding && fileOpen && editorScope === scope}
                      onSelect={openFile} onClose={(path) => closeFile(editorScope, tabs, path)} onReturn={returnToTerminal}
                      onSaved={() => setFileSaveVersions((previous) =>
                        new Map(previous).set(editorScope, (previous.get(editorScope) ?? 0) + 1))} />
                  ))}
                  {reviewOpen && activeProject && activeWorkspace && (
                    <WorktreeReview
                      key={reviewScope}
                      project={activeProject}
                      workspace={activeWorkspace}
                      onClose={closeReview}
                    />
                  )}
                </div>
                <div id="ss-studio-panel-git" role="tabpanel" aria-labelledby="ss-studio-tab-git"
                  className="ss-centre-pane" hidden={!git} inert={!git}>
                  <GitWorkspace key={scope} active={git} workspace={scope ? activeWorkspace : null}
                    isGit={!!reviewScope} host={gitHost} sidebarCollapsed={collapsed.right}
                    revealSidebar={() => rightRef.current?.expand()} />
                </div>
                <div id="ss-studio-panel-db" role="tabpanel" aria-labelledby="ss-studio-tab-db"
                  className="ss-centre-pane" hidden={!db} inert={!db}>
                  <DbWorkspace workspace={scope ? activeWorkspace : null} active={db}
                    agentHost={dbAgentHost} agentVisible={!collapsed.right} />
                </div>
                <div id="ss-studio-panel-excel" role="tabpanel" aria-labelledby="ss-studio-tab-excel"
                  className="ss-centre-pane" hidden={!excel} inert={!excel}>
                  <ExcelWorkspace workspace={scope ? activeWorkspace : null} active={excel}
                    agentHost={excelAgentHost} agentVisible={!collapsed.right} />
                </div>
              </Panel>
              <Separator className="ss-separator ss-separator--vertical" />
              <Panel
                id="right"
                panelRef={rightRef}
                className="ss-column ss-column--right"
                collapsible
                collapsedSize={0}
                defaultSize={widths.right}
                minSize={RIGHT_MIN_WIDTH}
                maxSize={760}
                groupResizeBehavior="preserve-pixel-size"
                onResize={track("right", rightRef)}
              >
                <div className="ss-studio-sidebar" hidden={!coding} inert={!coding}>
                  {dev && edgeSuggestion && !collapsed.right && (
                    <div className="ss-web-suggestion">
                      <Button size="sm" variant="ghost" icon={<ExternalLink size={14} aria-hidden />}
                        aria-haspopup="dialog" onClick={() => {
                          setEdgeDialog({ ...edgeSuggestion, fromAgent: true });
                          setEdgeSuggestion(null);
                        }}>제안 주소 확인</Button>
                      <IconButton size="sm" label="주소 제안 닫기" icon={<X size={14} aria-hidden />}
                        onClick={clearEdgeSuggestion} />
                    </div>
                  )}
                  <RightSidebar hidden={collapsed.right} dev={dev} tab={rightTab} onSelect={setRightTab}
                    agent={<>
                      <AgentSidebar dev selected={dev} onReveal={() => revealAgent("dev")}
                        onPreview={suggestEdgeAddress} onClearPreview={clearEdgeSuggestion}
                        hidden={!dev || collapsed.right || rightTab !== "agent"} planHost={planHost} />
                      <AgentSidebar selected={ssd} onReveal={() => revealAgent("ssd")} hidden={!ssd || collapsed.right || rightTab !== "agent"}
                        planHost={planHost} />
                    </>}
                    files={<WorkspaceFileTree key={scope} workspace={scope ? activeWorkspace : null}
                      isGit={reviewScope !== null} savedVersion={(scope && fileSaveVersions.get(scope)) || 0}
                      visible={coding && !collapsed.right && rightTab === "files"} selectedPath={currentFiles?.activePath ?? null}
                      onOpen={openFile} />} />
                </div>
                <aside className="ss-git-host" aria-label="Git 변경 사항" ref={setGitHost}
                  hidden={!git || collapsed.right} inert={!git || collapsed.right} />
                <aside className="ss-agent" aria-label="DB 에이전트" ref={setDbAgentHost}
                  hidden={!db || collapsed.right} inert={!db || collapsed.right} />
                <aside className="ss-agent" aria-label="Excel 에이전트" ref={setExcelAgentHost}
                  hidden={!excel || collapsed.right} inert={!excel || collapsed.right} />
              </Panel>
            </Group>
          </div>
        </div>
        {edgeDialog && <EdgeWindowDialog initialUrl={edgeDialog.url} fromAgent={edgeDialog.fromAgent} workspaceId={activeWorkspace?.id}
          onClose={() => setEdgeDialog(null)} />}
        {settings && <SettingsDialog initialTarget={settings} onClose={() => setSettings(null)} updates={updates} />}
      </ShellContext.Provider>
    </ReviewTargetProvider>
    </AgentCompletions>
  );
}
