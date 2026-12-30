import { SquareTerminal } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { Artifact, ArtifactDeployInput, Environment, Terminal } from "../../api";
import type { TerminalConnectionState } from "../../api/terminalSocket";
import { useArtifacts } from "../../state/artifacts";
import { useBootstrap, useEnvironments } from "../../state/catalog";
import { usePreferences } from "../../state/preferences";
import { useProjects } from "../../state/projects";
import { useSelection, type VmTab } from "../../state/selection";
import { useTerminals } from "../../state/terminals";
import { useShell } from "../layout/shellContext";
import { DeploymentDetails, DeploymentSummary } from "../artifacts/DeployArtifactDialog";
import { TerminalResult } from "./TerminalResult";
import { ConfirmDialog } from "../ui/Dialog";
import { EmptyState, InlineError } from "../ui/Feedback";
import { LoadingBlock } from "../ui/Spinner";
import { useNotify } from "../ui/Toasts";
import { VmDock } from "./VmDock";
import { AgentBannerSlot } from "./AgentControlBanner";
import { LOCATION_META } from "./environment";
import { NewTerminalMenu } from "./NewTerminalMenu";
import { PcEmpty, PcList, PcOpenButton } from "./PcList";
import { TerminalTabs, terminalPanelId, terminalTabId } from "./TerminalTabs";
import { canManageDisks } from "./AllowedDisks";
import { TerminalDiskDock } from "./TerminalDiskDock";
import { TerminalView } from "./TerminalView";

function useTabFlags(terminals: Terminal[]) {
  const [ids, setIds] = useState<ReadonlySet<string>>(() => new Set());
  const update = useCallback((id: string, on: boolean) => {
    setIds(previous => {
      if (previous.has(id) === on) return previous;
      const next = new Set(previous);
      if (on) next.add(id);
      else next.delete(id);
      return next;
    });
  }, []);

  useEffect(() => {
    setIds(previous => {
      if (!previous.size) return previous;
      const remaining = new Set<string>();
      for (const { id } of terminals) if (previous.has(id)) remaining.add(id);
      return remaining.size === previous.size ? previous : remaining;
    });
  }, [terminals]);
  return [ids, update] as const;
}

interface WslOpening {
  workspaceId: string | undefined;
  id: string;
  label: string;
}

/**
 * Centre column: tab strip + one xterm per session. Every session of the server stays mounted
 * (hidden when not shown), so scrollback, state and background activity survive switching tabs
 * and workspaces.
 */
export function TerminalWorkspace({ covered = false, dev = false }: { covered?: boolean; dev?: boolean } = {}) {
  const terminals = useTerminals();
  const { features } = useBootstrap();
  const [vmTabs, setVmTabs] = useState<VmTab[]>([]);
  const {
    activeProject, activeWorkspace, visibleTerminals, activeTerminal, selectTerminal,
    terminalView: view, setTerminalView: setView, selectedPc,
  } = useSelection(dev);
  const pcView = view === "pc";
  const tabs = dev ? visibleTerminals : selectedPc?.terminals ?? [];
  const [openingSelected, setOpeningSelected] = useState(false);
  const vmOpen = !pcView && view !== "terminal";
  const vmTab = typeof view === "object" ? view : undefined;
  const { workspaces } = useProjects();
  const artifacts = useArtifacts();
  const artifactNames = useMemo(
    () => new Map((artifacts.data ?? []).map((artifact) => [artifact.id, artifact.name])),
    [artifacts.data],
  );
  const { resolvedTheme, terminalFontSize } = usePreferences();
  const notify = useNotify();
  const [unread, setUnread] = useTabFlags(terminals.terminals);
  const [reconnecting, setReconnecting] = useTabFlags(terminals.terminals);
  // Addressed to one terminal, so a view that merely becomes visible (arrow keys in the tab strip)
  // never sees its request number change and never takes focus.
  const [focusRequest, setFocusRequest] = useState<{ terminalId: string; seq: number } | null>(null);
  const requestFocus = useCallback((terminalId: string) => {
    setFocusRequest((previous) => ({ terminalId, seq: (previous?.seq ?? 0) + 1 }));
  }, []);
  const [closing, setClosing] = useState<Terminal | null>(null);
  // The menu unmounts on selection. Keep one guard for all ways of opening the same distro.
  const openingsRef = useRef<WslOpening[]>([]);
  const [openings, setOpenings] = useState<WslOpening[]>([]);
  const openingWsl = new Map(openings
    .filter((item) => item.workspaceId === activeWorkspace?.id)
    .map(({ id, label }) => [id, label]));
  // Artifact tabs with an in-flight rerun request.
  const [rerunning, setRerunning] = useState<ReadonlySet<string>>(() => new Set());
  const rerunningRef = useRef(new Set<string>());
  const lastSize = useRef<{ cols: number; rows: number } | null>(null);
  const activeId = activeTerminal?.id ?? null;
  const activeIdRef = useRef(activeId);
  const pcId = pcView ? selectedPc?.id : undefined;
  const currentView = useRef({ view, pcId, workspaceId: activeWorkspace?.id });
  // The latest list, for steps that run after an await.
  const terminalsRef = useRef(terminals.terminals);
  useEffect(() => {
    activeIdRef.current = activeId;
    currentView.current = { view, pcId, workspaceId: activeWorkspace?.id };
    terminalsRef.current = terminals.terminals;
  });

  useEffect(() => {
    if (activeId) setUnread(activeId, false);
  }, [activeId, setUnread]);

  const markOutput = useCallback((id: string) => {
    if (id !== activeIdRef.current) setUnread(id, true);
  }, [setUnread]);

  const updateConnection = useCallback((id: string, state: TerminalConnectionState) => {
    setReconnecting(id, state === "reconnecting");
  }, [setReconnecting]);

  const rememberSize = useCallback((cols: number, rows: number) => {
    lastSize.current = { cols, rows };
  }, []);

  const select = useCallback(
    (terminal: Terminal, focusTerminal: boolean) => {
      selectTerminal(terminal);
      if (focusTerminal) requestFocus(terminal.id);
    },
    [selectTerminal, requestFocus],
  );

  async function openTerminal(environment: Pick<Environment, "id" | "label" | "location">, openssh = false) {
    const workspaceId = activeWorkspace?.id;
    const opening = environment.location === "wsl" ? { workspaceId, id: environment.id, label: environment.label } : null;
    if (opening) {
      if (openingsRef.current.some((item) => item.workspaceId === workspaceId && item.id === opening.id)) return;
      openingsRef.current = [...openingsRef.current, opening];
      setOpenings(openingsRef.current);
    }
    try {
      const terminal = await terminals.create({
        environment_id: environment.id,
        ...(openssh && { openssh: true }),
        ...(activeWorkspace ? { workspace_id: activeWorkspace.id } : {}),
        // The server does not derive the start directory from workspace_id. It converts this
        // Windows path for WSL / Git Bash; SSH shells start in the remote home instead.
        ...(activeWorkspace && environment.location !== "remote" ? { cwd: activeWorkspace.path } : {}),
        ...(lastSize.current ?? {}),
      });
      // A slow boot should not pull the user away from a different workspace, view or tab.
      if (currentView.current.workspaceId !== workspaceId || currentView.current.view !== view ||
        currentView.current.pcId !== pcId || (activeIdRef.current !== activeId && activeIdRef.current !== terminal.id)) return;
      select(terminal, true);
    } catch (error) {
      notify.error(`${environment.label} 터미널을 열지 못했습니다`, error);
    } finally {
      if (opening) {
        openingsRef.current = openingsRef.current.filter((item) => item !== opening);
        setOpenings(openingsRef.current);
      }
    }
  }

  async function openSelected(hosts: Environment[]) {
    if (openingSelected) return;
    setOpeningSelected(true);
    try {
      await Promise.all(hosts.map(async (host) => {
        try {
          await terminals.create({
            environment_id: host.id,
            connection_version: host.connection_version ?? undefined,
            workspace_id: activeWorkspace?.id,
            ...(lastSize.current ?? {}),
          });
        } catch (error) {
          notify.error(`${host.label} (${host.detail}) 터미널을 열지 못했습니다`, error);
        }
      }));
    } finally {
      setOpeningSelected(false);
    }
  }

  function openSshForVm(target: VmTab["target"]) {
    const terminal = visibleTerminals.find((item) => item.environment.id === target.id
      && item.environment.shared_login && canManageDisks(item) && !item.host_changed);
    if (terminal) select(terminal, true);
    else void openTerminal({ id: target.id, label: target.label, location: "remote" });
  }

  function openVm(tab: VmTab) {
    setVmTabs((tabs) => tabs.some((item) => item.id === tab.id)
      ? tabs.map((item) => item.id === tab.id ? tab : item)
      : [...tabs, tab]);
    setView(tab);
    requestAnimationFrame(() => document.getElementById(terminalTabId(tab.id))?.focus());
  }

  function closeVm(id: string) {
    const index = vmTabs.findIndex((item) => item.id === id);
    setVmTabs(vmTabs.filter((item) => item.id !== id));
    if (vmTab?.id !== id) return;
    const next = vmTabs[index + 1] ?? vmTabs[index - 1];
    setView(next ?? "manager");
    if (next) document.getElementById(terminalTabId(next.id))?.focus();
    else document.querySelector<HTMLButtonElement>(".ss-tabs__vm")?.focus();
  }

  async function openVmConsole(environmentId: string, vmId: string, version?: string | null) {
    const terminal = await terminals.openVmConsole(environmentId, vmId, activeWorkspace?.id, version);
    select(terminal, true);
  }

  /** Runs an artifact in a new artifact terminal and shows its tab. Resolves whether it started. */
  async function runArtifact(projectId: string, artifactId: string, workspaceId: string | null): Promise<boolean> {
    try {
      const terminal = await terminals.runArtifact(projectId, artifactId, {
        ...(workspaceId ? { workspace_id: workspaceId } : {}),
        ...(lastSize.current ?? {}),
      });
      select(terminal, true);
      return true;
    } catch (error) {
      notify.error("실행 파일을 실행하지 못했습니다", error);
      return false;
    }
  }

  /** From the "+" menu: in the active workspace when it belongs to the artifact's project. */
  function runFromMenu(artifact: Artifact) {
    const workspaceId = activeWorkspace?.project_id === artifact.project_id ? activeWorkspace.id : null;
    void runArtifact(artifact.project_id, artifact.id, workspaceId);
  }

  async function deployFromMenu(artifact: Artifact, input: ArtifactDeployInput) {
    const result = await terminals.deployArtifact(artifact.project_id, artifact.id, {
      ...input,
      ...(lastSize.current ?? {}),
    });
    if (result.terminal) select(result.terminal, true);
    return result;
  }

  async function rerun(terminal: Terminal) {
    const artifactId = terminal.artifact_id;
    if (!artifactId || rerunningRef.current.has(terminal.id)) return;
    const busy = (on: boolean) => {
      if (on) rerunningRef.current.add(terminal.id);
      else rerunningRef.current.delete(terminal.id);
      setRerunning(new Set(rerunningRef.current));
    };
    busy(true);
    try {
      if (terminal.artifact_rerun === "same_tab") {
        await terminals.rerunTerminalArtifact(terminal.id);
        if (activeIdRef.current === terminal.id) requestFocus(terminal.id);
      } else {
        await replaceExitedArtifact(terminal, artifactId);
      }
    } catch (error) {
      notify.error("실행 파일을 실행하지 못했습니다", error);
    } finally {
      busy(false);
    }
  }

  async function replaceExitedArtifact(terminal: Terminal, artifactId: string) {
    const workspaceId = terminal.workspace_id ?? null;
    const projectId =
      (workspaceId &&
        Object.keys(workspaces).find((id) => workspaces[id]?.data?.some((workspace) => workspace.id === workspaceId))) ||
      (activeProject && artifactNames.has(artifactId) ? activeProject.id : null);
    if (!projectId) {
      notify.error("실행 파일을 실행하지 못했습니다", new Error("이 터미널의 프로젝트를 찾을 수 없습니다."));
      return;
    }
    if (!(await runArtifact(projectId, artifactId, workspaceId))) return;
    const previous = terminalsRef.current.find((item) => item.id === terminal.id);
    if (previous?.status === "exited") await close(previous);
  }

  async function rename(terminalId: string, title: string) {
    try {
      await terminals.rename(terminalId, title);
    } catch (error) {
      notify.error("터미널 이름을 바꾸지 못했습니다", error);
    }
  }

  function requestClose(terminal: Terminal) {
    if (terminal.vm_id == null && terminal.status === "running" && !terminal.artifact_ready) setClosing(terminal);
    else void close(terminal);
  }

  async function close(terminal: Terminal) {
    try {
      await terminals.close(terminal.id);
    } catch (error) {
      notify.error(`'${terminal.title}' 터미널을 닫지 못했습니다`, error);
    }
  }

  async function takeover(terminal: Terminal, interrupt: boolean) {
    try {
      await terminals.takeover(terminal.id, interrupt);
      requestFocus(terminal.id);
    } catch (error) {
      notify.error("제어권을 가져오지 못했습니다", error);
    }
  }

  return (
    <section className="ss-terminals" data-pc={pcView || undefined}
      aria-label="터미널" aria-hidden={covered || undefined} inert={covered || undefined}>
      <TerminalTabs
        dev={dev}
        terminals={tabs}
        activeId={vmTab?.id ?? activeId}
        unread={unread}
        reconnecting={reconnecting}
        onSelect={(id, focus) => {
          const tab = vmTabs.find((item) => item.id === id);
          if (tab) setView(tab);
          else {
            const terminal = tabs.find((item) => item.id === id);
            if (terminal) select(terminal, focus);
          }
        }}
        vmTabs={dev ? [] : vmTabs}
        onCloseVm={closeVm}
        vmOpen={vmOpen && !vmTab}
        onToggleVm={!dev && features.vm ? () => setView(vmOpen && !vmTab ? "pc" : "manager") : undefined}
        onRename={rename}
        onClose={requestClose}
        artifactName={(artifactId) => artifactNames.get(artifactId)}
        newTerminal={<>
          {pcView && selectedPc?.host && selectedPc.registered && tabs.length > 0 &&
            <PcOpenButton key={selectedPc.id} host={selectedPc.host} onOpen={openTerminal} compact />}
          <NewTerminalMenu
            dev={dev}
            openingWsl={openingWsl}
            onVm={!dev && features.vm ? (create) => setView(create ? "create" : "manager") : undefined}
            onOpen={(environment) => void openTerminal(environment)}
            onRunArtifact={runFromMenu}
            onDeployArtifact={deployFromMenu}
          />
        </>}
      />
      {pcView && <PcList onOpenSelected={openSelected} busy={openingSelected} unread={unread} />}
      <div className="ss-terminal-stack" hidden={vmOpen}>
        {terminals.terminals.map((terminal) => {
          const shown = terminal.id === activeId;
          const exited = terminal.status === "exited";
          const guestSerial = terminal.vm_id != null;
          const showResult = exited || (!guestSerial && terminal.artifact_run != null);
          return (
            <div
              key={terminal.id}
              id={terminalPanelId(terminal.id)}
              className="ss-terminal-layer"
              role="tabpanel"
              aria-labelledby={terminalTabId(terminal.id)}
              data-shown={shown || undefined}
              data-agent={terminal.controller === "agent" || undefined}
              aria-hidden={!shown || undefined}
            >
              {/* Banner and exit bar take their own rows, so no terminal line is hidden under them. */}
              <AgentBannerSlot terminal={terminal} shown={shown} onTakeover={(interrupt) => takeover(terminal, interrupt)} />
              {shown && !guestSerial && terminal.deployment && (
                <details className="ss-terminal-deployment">
                  <summary><DeploymentSummary deployment={terminal.deployment} /></summary>
                  <DeploymentDetails deployment={terminal.deployment} />
                </details>
              )}
              <div className="ss-terminal-layer__view">
                <TerminalView
                  terminal={terminal}
                  active={shown}
                  focusRequest={focusRequest?.terminalId === terminal.id ? focusRequest.seq : 0}
                  fontSize={terminalFontSize}
                  theme={resolvedTheme}
                  onState={terminals.applyState}
                  onOutput={markOutput}
                  onConnectionChange={updateConnection}
                  onSize={rememberSize}
                />
              </div>
              <div className="ss-exited-slot" data-open={showResult || undefined}>
                {shown && showResult && (
                  <TerminalResult
                    terminal={terminal}
                    reopening={openingWsl.has(terminal.environment.id)}
                    onReopen={() => void openTerminal(terminal.environment)}
                    onOpenSsh={terminal.environment.shared_login ? () => void openTerminal(terminal.environment, true) : undefined}
                    rerunning={rerunning.has(terminal.id)}
                    onRerun={() => void rerun(terminal)}
                    onClose={() => void close(terminal)}
                  />
                )}
              </div>
            </div>
          );
        })}
        {tabs.length === 0 && (
          <div className="ss-terminal-empty">
            {terminals.status === "loading" ? (
              <LoadingBlock>터미널 세션을 불러오는 중…</LoadingBlock>
            ) : terminals.status === "error" ? (
              <InlineError title="터미널 목록을 불러오지 못했습니다" error={terminals.error} onRetry={terminals.reload} />
            ) : pcView && selectedPc?.host ? (
              <PcEmpty onOpen={openTerminal} />
            ) : (
              <QuickStart hasWorkspace={activeWorkspace != null} openingWsl={openingWsl}
                onOpen={(environment) => void openTerminal(environment)} />
            )}
          </div>
        )}
      </div>
      <TerminalDiskDock dev={dev} activeTerminal={activeTerminal} onOpen={openTerminal} />
      {features.vm && <VmDock active={vmOpen && !covered} tab={vmTab}
        createRequested={view === "create"} onCreatedDialog={() => setView("manager")}
        onOpenVm={openVm} onOpenConsole={openVmConsole} onOpenSsh={openSshForVm} />}
      {closing && (
        <ConfirmDialog
          title="터미널 닫기"
          tone="danger"
          confirmLabel="종료하고 닫기"
          message={
            <>
              <p>
                {closing.deployment ? (
                  <>배포 터미널 연결을 닫습니다. 대상에서 실행 상태를 확인하세요.</>
                ) : closing.artifact_id != null ? (
                  <>
                    <strong>{closing.title}</strong>에서 실행 중인 프로세스가 종료됩니다.
                  </>
                ) : (
                  <>
                    <strong>{closing.title}</strong>의 셸과 실행 중인 프로세스가 종료됩니다.
                  </>
                )}
              </p>
              {closing.controller === "agent" && <p>에이전트가 실행 중인 명령도 함께 중단됩니다.</p>}
            </>
          }
          onConfirm={() => terminals.close(closing.id)}
          onClose={() => setClosing(null)}
        />
      )}
    </section>
  );
}

function QuickStart({
  hasWorkspace,
  openingWsl,
  onOpen,
}: {
  hasWorkspace: boolean;
  openingWsl: ReadonlyMap<string, string>;
  onOpen: (environment: Environment) => void;
}) {
  const environments = useEnvironments();
  const { openSettings } = useShell();
  const available = environments.data?.filter((environment) => environment.available) ?? [];
  // Registered hosts show up as buttons above; without a usable one, point to the SSH settings.
  const sshRegistered = environments.data?.some((environment) => environment.location === "remote") ?? false;
  const sshAvailable = available.some((environment) => environment.location === "remote");
  const RemoteIcon = LOCATION_META.remote.Icon;

  return (
    <EmptyState
      icon={<SquareTerminal size={20} aria-hidden />}
      title="열린 터미널이 없습니다"
      description={!hasWorkspace && "Workspace를 선택하지 않으면 프로젝트와 별개로 열립니다."}
    >
      {environments.status === "loading" && !environments.data && <LoadingBlock>실행 환경을 확인하는 중…</LoadingBlock>}
      {environments.status === "error" && !environments.data && (
        <InlineError title="실행 환경을 불러오지 못했습니다" error={environments.error} onRetry={environments.reload} />
      )}
      {environments.data && available.length === 0 && (
        <p className="ss-muted">사용할 수 있는 실행 환경이 없습니다. 설정 › 실행 환경에서 상태를 확인하세요.</p>
      )}
      {available.map((environment) => {
        const { Icon } = LOCATION_META[environment.location];
        return (
          <button
            key={environment.id}
            type="button"
            className="ss-quickstart"
            data-location={environment.location}
            disabled={openingWsl.has(environment.id)}
            aria-busy={openingWsl.has(environment.id) || undefined}
            onClick={() => onOpen(environment)}
            title={environment.detail || environment.label}
          >
            <Icon size={14} aria-hidden />
            <span className="ss-quickstart__label">{environment.label}</span>
            <span className="ss-quickstart__location">{LOCATION_META[environment.location].short}</span>
          </button>
        );
      })}
      {environments.data && !sshAvailable && (
        <button
          type="button"
          className="ss-quickstart"
          data-location="remote"
          onClick={() => openSettings(sshRegistered ? "ssh" : "ssh-add")}
          title="설정 › SSH 호스트에서 원격 PC(Windows·Linux)를 등록합니다"
        >
          <RemoteIcon size={14} aria-hidden />
          <span className="ss-quickstart__label">{sshRegistered ? "SSH 호스트 관리…" : "SSH 호스트 추가…"}</span>
          <span className="ss-quickstart__location">{LOCATION_META.remote.short}</span>
        </button>
      )}
    </EmptyState>
  );
}
