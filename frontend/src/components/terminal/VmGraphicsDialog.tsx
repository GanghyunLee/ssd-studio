import type RFB from "@novnc/novnc";
import { useEffect, useRef, useState } from "react";
import type { VmGuest, VmTarget } from "../../api";
import { sessionEndFromClose } from "../../api/socket";
import { vmGraphicsUrl } from "../../api/studio";
import { sessionCheckFor, useStudioDeps } from "../../state/StudioContext";
import { Button } from "../ui/Button";
import { Dialog } from "../ui/Dialog";
import { Badge } from "../ui/Feedback";

const CONNECTION = {
  connecting: { label: "연결 중…", tone: "subtle" },
  connected: { label: "연결됨", tone: "success" },
  disconnected: { label: "연결 끊김", tone: "warning" },
  unavailable: { label: "VM 실행 상태를 확인할 수 없습니다", tone: "warning" },
} as const;

interface VmGraphicsDialogProps {
  target: VmTarget;
  vmId: string;
  name: string;
  guest: VmGuest;
  available: boolean;
  onClose: () => void;
}

export function VmGraphicsDialog({ target, vmId, name, guest, available, onClose }: VmGraphicsDialogProps) {
  const { api, session } = useStudioDeps();
  const viewport = useRef<HTMLDivElement>(null);
  const fitControl = useRef<HTMLInputElement>(null);
  const clientRef = useRef<RFB | null>(null);
  const fitRef = useRef(true);
  const [fit, setFit] = useState(true);
  const [expanded, setExpanded] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const [state, setState] = useState<keyof typeof CONNECTION>("connecting");
  const url = vmGraphicsUrl(target, vmId);

  useEffect(() => {
    const element = viewport.current;
    if (!element || !available) return;
    let disposed = false;
    let socket: WebSocket | null = null;
    let client: RFB | null = null;
    let connected = false;
    setState("connecting");

    function onSocketClose(event: CloseEvent) {
      const reason = sessionEndFromClose(event.code);
      if (reason) session.expire(reason);
      else if (!connected) sessionCheckFor(api)();
    }

    async function connect(targetElement: HTMLElement) {
      try {
        const { default: NoVncClient } = await import("@novnc/novnc");
        if (disposed) return;
        socket = new WebSocket(url, "binary");
        socket.addEventListener("close", onSocketClose);
        client = new NoVncClient(targetElement, socket);
        clientRef.current = client;
        client.scaleViewport = fitRef.current;
        client.addEventListener("connect", () => {
          if (disposed) return;
          connected = true;
          setState("connected");
          client?.focus({ preventScroll: true });
        });
        client.addEventListener("disconnect", () => {
          if (!disposed) setState("disconnected");
        });
        client.addEventListener("credentialsrequired", () => client?.disconnect());
      } catch {
        socket?.removeEventListener("close", onSocketClose);
        socket?.close();
        if (!disposed) setState("disconnected");
      }
    }

    void connect(element);
    return () => {
      disposed = true;
      socket?.removeEventListener("close", onSocketClose);
      if (socket && socket.readyState < WebSocket.CLOSING) client?.disconnect();
      clientRef.current = null;
      element.replaceChildren();
    };
  }, [api, session, url, attempt, available]);

  const connection = CONNECTION[available ? state : "unavailable"];
  return (
    <Dialog
      title={`그래픽 콘솔 · ${name}`}
      onClose={onClose}
      size="lg"
      className={expanded ? "ss-vm-graphics ss-vm-graphics--expanded" : "ss-vm-graphics"}
    >
      <div className="ss-vm-dock__row ss-vm-graphics__controls">
        <span role="status"><Badge tone={connection.tone}>{connection.label}</Badge></span>
        <label className="ss-vm-graphics__fit">
          <input ref={fitControl} type="checkbox" checked={fit} onChange={(event) => {
            fitRef.current = event.target.checked;
            setFit(fitRef.current);
            if (clientRef.current) clientRef.current.scaleViewport = fitRef.current;
          }} />
          화면에 맞춤
        </label>
        <Button size="sm" onClick={() => setExpanded((value) => !value)}>{expanded ? "원래 크기" : "크게 보기"}</Button>
        {(guest === "windows-server-2025" || guest === "windows-10" || guest === "windows-11") && (
          <Button size="sm" disabled={!available || state !== "connected"} onClick={() => {
            const client = clientRef.current;
            if (!available || state !== "connected" || !client) return;
            client.sendCtrlAltDel();
            client.focus({ preventScroll: true });
          }}>Ctrl+Alt+Del 보내기</Button>
        )}
        <Button size="sm" disabled={!available} onClick={() => {
          setState("connecting");
          setAttempt((value) => value + 1);
        }}>다시 연결</Button>
      </div>
      <div
        className="ss-vm-graphics__screen"
        ref={viewport}
        aria-label="가상 머신 화면"
        onKeyDownCapture={(event) => {
          if (event.key !== "Escape" || !event.ctrlKey || !event.altKey) return;
          event.preventDefault();
          event.stopPropagation();
          fitControl.current?.focus();
        }}
      />
      <p className="ss-vm-graphics__hint">화면을 클릭해 조작할 수 있습니다. Ctrl+Alt+Esc로 콘솔 도구에 초점을 이동합니다.</p>
    </Dialog>
  );
}
