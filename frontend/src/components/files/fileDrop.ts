import type { DragEvent } from "react";
import { useNotify } from "../ui/Toasts";

export const WORKSPACE_PATH = "application/x-ssd-studio-workspace-path";
export const WORKSPACE_ID = "application/x-ssd-studio-workspace-id";

interface WebView extends EventTarget {
  postMessageWithAdditionalObjects(message: string, files: File[]): void;
}

function promptPath(path: string) {
  // Escape unusual POSIX names without doubling normal Windows separators.
  if (/["\p{Cc}]/u.test(path)) return JSON.stringify(path);
  return /\s/.test(path) ? `"${path}"` : path;
}

// Browser File objects deliberately omit the full path. Only WebView2 can supply it.
function desktopPaths(files: File[]): Promise<string[]> {
  const view = (window as Window & { chrome?: { webview?: WebView } }).chrome?.webview;
  if (!view?.postMessageWithAdditionalObjects || !navigator.userAgent.endsWith(" SSDStudioDesktop")) {
    return Promise.reject();
  }
  return new Promise((resolve, reject) => {
    const id = "studio-file-drop:" + crypto.randomUUID();
    const timeout = window.setTimeout(() => finish(), 3000);
    const finish = (paths?: string[]) => {
      window.clearTimeout(timeout);
      view.removeEventListener("message", receive);
      if (paths) resolve(paths);
      else reject();
    };
    function receive(event: Event) {
      const data = (event as MessageEvent).data;
      if (data?.id !== id) return;
      const paths = data.paths;
      finish(Array.isArray(paths) && paths.length === files.length &&
        paths.every((path) => typeof path === "string" && path.length > 0) ? paths : undefined);
    }
    view.addEventListener("message", receive);
    try {
      view.postMessageWithAdditionalObjects(id, files);
    } catch {
      finish();
    }
  });
}

function targetFor(event: DragEvent) {
  const { types } = event.dataTransfer;
  if (!types.includes(WORKSPACE_PATH) && !types.includes("Files")) return null;
  return (event.target as Element).closest<HTMLElement>(".ss-agent, #ss-right-tab-agent");
}

export function useAgentFileDrop(showAgent: () => void) {
  const notify = useNotify();
  return {
    onDragOver(event: DragEvent) {
      const target = targetFor(event);
      if (!target) return;
      event.preventDefault();
      event.dataTransfer.dropEffect = "copy";
      if (target.role === "tab") showAgent();
      else target.dataset.fileOver = "";
    },
    onDragLeave(event: DragEvent) {
      const target = targetFor(event);
      if (target && !(event.relatedTarget instanceof Node && target.contains(event.relatedTarget))) {
        delete target.dataset.fileOver;
      }
    },
    async onDrop(event: DragEvent) {
      const target = targetFor(event);
      if (!target) return;
      event.preventDefault();
      delete target.dataset.fileOver;
      const panel = target.role === "tab" ? document.getElementById("ss-right-panel-agent") : target;
      const input = Array.from(panel?.querySelectorAll<HTMLTextAreaElement>(".ss-chat textarea.alc-input:enabled") ?? [])
        .find((element) => !element.closest("[hidden]"));
      if (!input) {
        notify.info("메시지 입력이 가능할 때 파일을 놓아 주세요.");
        return;
      }
      const host = input.closest<HTMLElement>(".ss-chat-host");
      const conversation = host?.dataset.conversation;
      const path = event.dataTransfer.getData(WORKSPACE_PATH);
      if (path && event.dataTransfer.getData(WORKSPACE_ID) !== host?.dataset.workspaceId) {
        notify.info("파일을 가져온 Workspace의 대화에 놓아 주세요.");
        return;
      }
      const files = Array.from(event.dataTransfer.files);
      if (!path && (!files.length || files.length > 100)) {
        notify.error("파일은 한 번에 1~100개까지 놓을 수 있습니다.");
        return;
      }
      let paths: string[];
      try {
        paths = path ? [path] : await desktopPaths(files);
      } catch {
        notify.error("전체 경로를 확인할 수 없습니다. 탐색기에서 ‘경로로 복사’한 뒤 붙여넣으세요.");
        return;
      }
      if (!input.isConnected || input.disabled || input.closest("[hidden]") ||
        host?.dataset.conversation !== conversation) return;
      const { value, selectionEnd: end } = input;
      const before = value.slice(0, end);
      const after = value.slice(end);
      const text = (/\S$/.test(before) ? " " : "") + paths.map(promptPath).join(" ") +
        (/^\S/.test(after) ? " " : "");
      if (Array.from(before + text + after).length > 32_000) {
        notify.error("파일 경로를 추가하면 메시지 길이 제한을 초과합니다.");
        return;
      }
      input.focus();
      input.setRangeText(text, end, end, "end");
      input.dispatchEvent(new Event("input", { bubbles: true }));
    },
  };
}
