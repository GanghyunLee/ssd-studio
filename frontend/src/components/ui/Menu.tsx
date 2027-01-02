import {
  useEffect,
  useEffectEvent,
  useId,
  useLayoutEffect,
  useRef,
  useState,
  type KeyboardEvent,
  type ReactNode,
  type RefObject,
} from "react";
import { createPortal } from "react-dom";

export interface MenuItem {
  id: string;
  label: ReactNode;
  /** Second line, e.g. why an item is disabled. */
  description?: ReactNode;
  icon?: ReactNode;
  /** Trailing content (e.g. a badge). */
  meta?: ReactNode;
  disabled?: boolean;
  tone?: "default" | "danger";
  onSelect: () => void;
}

export interface MenuSection {
  id: string;
  label?: ReactNode;
  items: MenuItem[];
}

export interface MenuButtonProps {
  /** Accessible name of the trigger (and tooltip when it shows only an icon). */
  label: string;
  /** Trigger content. */
  children: ReactNode;
  getSections: () => MenuSection[];
  className?: string;
  align?: "start" | "end";
  /** Shown when there is no item at all. */
  emptyText?: ReactNode;
  disabled?: boolean;
  showTooltip?: boolean;
  /** An additional element that opens this menu on contextmenu. */
  contextTrigger?: RefObject<HTMLElement | null>;
}

export interface MenuPoint {
  x: number;
  y: number;
}

export function contextMenuHandlers(open: (point: MenuPoint) => void) {
  return {
    onContextMenu(event: Pick<MouseEvent, "preventDefault" | "clientX" | "clientY">) {
      event.preventDefault();
      open({ x: event.clientX, y: event.clientY });
    },
    onKeyDown(event: Pick<globalThis.KeyboardEvent, "key" | "shiftKey" | "target" | "preventDefault">) {
      if (event.key !== "ContextMenu" && !(event.shiftKey && event.key === "F10")) return;
      event.preventDefault();
      const rect = (event.target as HTMLElement).getBoundingClientRect();
      open({ x: rect.left, y: rect.bottom });
    },
  };
}

/**
 * Button that opens a menu in a portal (never clipped by scrolling containers). Arrow keys move
 * through every item, including disabled ones so their reasons can be read; Escape returns focus
 * to the trigger.
 */
export function MenuButton({
  label,
  children,
  getSections,
  className,
  align = "start",
  emptyText = "항목 없음",
  disabled,
  showTooltip = true,
  contextTrigger,
}: MenuButtonProps) {
  const [opening, setOpening] = useState<"button" | MenuPoint | null>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const openAtEnd = useRef(false);
  const menuId = useId();
  const open = opening !== null;

  useEffect(() => {
    const trigger = contextTrigger?.current;
    if (!trigger || disabled) return;
    const { onContextMenu, onKeyDown } = contextMenuHandlers(setOpening);
    trigger.addEventListener("contextmenu", onContextMenu);
    trigger.addEventListener("keydown", onKeyDown);
    return () => {
      trigger.removeEventListener("contextmenu", onContextMenu);
      trigger.removeEventListener("keydown", onKeyDown);
    };
  }, [contextTrigger, disabled]);

  return (
    <>
      <button
        ref={triggerRef}
        type="button"
        className={className}
        aria-label={label}
        title={showTooltip ? label : undefined}
        aria-haspopup="menu"
        aria-expanded={open}
        aria-controls={open ? menuId : undefined}
        disabled={disabled}
        onKeyDown={(event) => {
          if (open || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey ||
              event.nativeEvent.isComposing || event.keyCode === 229) return;
          if (event.key !== "ArrowDown" && event.key !== "ArrowUp") return;
          event.preventDefault();
          event.stopPropagation();
          openAtEnd.current = event.key === "ArrowUp";
          setOpening("button");
        }}
        onClick={() => setOpening((value) => (value === null ? "button" : null))}
      >
        {children}
      </button>
      {open && (
        <MenuPopover
          id={menuId}
          label={label}
          anchor={triggerRef}
          focusLast={openAtEnd.current}
          point={opening === "button" ? null : opening}
          sections={getSections()}
          align={align}
          emptyText={emptyText}
          onClose={(refocus) => {
            openAtEnd.current = false;
            setOpening(null);
            if (refocus) triggerRef.current?.focus();
          }}
        />
      )}
    </>
  );
}

interface MenuPopoverProps {
  id: string;
  label: string;
  anchor: RefObject<HTMLElement | null>;
  point: MenuPoint | null;
  focusLast?: boolean;
  sections: MenuSection[];
  align: "start" | "end";
  emptyText: ReactNode;
  onClose: (refocus: boolean) => void;
}

export function MenuPopover({ id, label, anchor, point, sections, align, emptyText, focusLast, onClose }: MenuPopoverProps) {
  const menuRef = useRef<HTMLDivElement>(null);
  const [position, setPosition] = useState<{ top: number; left: number } | null>(null);
  const dismiss = useEffectEvent(() => onClose(false));

  useLayoutEffect(() => {
    const trigger = anchor.current;
    const menu = menuRef.current;
    if (!trigger || !menu) return;
    const rect = trigger.getBoundingClientRect();
    const width = menu.offsetWidth;
    const height = menu.offsetHeight;
    const margin = 8;
    let left = point?.x ?? (align === "end" ? rect.right - width : rect.left);
    left = Math.max(margin, Math.min(left, window.innerWidth - width - margin));
    let top = point?.y ?? rect.bottom + 4;
    if (top + height > window.innerHeight - margin) top = (point?.y ?? rect.top - 4) - height;
    top = Math.max(margin, top);
    setPosition({ top, left });
  }, [anchor, align, point]);

  useLayoutEffect(() => {
    if (!position) return;
    const enabled = menuRef.current?.querySelectorAll<HTMLElement>('[role="menuitem"]:not([aria-disabled="true"])');
    const items = enabled?.length ? enabled : menuRef.current?.querySelectorAll<HTMLElement>('[role="menuitem"]');
    (items?.[focusLast ? items.length - 1 : 0] ?? menuRef.current)?.focus();
  }, [position, focusLast]);

  useEffect(() => {
    function handlePointer(event: MouseEvent) {
      const target = event.target as Node;
      if (menuRef.current?.contains(target) || anchor.current?.contains(target)) return;
      dismiss();
    }
    document.addEventListener("mousedown", handlePointer);
    window.addEventListener("resize", dismiss);
    return () => {
      document.removeEventListener("mousedown", handlePointer);
      window.removeEventListener("resize", dismiss);
    };
  }, [anchor]);

  function handleKeyDown(event: KeyboardEvent<HTMLDivElement>) {
    const items = Array.from(menuRef.current?.querySelectorAll<HTMLElement>('[role="menuitem"]') ?? []);
    const index = items.indexOf(document.activeElement as HTMLElement);
    const focusAt = (next: number) => items[(next + items.length) % items.length]?.focus();
    switch (event.key) {
      case "ArrowDown":
        event.preventDefault();
        focusAt(index + 1);
        break;
      case "ArrowUp":
        event.preventDefault();
        focusAt(index - 1);
        break;
      case "Home":
        event.preventDefault();
        focusAt(0);
        break;
      case "End":
        event.preventDefault();
        focusAt(items.length - 1);
        break;
      case "Escape":
        event.preventDefault();
        event.stopPropagation();
        onClose(true);
        break;
      case "Tab":
        // Resume native tab order from the trigger, not the portal at the end of the document.
        onClose(true);
        break;
    }
  }

  const isEmpty = sections.every((section) => section.items.length === 0);

  return createPortal(
    <div
      ref={menuRef}
      id={id}
      role="menu"
      tabIndex={-1}
      aria-label={label}
      className="ss-menu"
      style={position ? { top: position.top, left: position.left } : { visibility: "hidden", top: 0, left: 0 }}
      onKeyDown={handleKeyDown}
    >
      {isEmpty && <p className="ss-menu__empty">{emptyText}</p>}
      {sections
        .filter((section) => section.items.length > 0)
        .map((section) => (
          <div key={section.id} role="group" aria-label={typeof section.label === "string" ? section.label : undefined} className="ss-menu__section">
            {section.label && (
              <div className="ss-menu__section-label" aria-hidden>
                {section.label}
              </div>
            )}
            {section.items.map((item) => (
              <button
                key={item.id}
                type="button"
                role="menuitem"
                tabIndex={-1}
                aria-disabled={item.disabled || undefined}
                className={item.tone === "danger" ? "ss-menu__item ss-menu__item--danger" : "ss-menu__item"}
                onClick={() => {
                  if (item.disabled) return;
                  // Focus returns to the trigger first, so a dialog opened by the item restores it.
                  onClose(true);
                  item.onSelect();
                }}
              >
                {item.icon && <span className="ss-menu__icon">{item.icon}</span>}
                <span className="ss-menu__text">
                  <span className="ss-menu__label">{item.label}</span>
                  {item.description && <span className="ss-menu__description">{item.description}</span>}
                </span>
                {item.meta && <span className="ss-menu__meta">{item.meta}</span>}
              </button>
            ))}
          </div>
        ))}
    </div>,
    document.body,
  );
}
