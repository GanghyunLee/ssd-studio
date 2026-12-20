import { ArrowRight, ExternalLink, Globe, RotateCw, ShieldCheck, X } from "lucide-react";
import { useCallback, useId, useLayoutEffect, useRef, useState, type FormEvent } from "react";
import { readStored, writeStored } from "../../state/storage";
import { IconButton } from "../ui/Button";
import { EmptyState } from "../ui/Feedback";
import "./BrowserPreview.css";

const LOCAL_ADDRESS = /^https?:\/\/(?:localhost|127\.0\.0\.1)(?::[0-9]+)?(?=[/?#]|$)/i;
const ADDRESS_ERROR = "http:// 또는 https://로 시작하는 localhost 또는 127.0.0.1 주소를 입력하세요. 사용자 정보는 입력할 수 없습니다.";
const PORT_ERROR = "SSD Studio가 사용하는 포트입니다. 개발 서버의 포트를 입력하세요.";

function effectivePort(url: URL): number {
  return Number(url.port || (url.protocol === "https:" ? 443 : 80));
}

function parseAddress(input: string, studioPort: number, backendPort: number): URL | string {
  const address = input.trim();
  // Match the literal authority before URL canonicalization normalizes other loopback spellings.
  if (!LOCAL_ADDRESS.test(address)) return ADDRESS_ERROR;
  try {
    const url = new URL(address);
    const port = effectivePort(url);
    if (port === studioPort || port === backendPort) return PORT_ERROR;
    return url;
  } catch {
    return ADDRESS_ERROR;
  }
}

function externalAddress(url: URL, studioHost: string): URL {
  const destination = new URL(url);
  if (destination.hostname === studioHost) {
    // The host scopes Studio's cookie. A different port on the same host would still receive it.
    destination.hostname = studioHost === "localhost" ? "127.0.0.1" : "localhost";
  }
  return destination;
}

export function BrowserPreview({ projectId, workspaceId, onClose }: {
  projectId: string;
  workspaceId: string;
  onClose: () => void;
}) {
  const studio = new URL(window.location.href);
  const studioPort = effectivePort(studio);
  const backendPort = Number(import.meta.env.VITE_SSD_STUDIO_BACKEND_PORT || Number.NaN);
  const storageKey = `browser-preview.${JSON.stringify([projectId, workspaceId])}`;
  const canEmbed = "credentialless" in HTMLIFrameElement.prototype;
  const [url, setUrl] = useState(() => readStored(storageKey, (value) => {
    if (typeof value !== "string") return null;
    const parsed = parseAddress(value, studioPort, backendPort);
    return typeof parsed === "string" ? null : parsed;
  }));
  const [address, setAddress] = useState(url?.href ?? "");
  const [revision, setRevision] = useState(0);
  const [error, setError] = useState<string | null>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const headingId = useId();
  const errorId = useId();
  const externalHintId = useId();
  const external = url ? externalAddress(url, studio.hostname) : null;
  const hostChanged = external !== null && external.hostname !== url?.hostname;

  useLayoutEffect(() => {
    inputRef.current?.focus({ preventScroll: true });
  }, []);

  const navigateFrame = useCallback((frame: HTMLIFrameElement | null) => {
    if (!frame || !url || !canEmbed || frame.getAttribute("src") === url.href) return;
    frame.setAttribute("credentialless", "");
    frame.setAttribute("src", url.href);
  }, [canEmbed, url]);

  function openAddress(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const parsed = parseAddress(address, studioPort, backendPort);
    if (typeof parsed === "string") {
      setError(parsed);
      inputRef.current?.focus();
      return;
    }
    setError(null);
    setUrl(parsed);
    setAddress(parsed.href);
    setRevision((previous) => previous + 1);
    if (canEmbed) writeStored(storageKey, parsed.href);
  }

  function refresh() {
    if (!url) return;
    setAddress(url.href);
    setError(null);
    setRevision((previous) => previous + 1);
  }

  function rememberExternalOpen() {
    if (url) writeStored(storageKey, url.href);
  }

  return (
    <section className="ss-browser-preview" aria-labelledby={headingId}>
      <h2 id={headingId} className="ss-visually-hidden">브라우저 미리보기</h2>
      <div className="ss-browser-preview__toolbar">
        <IconButton label="새로고침" icon={<RotateCw size={16} aria-hidden />} disabled={!url || !canEmbed} onClick={refresh} />
        <form className="ss-browser-preview__form" onSubmit={openAddress}>
          <Globe size={15} aria-hidden className="ss-browser-preview__address-icon" />
          <input
            ref={inputRef}
            className="ss-input ss-input--mono ss-browser-preview__address"
            aria-label="미리보기 주소"
            aria-invalid={error ? true : undefined}
            aria-describedby={error ? errorId : undefined}
            inputMode="url"
            autoComplete="off"
            autoCapitalize="none"
            spellCheck={false}
            placeholder="http://localhost:3000"
            value={address}
            onChange={(event) => {
              setAddress(event.target.value);
              setError(null);
            }}
          />
          <IconButton type="submit" label="주소 열기" icon={<ArrowRight size={16} aria-hidden />} disabled={!address.trim()} />
        </form>
        {external ? (
          <a
            className="ss-icon-button"
            aria-label="새 탭에서 열기"
            aria-describedby={hostChanged ? externalHintId : undefined}
            title={`새 탭에서 열기 · ${external.host}`}
            href={external.href}
            target="_blank"
            rel="noopener noreferrer"
            onClick={rememberExternalOpen}
            onAuxClick={(event) => { if (event.button === 1) rememberExternalOpen(); }}
          >
            <ExternalLink size={16} aria-hidden />
          </a>
        ) : <IconButton label="새 탭에서 열기" icon={<ExternalLink size={16} aria-hidden />} disabled />}
        <IconButton className="ss-browser-preview__close" label="미리보기 닫기" icon={<X size={17} aria-hidden />} onClick={onClose} />
      </div>

      {error && <p id={errorId} className="ss-browser-preview__error" role="alert">{error}</p>}

      <div className="ss-browser-preview__body">
        {canEmbed && url ? (
          <iframe
            key={revision}
            ref={navigateFrame}
            className="ss-browser-preview__frame"
            title="로컬 페이지 미리보기"
            sandbox="allow-scripts allow-forms allow-same-origin"
            referrerPolicy="no-referrer"
          />
        ) : (
          <EmptyState
            icon={<Globe size={26} aria-hidden />}
            title={canEmbed ? "로컬 페이지 열기" : "이 브라우저에서는 미리보기를 지원하지 않습니다"}
            description={canEmbed
              ? "개발 서버를 실행한 뒤 주소를 입력하세요."
              : "이 브라우저에서는 프레임의 쿠키를 격리할 수 없습니다. 주소를 입력한 뒤 새 탭에서 열 수 있습니다."}
          />
        )}
      </div>

      <footer className="ss-browser-preview__notice">
        <ShieldCheck size={14} aria-hidden />
        <div>
          <p>{canEmbed && url
            ? "Studio 세션과 격리된 프레임입니다. 화면이 비어 있으면 개발 서버를 확인하거나 새 탭에서 여세요."
            : "localhost와 127.0.0.1의 HTTP(S) 주소를 열 수 있습니다."}</p>
          {hostChanged && (
            <p id={externalHintId}>
              Studio 쿠키 보호를 위해 새 탭은 <code>{external.hostname}</code> 주소에서 엽니다.
            </p>
          )}
        </div>
      </footer>
    </section>
  );
}
