import { useId, useState } from "react";
import type { Artifact, ArtifactDeployInput, ArtifactDeployResult, ArtifactDeployment, Environment, Workspace } from "../../api";
import { useApi } from "../../state/StudioContext";
import { useResource } from "../../state/useResource";
import { Button } from "../ui/Button";
import { Dialog } from "../ui/Dialog";
import { Field } from "../ui/Field";
import { InlineError } from "../ui/Feedback";

const executionLabels: Record<ArtifactDeployment["execution"], string> = {
  not_started: "미실행",
  starting: "실행 준비 중",
  running: "실행 중",
  finished: "실행 종료",
  unknown: "실행 결과를 알 수 없음",
};

export function DeploymentSummary({ deployment }: { deployment: ArtifactDeployment }) {
  const transfer = deployment.transfer === "verified" ? "전송 및 체크섬 확인 완료" : "전송 실패";
  return (
    <>
      {transfer} · {executionLabels[deployment.execution]}
      {deployment.exit_code !== null && <> · 종료 코드 <code>{deployment.exit_code}</code></>}
    </>
  );
}

export function DeploymentDetails({ deployment }: { deployment: ArtifactDeployment }) {
  return (
    <dl className="ss-deployment-details">
      <dt>소스</dt>
      <dd><code>{deployment.source_path}</code></dd>
      <dt>대상</dt>
      <dd>
        {deployment.target_environment.label}
        {deployment.target_environment.kind === "ssh" && ` (${deployment.target_environment.detail || deployment.target_environment.id})`} · <code>{deployment.target_path}</code>
      </dd>
      <dt>SHA-256</dt>
      <dd><code>{deployment.sha256 ?? "—"}</code></dd>
      {deployment.error && <><dt>상세</dt><dd>{deployment.error}</dd></>}
    </dl>
  );
}

export function DeployArtifactDialog({
  artifacts,
  workspace,
  environments,
  onDeploy,
  onClose,
}: {
  artifacts: Artifact[];
  workspace: Workspace;
  environments: Environment[];
  onDeploy: (artifact: Artifact, input: ArtifactDeployInput) => Promise<ArtifactDeployResult>;
  onClose: () => void;
}) {
  const api = useApi();
  const sshHosts = useResource("deployment-ssh-hosts", api.listSshHosts);
  const [artifactId, setArtifactId] = useState(artifacts[0]?.id ?? "");
  const [selected, setSelected] = useState<Environment>();
  const [path, setPath] = useState("");
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [result, setResult] = useState<ArtifactDeployment | null>(null);
  const formId = useId();
  const artifact = artifacts.find(({ id }) => id === artifactId);
  const targets = environments.filter((environment) =>
    environment.available && (environment.kind === "wsl" || sshHosts.data?.some(
      (host) => environment.id === `ssh:${host.id}` && host.remote_shell === "posix",
    )),
  );
  const target = targets.find((item) => item.id === selected?.id && item.connection_version === selected.connection_version);

  async function deploy() {
    if (pending || !artifact || !target || !path) return;
    setPending(true);
    setError(null);
    setResult(null);
    try {
      const response = await onDeploy(artifact, {
        workspace_id: workspace.id,
        environment_id: target.id,
        connection_version: target.connection_version ?? undefined,
        path,
      });
      if (response.terminal) onClose();
      else setResult(response.deployment);
    } catch (failure) {
      setError(failure);
    } finally {
      setPending(false);
    }
  }

  return (
    <Dialog
      title="복사 후 실행"
      description="전송과 체크섬 확인이 끝나면 대상 경로의 파일을 교체하고 실행합니다."
      onClose={onClose}
      closeDisabled={pending}
      footer={
        <>
          <Button variant="secondary" disabled={pending} onClick={onClose}>닫기</Button>
          <Button type="submit" form={formId} busy={pending} disabled={!artifact || !target || !path}>
            복사 후 실행
          </Button>
        </>
      }
    >
      <form id={formId} className="ss-form-grid" onSubmit={(event) => { event.preventDefault(); void deploy(); }}>
        <Field label="등록된 실행 파일" hint={artifact?.path ?? undefined}>
          <select className="ss-select" value={artifactId} disabled={pending} onChange={(event) => setArtifactId(event.target.value)}>
            {artifacts.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}
          </select>
        </Field>
        <Field label="소스 Workspace">
          <input className="ss-input ss-input--mono" value={workspace.path} title={workspace.path} readOnly />
        </Field>
        <Field label="대상 실행 환경" hint={target?.detail || undefined}>
          <select className="ss-select" value={target?.id ?? ""} disabled={pending}
            onChange={(event) => setSelected(targets.find((item) => item.id === event.target.value))}>
            <option value="">SSH 호스트 또는 WSL 배포판 선택</option>
            {targets.map((item) => <option key={item.id} value={item.id}>{item.label} · {item.kind === "ssh" ? "SSH" : "WSL"}</option>)}
          </select>
        </Field>
        {sshHosts.status === "error" && <InlineError title="SSH 호스트 목록을 읽지 못했습니다" error={sshHosts.error} onRetry={sshHosts.reload} />}
        {targets.length === 0 && sshHosts.status === "ready" && <p>사용 가능한 POSIX SSH 호스트 또는 WSL 배포판이 없습니다.</p>}
        <Field label="대상 파일 경로" hint={target?.kind === "wsl"
          ? "상위 폴더가 있어야 합니다. Windows 드라이브 경로도 사용할 수 있습니다."
          : "상위 폴더가 있어야 합니다."}>
          <input className="ss-input ss-input--mono" value={path} maxLength={4096} disabled={pending} spellCheck={false}
            placeholder="/opt/test/run.sh 또는 ~/run.sh" onChange={(event) => setPath(event.target.value)} />
        </Field>
        {target?.kind === "ssh" && (
          <p className="ss-field--wide">비밀번호를 쓰면 공유 SSH 터미널에서 먼저 로그인하고 탭을 열어 두세요.
            OpenSSH 전용 연결은 호스트 키 확인 후 키 파일이나 SSH 에이전트로 <code>ssh -o BatchMode=yes</code> 접속이 필요합니다.</p>
        )}
        {error != null && <div className="ss-field--wide"><InlineError title="배포 응답을 확인하지 못했습니다" error={error} /></div>}
        {result && <div className="ss-field--wide" role="status"><DeploymentSummary deployment={result} /><DeploymentDetails deployment={result} /></div>}
      </form>
    </Dialog>
  );
}
