import { PanelLeftClose, PanelLeftOpen } from "lucide-react";
import { useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { Button } from "./Button";
import "./StudioDock.css";

export function StudioDock({ title, label, inspector, children }: {
  title: string;
  label: string;
  inspector: (expanded: boolean) => ReactNode;
  children: ReactNode;
}) {
  const [collapsed, setCollapsed] = useState(false);
  const container = useRef<HTMLDivElement>(null);
  const [preferredWidth, setWidth] = useState(280);
  const [maximum, setMaximum] = useState(560);
  useLayoutEffect(() => {
    const node = container.current;
    if (!node || typeof ResizeObserver === "undefined") return;
    const measure = () => setMaximum(Math.max(230, Math.min(560, Math.floor(node.clientWidth * 0.46))));
    const observer = new ResizeObserver(measure);
    measure();
    observer.observe(node);
    return () => observer.disconnect();
  }, []);
  const clamp = (value: number) => Math.max(230, Math.min(maximum, value));
  const width = clamp(preferredWidth);
  return <div ref={container} className="ss-dock__body" data-collapsed={collapsed}
    style={{ "--dock-width": width + "px" } as React.CSSProperties}>
    <aside className="ss-dock__inspector" aria-label={label}>
      <Button size="sm" variant="ghost" aria-expanded={!collapsed}
        aria-label={collapsed ? "탐색기 펼치기" : "탐색기 접기"}
        icon={collapsed ? <PanelLeftOpen size={16} /> : <PanelLeftClose size={16} />}
        onClick={() => setCollapsed(!collapsed)}>{!collapsed && title}</Button>
      <div hidden={collapsed} className="ss-dock__dock-content">{inspector(!collapsed)}</div>
    </aside>
    <div role="separator" className="ss-dock__divider" aria-label="탐색기 너비" aria-orientation="vertical"
      tabIndex={collapsed ? -1 : 0} aria-valuenow={width} aria-valuemin={230} aria-valuemax={maximum}
      onPointerDown={(event) => event.currentTarget.setPointerCapture(event.pointerId)}
      onPointerMove={(event) => {
        if (!event.currentTarget.hasPointerCapture(event.pointerId)) return;
        const left = event.currentTarget.parentElement!.getBoundingClientRect().left;
        setWidth(clamp(event.clientX - left));
      }}
      onKeyDown={(event) => {
        if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
        event.preventDefault();
        setWidth(clamp(width + (event.key === "ArrowLeft" ? -20 : 20)));
      }} />
    {children}
  </div>;
}
