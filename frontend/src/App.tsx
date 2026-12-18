import { useSyncExternalStore, type ReactNode } from "react";
import type { Bootstrap } from "./api";
import { AppShell } from "./components/layout/AppShell";
import { FullPageState, SessionExpired, SessionForbidden } from "./components/layout/FullPageState";
import { Button } from "./components/ui/Button";
import { Spinner } from "./components/ui/Spinner";
import { ToastProvider } from "./components/ui/Toasts";
import { errorMessage } from "./api";
import { AgentActivityProvider } from "./state/agentActivity";
import { CatalogProvider } from "./state/catalog";
import { EventsProvider } from "./state/events";
import { PreferencesProvider } from "./state/preferences";
import { ProjectsProvider } from "./state/projects";
import { SelectionProvider } from "./state/selection";
import { StudioDepsProvider, useApi, useStudioDeps, type StudioDeps } from "./state/StudioContext";
import { TerminalsProvider } from "./state/terminals";
import { useResource } from "./state/useResource";

export function App({ deps }: { deps?: StudioDeps }) {
  const content = (
    <PreferencesProvider>
      <ToastProvider>
        <SessionGate>
          <BootstrapGate />
        </SessionGate>
      </ToastProvider>
    </PreferencesProvider>
  );
  return deps ? <StudioDepsProvider deps={deps}>{content}</StudioDepsProvider> : content;
}

/** Any 401/4401 (or 403/4403) replaces the whole UI: only the startup address can renew the cookie. */
function SessionGate({ children }: { children: ReactNode }) {
  const { session } = useStudioDeps();
  const ended = useSyncExternalStore(session.subscribe, session.reason);
  if (ended === "forbidden") return <SessionForbidden />;
  return ended ? <SessionExpired /> : children;
}

function BootstrapGate() {
  const api = useApi();
  const bootstrap = useResource("bootstrap", (signal) => api.bootstrap(signal));

  if (bootstrap.data) return <StudioData bootstrap={bootstrap.data} />;
  if (bootstrap.status === "error") {
    return (
      <FullPageState
        title="SSD Studio 서버에 연결할 수 없습니다"
        role="alert"
        actions={<Button variant="primary" onClick={bootstrap.reload}>다시 시도</Button>}
      >
        <p>{errorMessage(bootstrap.error)}</p>
        <p>
          서버(<code>ssd-studio</code>)가 실행 중인지 확인하세요. 서버를 다시 시작했다면 터미널에
          새로 출력된 주소로 접속해야 합니다.
        </p>
      </FullPageState>
    );
  }
  return (
    <FullPageState title="SSD Studio를 여는 중…">
      <Spinner size={16} label="불러오는 중" />
    </FullPageState>
  );
}

function StudioData({ bootstrap }: { bootstrap: Bootstrap }) {
  return (
    <EventsProvider>
      <CatalogProvider bootstrap={bootstrap}>
        <ProjectsProvider>
          <TerminalsProvider>
            <SelectionProvider>
              <AgentActivityProvider>
                <AppShell />
              </AgentActivityProvider>
            </SelectionProvider>
          </TerminalsProvider>
        </ProjectsProvider>
      </CatalogProvider>
    </EventsProvider>
  );
}
