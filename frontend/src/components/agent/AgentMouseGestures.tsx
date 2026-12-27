import { useEffect, useRef, useState } from "react";

interface Point { x: number; y: number }
type Gesture = "latest" | "new";

const MIN_STROKE = 32;
const JITTER = 14;

function recognize(points: Point[]): Gesture | null {
  const start = points[0];
  const end = points.at(-1);
  if (!start || !end || end.y - start.y < MIN_STROKE) return null;

  // The bottom-left corner maximizes y - x. Allow drift and rounded turns,
  // but reject diagonals, backtracking and extra strokes.
  const corner = points.reduce((best, p) => p.y - p.x > best.y - best.x ? p : best);
  const down = corner.y - start.y;
  const across = end.x - corner.x;
  const driftX = Math.max(JITTER, down * 0.2);
  const driftY = Math.max(JITTER, across * 0.2);
  let horizontal = false;
  let bottom = start.y;
  let right = corner.x;
  for (const p of points) {
    if (!horizontal) {
      if (Math.abs(p.x - start.x) > driftX || p.y < bottom - JITTER) return null;
      bottom = Math.max(bottom, p.y);
      horizontal = p === corner;
    } else {
      if (Math.abs(p.y - corner.y) > driftY || p.x < right - JITTER) return null;
      right = Math.max(right, p.x);
    }
  }
  if (across >= MIN_STROKE && down >= MIN_STROKE) return "new";
  return across <= JITTER && Math.abs(end.x - start.x) <= driftX ? "latest" : null;
}

function currentChat(panel: HTMLElement) {
  return Array.from(panel.querySelectorAll<HTMLElement>(".ss-chat")).find((chat) => !chat.closest("[hidden]"));
}

// Reuse chat-ui's own reset action (including its disabled state and per-Studio session handling).
function newConversation(chat: HTMLElement) {
  return chat.querySelector<HTMLButtonElement>(':scope > header button[aria-label="새 대화"]:enabled');
}

export function AgentMouseGestures() {
  const overlay = useRef<HTMLDivElement>(null);
  const [trail, setTrail] = useState<{ path: string; gesture: Gesture | null } | null>(null);

  useEffect(() => {
    const panel = overlay.current!.parentElement!;
    const controller = new AbortController();
    const { signal } = controller;
    let stroke: { chat: HTMLElement; points: Point[]; bounds: DOMRect } | null = null;
    let dragged = false;

    function cancel() {
      stroke = null;
      setTrail(null);
    }

    panel.addEventListener("mousedown", (event) => {
      cancel();
      dragged = false;
      if (event.button !== 2 || event.buttons !== 2 || event.shiftKey || event.ctrlKey || event.altKey || event.metaKey) return;
      if (event.target instanceof Element && event.target.closest('dialog, [role="dialog"], [role="menu"], [role="listbox"]')) return;
      const chat = currentChat(panel);
      if (!chat) return;
      const bounds = panel.getBoundingClientRect();
      const start = { x: event.clientX - bounds.left, y: event.clientY - bounds.top };
      stroke = { chat, points: [start], bounds };
    }, { signal });

    function sample(event: MouseEvent) {
      if (!stroke) return null;
      const { chat, points, bounds } = stroke;
      const x = event.clientX - bounds.left;
      const y = event.clientY - bounds.top;
      const last = points.at(-1)!;
      if (Math.hypot(x - last.x, y - last.y) >= (dragged ? 3 : 8)) {
        dragged = true;
        points.push({ x, y });
      }
      if (points.length > 512) {
        cancel();
        return null;
      }
      const gesture = recognize(points);
      return gesture === "new" && !newConversation(chat) ? null : gesture;
    }

    panel.addEventListener("mousemove", (event) => {
      if (!stroke) return;
      if (event.buttons !== 2) return cancel();
      const gesture = sample(event);
      if (stroke && dragged) setTrail({ path: stroke.points.map(({ x, y }) => x + "," + y).join(" "), gesture });
    }, { signal });

    panel.addEventListener("mouseup", (event) => {
      if (!stroke || event.button !== 2) return;
      const { chat } = stroke;
      const gesture = sample(event);
      cancel();
      if (!gesture || chat !== currentChat(panel)) return;
      if (gesture === "new") newConversation(chat)?.click();
      else {
        const list = chat.querySelector<HTMLElement>(".alc-messages");
        if (list) list.scrollTop = list.scrollHeight;
      }
    }, { signal });

    panel.addEventListener("contextmenu", (event) => {
      if (dragged && event.button === 2) event.preventDefault();
      dragged = false;
      cancel();
    }, { signal });
    panel.addEventListener("mouseleave", cancel, { signal });
    window.addEventListener("blur", cancel, { signal });
    window.addEventListener("keydown", (event) => {
      if (event.key !== "Escape" || !stroke) return;
      // Don't also cancel editing a queued message in the focused composer.
      event.preventDefault();
      event.stopPropagation();
      cancel();
    }, { signal, capture: true });
    return () => controller.abort();
  }, []);

  return (
    <div className="ss-agent-gesture" ref={overlay} aria-hidden>
      {trail && <>
        <svg width="100%" height="100%"><polyline points={trail.path} /></svg>
        {trail.gesture && <span>{trail.gesture === "new" ? "새 대화" : "최신 메시지로 이동"}</span>}
      </>}
    </div>
  );
}
