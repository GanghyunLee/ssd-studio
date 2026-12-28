import { PanelLeftClose, PanelLeftOpen } from "lucide-react";
import { useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { Button } from "../ui/Button";

export function DbDock({ inspector, children }: { inspector: (expanded: boolean) => ReactNode; children: ReactNode }) {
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
  return <div ref={container} className="ss-db__body" data-collapsed={collapsed}
    style={{ "--dock-width": width + "px" } as React.CSSProperties}>
    <aside className="ss-db__inspector" aria-label="데이터베이스 탐색">
      <Button size="sm" variant="ghost" aria-expanded={!collapsed}
        aria-label={collapsed ? "탐색기 펼치기" : "탐색기 접기"}
        icon={collapsed ? <PanelLeftOpen size={16} /> : <PanelLeftClose size={16} />}
        onClick={() => setCollapsed(!collapsed)}>{!collapsed && "DB 탐색기"}</Button>
      <div hidden={collapsed} className="ss-db__dock-content">{inspector(!collapsed)}</div>
    </aside>
    <div role="separator" className="ss-db__divider" aria-label="탐색기 너비" aria-orientation="vertical"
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
