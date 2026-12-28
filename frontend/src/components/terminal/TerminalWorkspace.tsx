import { CircleStop, HardDrive, RotateCw, SquareTerminal } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { Artifact, ArtifactDeployInput, Environment, Terminal, TestDevicesInput } from "../../api";
import type { TerminalConnectionState } from "../../api/terminalSocket";
import { useArtifacts } from "../../state/artifacts";
import { useBootstrap, useEnvironments } from "../../state/catalog";
import { isDisksChanged, useDiskLists } from "../../state/disks";
import { useStudioEvents } from "../../state/events";
import { usePreferences } from "../../state/preferences";
import { useProjects } from "../../state/projects";
import { useSelection, type VmTab } from "../../state/selection";
import { isEnvironmentChanged, isTestDevicesChanged, useTerminals } from "../../state/terminals";
import { useShell } from "../layout/shellContext";
import { DeploymentDetails, DeploymentSummary } from "../artifacts/DeployArtifactDialog";
import { Button } from "../ui/Button";
import { ConfirmDialog } from "../ui/Dialog";
import { EmptyState, InlineError } from "../ui/Feedback";
import { LoadingBlock } from "../ui/Spinner";
import { useNotify } from "../ui/Toasts";
import { VmDock } from "./VmDock";
import { AgentBannerSlot } from "./AgentControlBanner";
import { LOCATION_META } from "./environment";
import { NewTerminalMenu } from "./NewTerminalMenu";
import { PcEmpty, PcList, PcOpenButton } from "./PcList";
import { hasUnknownSshExit, TerminalTabs, terminalPanelId, terminalTabId } from "./TerminalTabs";
import {
  DISKS_CHANGED_MESSAGE,
  ENVIRONMENT_CHANGED_MESSAGE,
  canManageDisks,
  TEST_DEVICES_CHANGED_MESSAGE,
  AllowedDisks,
  testDevicesClearedMessage,
} from "./AllowedDisks";
import { TerminalView } from "./TerminalView";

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
  const artifacts = useArtifacts(activeProject?.id ?? null);
  const artifactNames = useMemo(
    () => new Map((artifacts.data ?? []).map((artifact) => [artifact.id, artifact.name])),
    [artifacts.data],
  );
  const { resolvedTheme, terminalFontSize } = usePreferences();
  const notify = useNotify();
  const [unread, setUnread] = useState<ReadonlySet<string>>(() => new Set());
  const [connection, setConnection] = useState<Record<string, TerminalConnectionState>>({});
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
  const [changingAllowlist, setChangingAllowlist] = useState(false);
  const diskTerminal = !dev && activeTerminal && canManageDisks(activeTerminal) ? activeTerminal : null;
  const showDiskPanel = diskTerminal?.disk_allowlist_enabled || diskTerminal?.host_changed;
  // An uncached SSH inventory starts a remote command, even without an explicit refresh.
  const inventoryId = diskTerminal && !diskTerminal.host_changed
    && (diskTerminal.environment.kind !== "ssh" || diskTerminal.disk_allowlist_enabled)
    ? diskTerminal.environment.id : null;
  const disks = useDiskLists(inventoryId ? [inventoryId] : []);
  const diskList = inventoryId ? disks.lists[inventoryId] : undefined;
  const inventory = diskList?.inventory;
  const detection = inventory?.error ? inventory.last_good : inventory;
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

  // Showing a tab clears its activity dot.
  useEffect(() => {
    if (!activeId) return;
    setUnread((previous) => {
      if (!previous.has(activeId)) return previous;
      const next = new Set(previous);
      next.delete(activeId);
      return next;
    });
  }, [activeId]);

  // The server cleared an allowed disk designation: say
  // why, since the list just empties. The list itself refetches through `terminals_changed`.
  useStudioEvents(["test_devices_cleared"], (event) => {
    if (!event || dev) return;
    const terminalId = typeof event.terminal_id === "string" ? event.terminal_id : null;
    const terminal = terminals.terminals.find((item) => item.id === terminalId);
    notify.info(testDevicesClearedMessage(event.reason, terminal?.title ?? null));
  });

  const markOutput = useCallback((terminalId: string) => {
    if (terminalId === activeIdRef.current) return;
    setUnread((previous) => (previous.has(terminalId) ? previous : new Set(previous).add(terminalId)));
  }, []);

  const updateConnection = useCallback((terminalId: string, state: TerminalConnectionState) => {
    setConnection((previous) => (previous[terminalId] === state ? previous : { ...previous, [terminalId]: state }));
  }, []);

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

  async function setTestDevices(terminal: Terminal, input: Omit<TestDevicesInput, "version">) {
    try {
      await terminals.setTestDevices(terminal.id, { ...input, version: terminal.test_devices_version });
    } catch (error) {
      if (isTestDevicesChanged(error)) {
        // The list on screen was stale (the server cleared or changed it); it has been refetched.
        notify.info(`'${terminal.title}' 터미널: ${TEST_DEVICES_CHANGED_MESSAGE}`);
      } else if (isDisksChanged(error)) {
        // The machine's disks were queried again since the list on screen was loaded.
        notify.info(`'${terminal.title}' 터미널: ${DISKS_CHANGED_MESSAGE}`);
        disks.reload(terminal.environment.id);
      } else if (isEnvironmentChanged(error)) {
        notify.info(`'${terminal.title}' 터미널: ${ENVIRONMENT_CHANGED_MESSAGE}`);
      } else {
        notify.error("허용 디스크 설정을 바꾸지 못했습니다", error);
      }
      throw error;
    }
  }

  async function toggleAllowlist(terminal: Terminal) {
    setChangingAllowlist(true);
    try {
      await setTestDevices(terminal, {
        devices: terminal.test_devices,
        disk_allowlist_enabled: !terminal.disk_allowlist_enabled,
      });
    } catch {
      // setTestDevices already reported the error. Keep the server-side setting.
    } finally {
      setChangingAllowlist(false);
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
        connection={connection}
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
            artifacts={artifacts}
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
                  <ExitedBar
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
      {diskTerminal && (
        <section className="ss-terminal-dock" data-collapsed={!showDiskPanel || undefined} aria-label="터미널 도크">
          <div className="ss-terminal-dock__header">
            <h2 className="ss-terminal-dock__title">
              <HardDrive size={15} aria-hidden />
              허용 디스크{" "}
              <span className="ss-truncate" title={`${diskTerminal.title}\n${diskTerminal.environment.detail}`}>
                {diskTerminal.title}
              </span>
            </h2>
            {!showDiskPanel && (inventoryId === null || (diskList && !diskList.loading && !detection?.disks.some((disk) => disk.system))) && (
              <span
                className="ss-test-devices__notice ss-test-devices__warning"
                title="‘모두 허용’에서 시스템 디스크 쓰기도 승인 없이 실행될 수 있습니다. 허용 디스크를 켜서 목록을 확인하세요."
              >
                {inventoryId === null ? "SSH 자동 조회 꺼짐" : "시스템 디스크 미확인"}
              </span>
            )}
            {!diskTerminal.host_changed && (
              <label className="ss-dock__switch" title="끄면 ‘모두 허용’에서 시스템 디스크로 확인된 장치 작업만 묻습니다.">
                <input
                  type="checkbox"
                  role="switch"
                  aria-label="허용 디스크 사용"
                  checked={diskTerminal.disk_allowlist_enabled}
                  disabled={changingAllowlist}
                  onChange={() => void toggleAllowlist(diskTerminal)}
                />
                {diskTerminal.disk_allowlist_enabled ? "켜짐" : "꺼짐"}
              </label>
            )}
          </div>
          {showDiskPanel && <div className="ss-terminal-dock__body">
            {diskTerminal.host_changed ? (
              <div className="ss-test-devices" role="status">
                <p>{ENVIRONMENT_CHANGED_MESSAGE}</p>
                <Button size="sm" variant="secondary" onClick={() => void openTerminal(diskTerminal.environment)}>
                  새 SSH 터미널 열기
                </Button>
              </div>
            ) : <AllowedDisks
              key={diskTerminal.id}
              terminal={diskTerminal}
              disks={diskList}
              onRefreshDisks={() => disks.refresh(diskTerminal.environment.id)}
              onReloadDisks={() => disks.reload(diskTerminal.environment.id)}
              onChange={(devices, disksVersion, requireInventory) => setTestDevices(diskTerminal, {
                devices, disks_version: disksVersion, require_disk_inventory: requireInventory,
              })}
            />}
          </div>}
        </section>
      )}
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

const RUN_LABELS = {
  running: "실행 중",
  completed: "실행 종료",
  cancelled: "실행 취소",
  timed_out: "시간 초과 · 실행이 계속될 수 있습니다",
  shell_exited: "실행 중 셸 종료",
  unknown: "실행 결과 확인 불가",
} as const;

function ExitedBar({
  terminal,
  reopening,
  onReopen,
  onOpenSsh,
  rerunning,
  onRerun,
  onClose,
}: {
  terminal: Terminal;
  reopening: boolean;
  onReopen: () => void;
  onOpenSsh?: () => void;
  /** A "다시 실행" request is in flight: the button is busy until it settles. */
  rerunning: boolean;
  onRerun: () => void;
  onClose: () => void;
}) {
  if (terminal.vm_id != null) {
    return (
      <div className="ss-terminal-exited" role="status">
        <CircleStop size={14} aria-hidden />
        <span>시리얼 콘솔 연결이 종료되었습니다 · 탭 줄의 가상 머신에서 상태를 확인하세요.</span>
        <span className="ss-terminal-exited__spacer" />
        <Button size="sm" variant="ghost" onClick={onClose}>탭 닫기</Button>
      </div>
    );
  }
  const run = terminal.artifact_run;
  const sameTab = terminal.artifact_rerun === "same_tab";
  const disconnected = hasUnknownSshExit(terminal);
  const code = run ? run.exit_code : disconnected ? null : terminal.exit_code;
  const shellCode = run && terminal.status === "exited" ? terminal.exit_code : null;
  const failed = code !== null && code !== 0;
  let label = "프로세스 종료";
  if (terminal.ssh_start_error) {
    label = terminal.ssh_start_error;
  } else if (disconnected && !terminal.deployment) {
    label = "SSH 종료 · 원격 실행 결과 확인 불가";
  } else if (terminal.deployment?.execution === "unknown") {
    label = "터미널 연결 종료";
  } else if (run) {
    label = RUN_LABELS[run.status];
    if (terminal.status === "exited" && run.status !== "shell_exited") label = `셸 종료 · ${label}`;
  }
  return (
    <div className="ss-terminal-exited" role="status">
      <CircleStop size={14} aria-hidden data-failed={failed || undefined} className="ss-terminal-exited__icon" />
      <span>
        {label}
        {!terminal.deployment && code !== null && (
          <>
            {" "}
            · 종료 코드 <code>{code}</code>
          </>
        )}
        {shellCode !== null && <> · 셸 종료 코드 <code>{shellCode}</code></>}
        {sameTab && terminal.status === "running" && !terminal.artifact_ready && run?.status !== "running" && (
          <> · 셸 프롬프트 대기 중. 필요하면 Ctrl+C로 중단하세요.</>
        )}
      </span>
      <span className="ss-terminal-exited__spacer" />
      {terminal.status === "exited" && (
        <Button size="sm" variant="ghost" onClick={onClose}>탭 닫기</Button>
      )}
      {terminal.ssh_start_error && onOpenSsh && (
        <Button size="sm" variant="secondary" onClick={onOpenSsh}>기본 OpenSSH로 다시 열기</Button>
      )}
      {terminal.deployment ? null : terminal.artifact_id != null ? (
        <Button
          size="sm"
          variant="secondary"
          icon={<RotateCw size={13} aria-hidden />}
          disabled={sameTab ? !terminal.artifact_ready : !terminal.environment.available}
          busy={rerunning}
          onClick={onRerun}
        >
          {sameTab ? "다시 실행" : "새 탭에서 다시 실행"}
        </Button>
      ) : (
        <Button size="sm" variant="secondary" disabled={!terminal.environment.available} busy={reopening} onClick={onReopen}>
          같은 환경으로 새 터미널
        </Button>
      )}
    </div>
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
