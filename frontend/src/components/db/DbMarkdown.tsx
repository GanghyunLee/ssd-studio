import { ArrowUp, FileText, Folder, Paperclip, X } from "lucide-react";
import { useState } from "react";
import type { Workspace } from "../../api";
import { useStudioDeps } from "../../state/StudioContext";
import { useResource } from "../../state/useResource";
import { Button, IconButton } from "../ui/Button";
import { Dialog } from "../ui/Dialog";
import { InlineError } from "../ui/Feedback";

const maxDocuments = 4;

export function DbMarkdown({ workspace, paths, onChange, locked, active }: {
  workspace: Workspace | null;
  paths: string[];
  onChange: (paths: string[]) => void;
  locked: boolean;
  active: boolean;
}) {
  const [choosing, setChoosing] = useState(false);

  return (
    <section className="ss-db__panel ss-db__markdown" aria-label="참고 문서">
      <header className="ss-db__panel-header">
        <h3><Paperclip size={16} aria-hidden /> 참고 문서</h3>
        <Button size="sm" disabled={locked || !workspace || paths.length >= maxDocuments}
          onClick={() => setChoosing(true)}>문서 연결</Button>
      </header>
      <p className="ss-db__hint">{workspace ? "연결한 Markdown은 에이전트에 참고 자료로 전달됩니다."
        : "문서를 연결하려면 Workspace를 선택하세요."}</p>
      {paths.length > 0 && <ul className="ss-db__attachments">
        {paths.map((path) => <li key={path}>
          <FileText size={13} aria-hidden /> <span title={path}>{path}</span>
          <IconButton size="sm" label={`${path} 연결 해제`} icon={<X size={12} aria-hidden />} disabled={locked}
            onClick={() => onChange(paths.filter((item) => item !== path))} />
        </li>)}
      </ul>}
      {active && workspace && !locked && choosing && <DbMarkdownPicker workspace={workspace} paths={paths}
        onChoose={(path) => onChange([...paths, path])} onClose={() => setChoosing(false)} />}
    </section>
  );
}

function DbMarkdownPicker({ workspace, paths, onChoose, onClose }: {
  workspace: Workspace;
  paths: string[];
  onChoose: (path: string) => void;
  onClose: () => void;
}) {
  const { api } = useStudioDeps();
  const [folder, setFolder] = useState("");
  const { data, status, error, reload } = useResource(folder, (signal) =>
    api.listWorkspaceFiles(workspace.project_id, workspace.id, folder, signal));
  const entries = data?.entries.filter(({ kind, path }) => kind === "directory" ||
    (kind === "file" && /\.md$/i.test(path)));

  return (
    <Dialog title="Markdown 문서 연결" size="md" onClose={onClose}
      description="현재 Workspace에서 최대 4개를 연결할 수 있습니다. 전달되는 문서 내용은 합계 8,000자까지입니다."
      footer={<Button variant="primary" onClick={onClose}>완료</Button>}>
      <div className="ss-db__path">
        <IconButton size="sm" label="상위 폴더" icon={<ArrowUp size={14} aria-hidden />} disabled={!folder}
          onClick={() => setFolder(folder.split("/").slice(0, -1).join("/"))} />
        <code title={folder}>{folder || "Workspace"}</code>
        <span>{paths.length}/{maxDocuments}</span>
      </div>
      {status === "loading" && <p role="status">폴더 불러오는 중…</p>}
      {error != null && <InlineError error={error} onRetry={reload} />}
      {entries?.length === 0 && <p className="ss-db__hint">이 폴더에 Markdown 문서나 하위 폴더가 없습니다.</p>}
      {entries && <ul className="ss-db__file-picker">
        {entries.map(({ kind, name, path }) => {
          const directory = kind === "directory";
          const attached = paths.includes(path);
          return <li key={path}>
            <Button variant="ghost" icon={directory ? <Folder size={15} aria-hidden /> : <FileText size={15} aria-hidden />}
              disabled={!directory && (paths.length >= maxDocuments || attached)}
              onClick={() => directory ? setFolder(path) : onChoose(path)}>
              {name}{attached ? " · 연결됨" : ""}
            </Button>
          </li>;
        })}
      </ul>}
      {data?.truncated && <p className="ss-db__warning">폴더 항목 일부만 표시합니다.</p>}
    </Dialog>
  );
}
