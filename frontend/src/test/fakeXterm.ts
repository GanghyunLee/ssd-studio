/**
 * Stand-ins for `@xterm/xterm` and its addons (jsdom has no layout or canvas). Use with
 * `vi.mock("@xterm/xterm", () => import("…/test/fakeXterm"))`, likewise for the addons.
 */

type Listener<T> = (value: T) => void;

export class Terminal {
  static instances: Terminal[] = [];
  options: Record<string, unknown>;
  cols = 80;
  rows = 24;
  /** Everything written, in order. */
  readonly writes: string[] = [];
  /** Calls of the `reset()` API (the view must reset in-band instead). */
  resets = 0;
  textarea: HTMLTextAreaElement | null = null;
  disposed = false;
  openLink?: (event: MouseEvent, url: string) => void;
  private readonly pendingCallbacks: Array<() => void> = [];
  private readonly dataListeners = new Set<Listener<string>>();

  constructor(options: Record<string, unknown> = {}) {
    this.options = { ...options };
    Terminal.instances.push(this);
  }

  static reset(): void {
    Terminal.instances = [];
  }

  static last(): Terminal {
    const terminal = Terminal.instances[Terminal.instances.length - 1];
    if (!terminal) throw new Error("no xterm created");
    return terminal;
  }

  loadAddon(addon: { activate?: (terminal: Terminal) => void }): void {
    addon.activate?.(this);
  }

  open(parent: HTMLElement): void {
    const textarea = document.createElement("textarea");
    textarea.setAttribute("aria-label", "Terminal input");
    parent.appendChild(textarea);
    this.textarea = textarea;
  }

  onData(listener: Listener<string>): { dispose: () => void } {
    this.dataListeners.add(listener);
    return { dispose: () => this.dataListeners.delete(listener) };
  }

  onResize(): { dispose: () => void } {
    return { dispose: () => undefined };
  }

  keyHandler?: (event: KeyboardEvent) => boolean;

  attachCustomKeyEventHandler(handler: (event: KeyboardEvent) => boolean): void {
    this.keyHandler = handler;
  }

  hasSelection(): boolean {
    return false;
  }

  getSelection(): string {
    return "";
  }

  clearSelection(): void {}

  /** Like xterm, the callback runs once the data is parsed: here when the test calls `parse()`. */
  write(data: string, callback?: () => void): void {
    this.writes.push(data);
    if (callback) this.pendingCallbacks.push(callback);
  }

  reset(): void {
    this.resets += 1;
  }

  focus(): void {
    this.textarea?.focus();
  }

  dispose(): void {
    this.disposed = true;
    this.textarea?.remove();
  }

  // ---- Test controls ----

  /** xterm finished parsing everything written so far. */
  parse(): void {
    for (const callback of this.pendingCallbacks.splice(0)) callback();
  }

  /** xterm emitted data: a keystroke, a paste or one of its automatic replies. */
  emitData(data: string): void {
    for (const listener of this.dataListeners) listener(data);
  }
}

export class FitAddon {
  activate(): void {}
  fit(): void {}
  dispose(): void {}
}

export class WebLinksAddon {
  constructor(private handler: (event: MouseEvent, url: string) => void) {}
  activate(terminal: Terminal): void {
    terminal.openLink = this.handler;
  }
  dispose(): void {}
}
