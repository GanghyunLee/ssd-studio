import { useState } from "react";
import type { Environment } from "../../api";
import { websocketUrl } from "../../api/socket";
import { STUDIO_API_BASE } from "../../api/studio";
import { usePreferences } from "../../state/preferences";
import { Button } from "../ui/Button";
import { Dialog } from "../ui/Dialog";
import { useNotify } from "../ui/Toasts";
import { TerminalView } from "./TerminalView";

export function SshDiskQueryDialog({ target, onFinished, onClose }: {
  target: Environment;
  onFinished: () => void;
  onClose: () => void;
}) {
  const { terminalFontSize, resolvedTheme } = usePreferences();
  const notify = useNotify();
  const [result, setResult] = useState<"success" | "failed" | "incomplete" | null>(null);
  const [connected, setConnected] = useState(false);
  const url = new URL(websocketUrl(`${STUDIO_API_BASE}/environments/${encodeURIComponent(target.id)}/disks/ssh/ws`));
  if (target.connection_version != null) url.searchParams.set("connection_version", target.connection_version);

  async function copySetupRequest() {
    const request = [
      `SSD Studio에 등록된 SSH 환경 ${target.label} (${target.detail || target.id})의 디스크 목록을 키 인증으로 조회할 수 있게 설정을 도와줘.`,
      "먼저 등록된 접속 계정과 사용할 기존 키가 있는지 확인해 줘. 새 키 생성이나 원격 계정의 공개 키 등록이 필요하면 대상과 변경을 설명하고 내 확인을 받아 줘.",
      "비밀번호와 개인 키 내용은 채팅에 받지 말아 줘. 로그인에 필요한 입력은 내가 직접 할게. 설정 후 SSD Studio에 입력할 키 파일 경로를 알려 줘.",
    ].join("\n");
    try {
      await navigator.clipboard.writeText(request);
      notify.info("SSH 키 설정 요청을 복사했습니다.");
    } catch (error) {
      notify.error("SSH 키 설정 요청을 복사하지 못했습니다", error);
    }
  }

  return (
    <Dialog
      title="SSH로 디스크 조회"
      description={`${target.label} · ${target.detail || target.id} · OpenSSH가 암호를 요청하면 터미널에 직접 입력하세요.`}
      onClose={onClose}
      size="lg"
      footer={(
        <>
          <Button variant="ghost" onClick={() => void copySetupRequest()}>에이전트용 키 설정 요청 복사</Button>
          <Button variant="primary" onClick={onClose}>{result ? "목록으로 돌아가기" : "취소"}</Button>
        </>
      )}
    >
      <div className="ss-ssh-disk-query__terminal">
        <TerminalView
          terminal={{ id: `ssh-disk-query:${target.id}`, environment: target }}
          querySocketUrl={url.href}
          active
          focusRequest={connected ? 1 : 0}
          fontSize={terminalFontSize}
          theme={resolvedTheme}
          onState={(state) => {
            if (state.status !== "exited") return;
            setResult(state.exit_code === 0 ? "success" : "failed");
            onFinished();
          }}
          onConnectionChange={(_id, state) => {
            if (state === "open") setConnected(true);
            if (state === "closed") setResult((previous) => previous ?? "incomplete");
          }}
          onOutput={() => {}}
          onSize={() => {}}
        />
      </div>
      {result && (
        <p role="status" className="ss-muted">
          {result === "success" && "디스크 목록을 갱신했습니다."}
          {result === "failed" && "SSH 로그인 또는 조회 실패. 터미널 출력을 확인하세요."}
          {result === "incomplete" && "조회 결과를 받지 못했습니다. 목록에서 다시 시도하세요. SSH 접속 설정을 변경했다면 새 터미널을 여세요."}
        </p>
      )}
    </Dialog>
  );
}
