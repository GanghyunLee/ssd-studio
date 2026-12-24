import { ExternalLink, MessageSquarePlus } from "lucide-react";
import { useId, useState, type FormEvent } from "react";
import { errorMessage } from "../../api";
import { useApi } from "../../state/StudioContext";
import { useReviewTarget } from "../agent/reviewTarget";
import { Button } from "../ui/Button";
import { Dialog } from "../ui/Dialog";

const INVALID_ADDRESS = "사용자 정보가 없는 http:// 또는 https:// 주소를 입력하세요.";

function effectivePort(url: URL): number {
  return Number(url.port || (url.protocol === "https:" ? 443 : 80));
}

function destination(value: string): URL | string {
  const address = value.trim();
  const authority = /^https?:\/\/([^/?#]+)/i.exec(address)?.[1];
  if (!authority || authority.includes("@") || authority.endsWith(":") || /[\s"\\]/.test(address)) {
    return INVALID_ADDRESS;
  }
  try {
    const url = new URL(address);
    if (url.href.length > 8192 || url.username || url.password || !effectivePort(url)) return INVALID_ADDRESS;
    const host = url.hostname.replace(/\.+$/, "");
    const local = host === "localhost" || host.endsWith(".localhost") || /^127\.\d+\.\d+\.\d+$/.test(host) ||
      host === "0.0.0.0" || host === "[::1]" || host === "[::]";
    const studio = new URL(window.location.href);
    if (local && [effectivePort(studio), Number(import.meta.env.VITE_SSD_STUDIO_BACKEND_PORT)].includes(effectivePort(url))) {
      return "Studio가 사용하는 포트입니다. 개발 서버 주소를 확인하세요.";
    }
    // Cookies are scoped to the host, not the port. Keep Studio's cookie off the target server.
    if (host === studio.hostname) url.hostname = host === "localhost" ? "127.0.0.1" : "localhost";
    return url;
  } catch {
    return INVALID_ADDRESS;
  }
}

export function EdgeWindowDialog({ initialUrl, fromAgent, workspaceId, onClose }: {
  initialUrl: string;
  fromAgent?: boolean;
  workspaceId?: string;
  onClose: () => void;
}) {
  const api = useApi();
  const target = useReviewTarget();
  const formId = useId();
  const [value, setValue] = useState(initialUrl);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const url = destination(value);
  const recipient = target && target.workspaceId === workspaceId ? target : null;

  async function launch(event: FormEvent) {
    event.preventDefault();
    if (busy) return;
    if (typeof url === "string") {
      setError(url);
      return;
    }
    setBusy(true);
    setError(null);
    try {
      await api.openEdgeWindow(url.href);
      onClose();
    } catch (reason) {
      setBusy(false);
      setError(errorMessage(reason));
    }
  }

  function attach() {
    if (!recipient || typeof url === "string") return;
    const shared = new URL(url);
    shared.search = "";
    shared.hash = "";
    if (recipient.append(shared.href)) onClose();
    else setError("대화 초안에 주소를 추가할 수 없습니다. 입력 길이를 확인하세요.");
  }

  return (
    <Dialog title="Microsoft Edge 새 창" onClose={onClose} closeDisabled={busy}
      description={fromAgent
        ? "에이전트가 제안한 주소입니다. 연결할 서버를 확인한 뒤 여세요."
        : "로컬 개발 서버나 배포한 사이트를 설치된 Edge에서 엽니다. 사내 로그인과 팝업은 Edge에서 진행하세요."}
      footer={<>
        {recipient && <Button icon={<MessageSquarePlus size={15} aria-hidden />} disabled={busy || typeof url === "string"}
          title="쿼리와 프래그먼트를 제외한 주소만 대화 초안에 추가합니다" onClick={attach}>주소 첨부</Button>}
        <Button disabled={busy} onClick={onClose}>취소</Button>
        <Button variant="primary" type="submit" form={formId} busy={busy} disabled={!value.trim()}
          icon={<ExternalLink size={15} aria-hidden />}>새 창에서 열기</Button>
      </>}>
      <form id={formId} className="ss-field" onSubmit={launch}>
        <label className="ss-field__label" htmlFor={formId + "-url"}>웹 주소</label>
        <input id={formId + "-url"} className="ss-input ss-input--mono" inputMode="url"
          placeholder="https://staging.example.com" autoComplete="off" spellCheck={false} maxLength={8192}
          value={value} disabled={busy} onChange={(event) => { setValue(event.target.value); setError(null); }} />
        {typeof url !== "string" && (
          <p className="ss-field__hint">
            {new URL(value.trim()).hostname === url.hostname ? "열릴 서버" : "Studio 쿠키 보호를 위해 변경한 서버"}
            {" "}<strong>{url.origin}</strong>
          </p>
        )}
        {error && <p role="alert" className="ss-field__error">{error}</p>}
      </form>
    </Dialog>
  );
}
