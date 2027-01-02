import { CodeXml, Copy, FolderOpen } from "lucide-react";
import type { PathApp } from "../api";
import { useBootstrap } from "../state/catalog";
import { useApi } from "../state/StudioContext";
import type { MenuItem, MenuSection } from "./ui/Menu";
import { useNotify } from "./ui/Toasts";

interface PathTarget {
  projectId: string;
  workspaceId?: string;
  root: string;
  path?: string;
  available?: boolean;
}

export function usePathMenuSections({ projectId, workspaceId, root, path = "", available = true }: PathTarget): () => MenuSection[] {
  const api = useApi();
  const notify = useNotify();
  const { host } = useBootstrap();
  return () => {
    const windows = host.os.toLowerCase() === "windows";
    const fullPath = path
      ? windows
        ? `${root.replace(/[\\/]+$/, "")}\\${path.replaceAll("/", "\\")}`
        : `${root.replace(/\/+$/, "")}/${path}`
      : root;

    async function copy(value: string) {
      try {
        await navigator.clipboard.writeText(value);
        notify.info("경로를 복사했습니다");
      } catch {
        notify.error("경로를 복사하지 못했습니다");
      }
    }

    function openItem(app: PathApp, label: string, icon: MenuItem["icon"]): MenuItem {
      return {
        id: app,
        label,
        icon,
        disabled: !available,
        onSelect: async () => {
          try {
            if (workspaceId) await api.openWorkspacePath(projectId, workspaceId, path, app);
            else await api.openProjectPath(projectId, app);
          } catch (error) {
            notify.error(`${label}에서 열지 못했습니다`, error);
          }
        },
      };
    }

    const sections: MenuSection[] = [{
      id: "paths",
      items: [
        {
          id: "copy-path", label: "경로 복사", icon: <Copy size={14} aria-hidden />,
          meta: !path && <code aria-hidden>.</code>, onSelect: () => copy(path || "."),
        },
        { id: "copy-full-path", label: "전체 경로 복사", icon: <Copy size={14} aria-hidden />, onSelect: () => copy(fullPath) },
      ],
    }];
    if (windows) sections.push({
      id: "open-in",
      label: "열기",
      items: [
        openItem("explorer", "파일 탐색기", <FolderOpen size={14} aria-hidden />),
        openItem("vscode", "VS Code", <CodeXml size={14} aria-hidden />),
      ],
    });
    return sections;
  };
}
