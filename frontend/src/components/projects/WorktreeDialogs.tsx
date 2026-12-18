import { useRef, useState, type FormEvent } from "react";
import { ApiError, errorMessage, type Project, type Workspace } from "../../api";
import { API_ERROR_CODES } from "../../api/http";
import { useProjects } from "../../state/projects";
import { useTerminals } from "../../state/terminals";
import { cleanPath } from "../paths";
import { Button } from "../ui/Button";
import { Dialog } from "../ui/Dialog";
import { Field } from "../ui/Field";
import { useNotify } from "../ui/Toasts";
import { workspaceLabel } from "./workspaceLabel";

export interface CreateWorktreeDialogProps {
  project: Project;
  onCreated: (workspace: Workspace) => void;
  onClose: () => void;
}

/** `POST /projects/{id}/worktrees` with a new or an existing branch. */
export function CreateWorktreeDialog({ project, onCreated, onClose }: CreateWorktreeDialogProps) {
  const { createWorktree } = useProjects();
  const [branch, setBranch] = useState("");
  const [newBranch, setNewBranch] = useState(true);
  const [base, setBase] = useState("");
  const [path, setPath] = useState("");
  const [branchError, setBranchError] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const branchRef = useRef<HTMLInputElement>(null);

  async function submit(event: FormEvent) {
    event.preventDefault();
    const name = branch.trim();
    if (!name) {
      setBranchError("브랜치 이름을 입력하세요.");
      branchRef.current?.focus();
      return;
    }
    if (/\s/.test(name)) {
      setBranchError("브랜치 이름에는 공백을 쓸 수 없습니다.");
      branchRef.current?.focus();
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const workspace = await createWorktree(project.id, {
        branch: name,
        new_branch: newBranch,
        ...(newBranch && base.trim() ? { base: base.trim() } : {}),
        ...(cleanPath(path) ? { path: cleanPath(path) } : {}),
      });
      onCreated(workspace);
      onClose();
    } catch (caught) {
      setError(errorMessage(caught));
      setBusy(false);
    }
  }

  return (
    <Dialog
      title="새 Worktree"
      description={
        <>
          <strong>{project.name}</strong>에 Git Worktree를 추가합니다. 같은 저장소의 다른 브랜치를 별도
          폴더에서 동시에 작업할 수 있습니다.
        </>
      }
      onClose={busy ? () => {} : onClose}
      footer={
        <>
          <Button variant="ghost" onClick={onClose} disabled={busy}>
            취소
          </Button>
          <Button variant="primary" type="submit" form="ss-worktree-form" busy={busy}>
            만들기
          </Button>
        </>
      }
    >
      <form id="ss-worktree-form" className="ss-dialog-form" onSubmit={(event) => void submit(event)}>
        <fieldset className="ss-fieldset">
          <legend className="ss-field__label">브랜치</legend>
          <div className="ss-radio-row">
            <label>
              <input type="radio" name="branch-mode" checked={newBranch} onChange={() => setNewBranch(true)} />새 브랜치
              만들기
            </label>
            <label>
              <input type="radio" name="branch-mode" checked={!newBranch} onChange={() => setNewBranch(false)} />
              기존 브랜치 사용
            </label>
          </div>
        </fieldset>
        <Field label={newBranch ? "새 브랜치 이름" : "기존 브랜치 이름"} error={branchError}>
          <input
            ref={branchRef}
            className="ss-input ss-input--mono"
            value={branch}
            onChange={(event) => {
              setBranch(event.target.value);
              setBranchError(null);
            }}
            placeholder={newBranch ? "feature/smart-log" : "release/1.2"}
            spellCheck={false}
            autoComplete="off"
          />
        </Field>
        {newBranch && (
          <Field label="기준" optional hint="비워 두면 현재 HEAD에서 브랜치를 만듭니다.">
            <input
              className="ss-input ss-input--mono"
              value={base}
              onChange={(event) => setBase(event.target.value)}
              placeholder="main, origin/main, 커밋 해시…"
              spellCheck={false}
              autoComplete="off"
            />
          </Field>
        )}
        <Field label="폴더 경로" optional hint="비워 두면 서버가 정한 기본 위치에 만듭니다.">
          <input
            className="ss-input ss-input--mono"
            value={path}
            onChange={(event) => setPath(event.target.value)}
            placeholder="D:\work\firmware-smart-log"
            spellCheck={false}
            autoComplete="off"
          />
        </Field>
        {error && (
          <p className="ss-field__error" role="alert">
            {error}
          </p>
        )}
      </form>
    </Dialog>
  );
}

export interface RemoveWorktreeDialogProps {
  project: Project;
  workspace: Workspace;
  onClose: () => void;
}

/** Running-terminal count in a `worktree_in_use` message ("… 터미널이 2개 있다 …"). */
function countInMessage(message: string): number | null {
  const match = /(\d+)\s*개/.exec(message);
  return match ? Number(match[1]) : null;
}

/**
 * `DELETE /projects/{id}/worktrees/{ws}`. The server refuses while a terminal runs in the worktree
 * (409 `worktree_in_use`: on Windows the shell would keep the folder) unless asked to close that
 * workspace's terminals, and Git refuses a worktree with local changes (then `force` is offered).
 * Git may unregister the worktree yet fail to delete a folder in use: `leftover_path`.
 */
export function RemoveWorktreeDialog({ project, workspace, onClose }: RemoveWorktreeDialogProps) {
  const { removeWorktree } = useProjects();
  const { terminals } = useTerminals();
  const notify = useNotify();
  const [error, setError] = useState<{ message: string; canForce: boolean } | null>(null);
  /** Running terminals the server reported (409), when the local list did not know them yet. */
  const [reportedInUse, setReportedInUse] = useState<number | null>(null);
  const [force, setForce] = useState(false);
  const [busy, setBusy] = useState(false);
  const cancelRef = useRef<HTMLButtonElement>(null);

  const workspaceTerminals = terminals.filter((terminal) => terminal.workspace_id === workspace.id);
  const running = Math.max(
    workspaceTerminals.filter((terminal) => terminal.status === "running").length,
    reportedInUse ?? 0,
  );
  // Exited tabs are closed along with it too, so they do not outlive their folder.
  const closeTerminals = workspaceTerminals.length > 0 || reportedInUse !== null;

  async function confirm() {
    setBusy(true);
    setError(null);
    try {
      const result = await removeWorktree(project.id, workspace.id, { force, closeTerminals });
      if (result.leftover_path) {
        notify.info(`Worktree를 제거했지만 폴더가 남아 있습니다: ${result.leftover_path}`);
      } else if (result.already_removed) {
        notify.info(`${workspaceLabel(workspace)} Worktree는 이미 제거되었습니다.`);
      }
      onClose();
    } catch (caught) {
      if (caught instanceof ApiError && caught.code === API_ERROR_CODES.worktreeInUse) {
        const count = countInMessage(caught.message) ?? Math.max(running, 1);
        setReportedInUse(count);
        setError({ message: `이 Worktree에서 실행 중인 터미널이 ${count}개 있어 제거하지 않았습니다.`, canForce: false });
      } else {
        setError({
          message: errorMessage(caught),
          canForce: caught instanceof ApiError && caught.status === 409,
        });
      }
      setBusy(false);
    }
  }

  const confirmLabel = force ? "강제로 제거" : running > 0 ? "터미널을 닫고 제거" : "제거";

  return (
    <Dialog
      title="Worktree 제거"
      size="sm"
      onClose={busy ? () => {} : onClose}
      initialFocusRef={cancelRef}
      footer={
        <>
          <Button ref={cancelRef} variant="ghost" onClick={onClose} disabled={busy}>
            취소
          </Button>
          <Button variant="danger" busy={busy} onClick={() => void confirm()}>
            {confirmLabel}
          </Button>
        </>
      }
    >
      <div className="ss-confirm__message">
        <p>
          <strong>{workspaceLabel(workspace)}</strong> Worktree를 제거합니다. Worktree 폴더가 삭제되며,
          브랜치는 저장소에 남습니다.
        </p>
        <p className="ss-path-line" title={workspace.path}>
          {workspace.path}
        </p>
        {running > 0 ? (
          <p>
            이 Worktree에서 실행 중인 터미널 {running}개를 함께 닫습니다. 터미널에서 실행 중인 프로그램도
            종료됩니다.
          </p>
        ) : (
          closeTerminals && <p>이 Worktree의 종료된 터미널 탭도 함께 닫습니다.</p>
        )}
      </div>
      {error && (
        <>
          <p className="ss-field__error" role="alert">
            {error.message}
          </p>
          {error.canForce && (
            <label className="ss-check ss-check--danger">
              <input type="checkbox" checked={force} onChange={(event) => setForce(event.target.checked)} />
              강제로 제거 (커밋하지 않은 변경 사항도 함께 삭제됩니다)
            </label>
          )}
        </>
      )}
    </Dialog>
  );
}
