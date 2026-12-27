import { useEffect, useEffectEvent, useRef, useState } from "react";

interface Point { x: number; y: number }
export interface ConversationNavigation {
  previous?: () => void;
  next?: () => void;
}

const labels = { latest: "최신 메시지로 이동", new: "새 대화", previous: "이전 대화", next: "다음 대화" };
type Gesture = keyof typeof labels;

const MIN_STROKE = 32;
const MIN_LEG = 22;
const JITTER = 14;

// Project each leg onto its direction of travel so the same checks work to the left.
function followsLeg(points: Point[], first: number, last: number, horizontal: boolean) {
  const start = points[first]!;
  const end = points[last]!;
  const direction = horizontal && end.x < start.x ? -1 : 1;
  const length = horizontal ? Math.abs(end.x - start.x) : end.y - start.y;
  const slope = (horizontal ? end.y - start.y : end.x - start.x) / length;
  const tolerance = Math.min(MIN_LEG, Math.max(JITTER, length * 0.2));
  let low = 0;
  let high = 0;
  let plus = 0;
  let minus = 0;
  for (let i = first + 1; i <= last; i++) {
    const p = points[i]!;
    const along = horizontal ? direction * (p.x - start.x) : p.y - start.y;
    const cross = horizontal ? p.y - start.y : p.x - start.x;
    // Allow a tilted or rounded stroke, but reject zigzags across its center line.
    const deviation = cross - along * slope;
    low = Math.min(low, deviation);
    high = Math.max(high, deviation);
    if (Math.abs(deviation) > tolerance || high - low > 2 * JITTER) return false;

    // Both diagonal projections advance on a single leg. A significant drop
    // in either one means the mouse reversed or started another stroke.
    const slack = JITTER * Math.SQRT2;
    if (along + cross < plus - slack || along - cross < minus - slack) return false;
    plus = Math.max(plus, along + cross);
    minus = Math.max(minus, along - cross);
  }
  return true;
}

function recognize(points: Point[]): Gesture | null {
  const start = points[0];
  const end = points.at(-1);
  if (!start || !end) return null;

  // The bottom-left corner maximizes y - x, even on a rounded turn.
  const corner = points.reduce((best, p) => p.y - p.x > best.y - best.x ? p : best);
  const down = corner.y - start.y;
  const across = end.x - corner.x;
  const driftX = corner.x - start.x;
  const driftY = end.y - corner.y;
  // Judge the two legs independently. A rising finish can end near the start height.
  if (down >= MIN_LEG && across >= MIN_LEG
    && Math.abs(driftX) <= down * 0.5 && Math.abs(driftY) <= across * 0.5) {
    const split = points.indexOf(corner);
    return followsLeg(points, 0, split, false) && followsLeg(points, split, points.length - 1, true) ? "new" : null;
  }
  const height = end.y - start.y;
  const width = Math.abs(end.x - start.x);
  if (width >= MIN_STROKE && Math.abs(height) <= Math.max(JITTER, width * 0.3)) {
    if (!followsLeg(points, 0, points.length - 1, true)) return null;
    return end.x < start.x ? "previous" : "next";
  }
  if (height < MIN_STROKE || across > JITTER || width > Math.max(JITTER, height * 0.3)) return null;
  return followsLeg(points, 0, points.length - 1, false) ? "latest" : null;
}

function currentChat(panel: HTMLElement) {
  return Array.from(panel.querySelectorAll<HTMLElement>(".ss-chat")).find((chat) => !chat.closest("[hidden]"));
}

// Reuse chat-ui's own reset action (including its disabled state and per-Studio session handling).
function newConversation(chat: HTMLElement) {
  return chat.querySelector<HTMLButtonElement>(':scope > header button[aria-label="새 대화"]:enabled');
}

export function AgentMouseGestures({ navigation }: { navigation?: ConversationNavigation }) {
  const getAction = useEffectEvent((direction: keyof ConversationNavigation) => navigation?.[direction]);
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
      if (gesture === "previous" || gesture === "next") return getAction(gesture) ? gesture : null;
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
      if (gesture === "previous" || gesture === "next") getAction(gesture)?.();
      else if (gesture === "new") newConversation(chat)?.click();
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
        {trail.gesture && <span>{labels[trail.gesture]}</span>}
      </>}
    </div>
  );
}
