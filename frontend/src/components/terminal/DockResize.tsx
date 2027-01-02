import { ChevronDown, ChevronUp, Maximize2, Minimize2 } from "lucide-react";
import { useLayoutEffect, useRef, useState, type CSSProperties } from "react";
import { IconButton } from "../ui/Button";
import "./DockResize.css";

const MIN_HEIGHT = 120;
const KEY_STEP = 20;

export function useDockResize(initiallyOpen = false) {
  const [override, setMode] = useState<"normal" | "collapsed" | "maximized">();
  const mode = override ?? (initiallyOpen ? "normal" : "collapsed");
  const [height, setHeight] = useState<number>();
  const [available, setAvailable] = useState<number>();
  const [separator, setSeparator] = useState<HTMLDivElement | null>(null);
  const drag = useRef<{ pointerId: number; y: number; height: number } | null>(null);

  useLayoutEffect(() => {
    const parent = separator?.parentElement?.parentElement;
    if (!parent) return;
    const tabs = parent.querySelector(":scope > .ss-tabs");
    const pcs = parent.querySelector(":scope > .ss-pcs");
    const measure = () => {
      if (parent.clientHeight === 0 && parent.getClientRects().length === 0) return;
      const tabsHeight = tabs?.getBoundingClientRect().height ?? 0;
      const pcHeight = pcs && getComputedStyle(pcs).position !== "absolute" ? pcs.getBoundingClientRect().height : 0;
      setAvailable(Math.max(0, parent.clientHeight - Math.ceil(tabsHeight + pcHeight)));
    };
    measure();
    if (typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(measure);
    observer.observe(parent);
    if (tabs) observer.observe(tabs);
    if (pcs) observer.observe(pcs);
    return () => observer.disconnect();
  }, [separator]);

  const collapsed = mode === "collapsed";
  const maximized = mode === "maximized";
  // Resizing must leave a visible, focusable shell. Only explicit maximize hides it.
  const minimum = available === undefined ? MIN_HEIGHT : Math.min(MIN_HEIGHT, Math.floor(available / 2));
  const maximum = available === undefined ? undefined : available - minimum;
  const clamp = (value: number) => Math.max(minimum, Math.min(maximum ?? Infinity, value));
  const normalHeight = height ?? (available === undefined ? undefined : Math.round(available * 0.3));
  const currentHeight = maximized ? available : normalHeight === undefined ? undefined : clamp(normalHeight);
  const style: CSSProperties = {
    flexBasis: collapsed ? "auto" : currentHeight ?? (maximized ? "100%" : "30%"),
    maxHeight: available,
  };
  const expand = () => setMode("normal");
  // A terminal may finish opening after the user has changed the dock mode.
  const revealTerminal = () => setMode(current => current === "maximized" ? "normal" : current);
  function resize(nextHeight: number) {
    setHeight(clamp(nextHeight));
    expand();
  }

  const handle = <div
    ref={setSeparator}
    className="ss-dock-resize__handle"
    hidden={collapsed}
    role="separator"
    aria-label="하단 패널 높이"
    aria-orientation="horizontal"
    aria-valuemin={minimum}
    aria-valuemax={maximized ? available : maximum}
    aria-valuenow={currentHeight}
    tabIndex={collapsed ? -1 : 0}
    onPointerDown={(event) => {
      if (event.button !== 0 || drag.current) return;
      const measuredHeight = event.currentTarget.parentElement?.getBoundingClientRect().height;
      drag.current = { pointerId: event.pointerId, y: event.clientY, height: measuredHeight || currentHeight || minimum };
      event.currentTarget.setPointerCapture(event.pointerId);
    }}
    onPointerMove={(event) => {
      const start = drag.current;
      if (start?.pointerId === event.pointerId) resize(start.height + start.y - event.clientY);
    }}
    onLostPointerCapture={() => { drag.current = null; }}
    onKeyDown={(event) => {
      const current = currentHeight ?? minimum;
      const next = {
        ArrowUp: current + KEY_STEP,
        ArrowDown: current - KEY_STEP,
        Home: minimum,
        End: maximum,
      }[event.key as "ArrowUp" | "ArrowDown" | "Home" | "End"];
      if (typeof next !== "number") return;
      event.preventDefault();
      resize(next);
    }}
  />;
  const buttons = <div className="ss-dock-resize__buttons">
    <IconButton size="sm" label={maximized ? "하단 패널 크기 복원" : "하단 패널 최대화"}
      icon={maximized ? <Minimize2 size={14} aria-hidden /> : <Maximize2 size={14} aria-hidden />}
      onClick={() => setMode(maximized ? "normal" : "maximized")} />
    <IconButton size="sm" label={collapsed ? "하단 패널 펼치기" : "하단 패널 접기"}
      icon={collapsed ? <ChevronUp size={16} aria-hidden /> : <ChevronDown size={16} aria-hidden />}
      aria-expanded={!collapsed} onClick={() => setMode(collapsed ? "normal" : "collapsed")} />
  </div>;

  return { style, handle, buttons, collapsed, maximized, expand, revealTerminal };
}
