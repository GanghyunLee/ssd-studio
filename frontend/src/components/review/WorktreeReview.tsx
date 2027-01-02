import { startRead } from "../../state/startRead";
import { FileDiff, MessageSquare, Paperclip, RotateCw, X } from "lucide-react";
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import type { Project, ReviewComment, Workspace, WorkspaceChanges } from "../../api";
import { useApi } from "../../state/StudioContext";
import { useReviewTarget } from "../agent/reviewTarget";
import { workspaceLabel } from "../projects/workspaceLabel";
import { Button, IconButton } from "../ui/Button";
import { ConfirmDialog, Dialog } from "../ui/Dialog";
import { InlineError } from "../ui/Feedback";
import { LoadingBlock } from "../ui/Spinner";
import { ReviewCommentDialog, ReviewComments, type CommentEditor } from "./ReviewComments";
import { ReviewDiff } from "./ReviewDiff";
import { reviewAttachment, reviewLineLabel } from "./reviewText";

type ReviewView = "files" | "comments";

interface AttachmentPreview {
  key: string;
  label: string;
  text: string;
  invalid?: boolean;
}

export function WorktreeReview({ project, workspace, onClose }: {
  project: Project;
  workspace: Workspace;
  onClose: () => void;
}) {
  const api = useApi();
  const projectId = project.id;
  const workspaceId = workspace.id;
  const activeTarget = useReviewTarget();
  const target = activeTarget?.projectId === projectId && activeTarget.workspaceId === workspaceId ? activeTarget : null;
  const [changes, setChanges] = useState<WorkspaceChanges | null>(null);
  const [loadError, setLoadError] = useState<unknown>(null);
  const [loading, setLoading] = useState(true);
  const [revision, setRevision] = useState(0);
  const [view, setView] = useState<ReviewView>("files");
  const [path, setPath] = useState<string | null>(null);
  const [filter, setFilter] = useState("");
  const [editor, setEditor] = useState<CommentEditor | null>(null);
  const [deleting, setDeleting] = useState<ReviewComment | null>(null);
  const [selected, setSelected] = useState<ReadonlySet<string>>(() => new Set());
  const [preview, setPreview] = useState<AttachmentPreview | null>(null);
  const [attachError, setAttachError] = useState(false);
  const [attached, setAttached] = useState(0);
  const heading = useRef<HTMLHeadingElement>(null);
  const previewText = useRef<HTMLTextAreaElement>(null);

  const comments = changes?.comments ?? [];
  const selectedComments = comments.filter((comment) => selected.has(comment.id));
  const targetChanged = preview !== null && target?.key !== preview.key;
  if (targetChanged && !preview.invalid) setPreview({ ...preview, invalid: true });

  useLayoutEffect(() => {
    heading.current?.focus({ preventScroll: true });
  }, []);

  useEffect(() => startRead(
    (signal) => api.getWorkspaceChanges(projectId, workspaceId, signal),
    (result) => {
      setChanges(result);
      setLoading(false);
    },
    (error) => {
      setLoadError(error);
      setLoading(false);
    },
  ), [api, projectId, workspaceId, revision]);

  function reload() {
    setLoadError(null);
    setLoading(true);
    setRevision((previous) => previous + 1);
  }

  async function saveComment(body: string) {
    if (!editor) return;
    if (editor.kind === "new") {
      const comment = await api.createReviewComment(projectId, workspaceId, { ...editor.anchor, body });
      setChanges((previous) => previous && { ...previous, comments: [...previous.comments, comment] });
    } else {
      const comment = await api.updateReviewComment(projectId, workspaceId, editor.anchor.id, body);
      setChanges((previous) => previous && {
        ...previous, comments: previous.comments.map((entry) => entry.id === comment.id ? comment : entry),
      });
    }
    setEditor(null);
  }

  async function deleteComment(comment: ReviewComment) {
    await api.deleteReviewComment(projectId, workspaceId, comment.id);
    setChanges((previous) => previous && {
      ...previous, comments: previous.comments.filter((entry) => entry.id !== comment.id),
    });
    setSelected((previous) => {
      const next = new Set(previous);
      next.delete(comment.id);
      return next;
    });
  }

  function toggleComment(id: string) {
    setAttached(0);
    setSelected((previous) => {
      const next = new Set(previous);
      if (!next.delete(id)) next.add(id);
      return next;
    });
  }

  function openPreview() {
    if (!target || selectedComments.length === 0) return;
    setAttachError(false);
    setPreview({ key: target.key, label: target.label, text: reviewAttachment(selectedComments) });
  }

  function confirmAttachment() {
    if (!preview || preview.invalid || !target || target.key !== preview.key) return;
    if (target.append(preview.text)) {
      setAttached(selectedComments.length);
      setSelected(new Set());
      setPreview(null);
    } else {
      setAttachError(true);
    }
  }

  const allSelected = comments.length > 0 && selectedComments.length === comments.length;

  return (
    <section
      id="ss-worktree-review"
      className="ss-review"
      aria-labelledby="ss-worktree-review-title"
      onKeyDown={(event) => {
        if (event.key !== "Escape" || event.defaultPrevented || event.nativeEvent.isComposing || event.keyCode === 229) return;
        if (filter && event.target instanceof HTMLInputElement && event.target.type === "search") {
          event.preventDefault();
          event.stopPropagation();
          setFilter("");
          return;
        }
        event.preventDefault();
        event.stopPropagation();
        onClose();
      }}
    >
      <header className="ss-review__header">
        <FileDiff size={17} aria-hidden />
        <h2 id="ss-worktree-review-title" ref={heading} tabIndex={-1}>변경분 검토</h2>
        <span className="ss-review__scope ss-truncate" title={workspace.path}>{workspaceLabel(workspace)}</span>
        {changes?.head && <code className="ss-review__head" title={changes.head}>HEAD {changes.head.slice(0, 7)}</code>}
        <IconButton size="sm" label="변경분 새로고침" icon={<RotateCw size={15} aria-hidden />} disabled={loading} onClick={reload} />
        <IconButton size="sm" label="변경분 검토 닫기" icon={<X size={17} aria-hidden />} onClick={onClose} />
      </header>
      <div className="ss-review__nav" role="group" aria-label="변경분 보기">
        <Button
          size="sm" variant="ghost" icon={<FileDiff size={14} aria-hidden />}
          aria-pressed={view === "files"} onClick={() => setView("files")}
        >
          변경 파일{changes && <span className="ss-review__count">{changes.files.length}</span>}
        </Button>
        <Button
          size="sm" variant="ghost" icon={<MessageSquare size={14} aria-hidden />}
          aria-pressed={view === "comments"} onClick={() => setView("comments")}
        >
          코멘트{changes && <span className="ss-review__count">{comments.length}</span>}
        </Button>
      </div>
      {loadError != null && (
        <div className="ss-review__feedback">
          <InlineError title="변경분을 불러오지 못했습니다" error={loadError} onRetry={reload} />
        </div>
      )}
      <div className="ss-review__body" aria-busy={loading}>
        {changes
          ? view === "files"
            ? <ReviewDiff files={changes.files} path={path} filter={filter} comments={comments} loading={loading}
                onFilter={setFilter} onSelectFile={setPath} onAddComment={(anchor) => setEditor({ kind: "new", anchor })} />
            : <ReviewComments comments={comments} selected={selected} loading={loading} onToggle={toggleComment}
                onEdit={(anchor) => setEditor({ kind: "edit", anchor })} onDelete={setDeleting} />
          : loading && <LoadingBlock>변경분을 불러오는 중…</LoadingBlock>}
      </div>
      {view === "comments" && comments.length > 0 && (
        <footer className="ss-review__footer">
          <Button size="sm" variant="ghost" onClick={() => {
            setAttached(0);
            setSelected(new Set(allSelected ? [] : comments.map(({ id }) => id)));
          }}>
            {allSelected ? "전체 선택 해제" : "전체 선택"}
          </Button>
          <span className="ss-muted">{selectedComments.length}개 선택</span>
          <Button size="sm" variant="primary" icon={<Paperclip size={14} aria-hidden />}
            disabled={loading || !target || selectedComments.length === 0} onClick={openPreview}>
            첨부 미리보기
          </Button>
          {!target && <p className="ss-review__target-hint">첨부하려면 이 Workspace의 에이전트 대화를 선택하세요.</p>}
          {attached > 0 && <p className="ss-review__target-hint" role="status">코멘트 {attached}개를 대화 초안에 추가했습니다.</p>}
        </footer>
      )}
      {editor && <ReviewCommentDialog editor={editor} onSave={saveComment} onConflict={reload} onClose={() => setEditor(null)} />}
      {deleting && (
        <ConfirmDialog
          title="코멘트 삭제"
          message={<p><strong>{deleting.path}</strong>의 {reviewLineLabel(deleting.side, deleting.line)} 코멘트를 삭제할까요?</p>}
          confirmLabel="삭제"
          tone="danger"
          onConfirm={() => deleteComment(deleting)}
          onClose={() => setDeleting(null)}
        />
      )}
      {preview && (
        <Dialog
          title="첨부 미리보기"
          onClose={() => setPreview(null)}
          initialFocusRef={previewText}
          size="lg"
          footer={
            <>
              <Button variant="ghost" onClick={() => setPreview(null)}>취소</Button>
              <Button variant="primary" disabled={preview.invalid || targetChanged} onClick={confirmAttachment}>초안에 첨부</Button>
            </>
          }
        >
          <div className="ss-review-preview">
            <p><span className="ss-muted">대화 대상</span> <strong>{preview.label}</strong></p>
            <textarea ref={previewText} className="ss-textarea ss-input--mono ss-review-preview__text" aria-label="첨부 내용" readOnly value={preview.text} rows={12} />
            {preview.invalid || targetChanged ? (
              <InlineError error={new Error("대화 대상이 바뀌었습니다. 미리보기를 다시 여세요.")} />
            ) : attachError && <InlineError error={new Error("초안에 첨부하지 못했습니다. 선택한 코멘트와 대상 대화를 확인하세요.")} />}
          </div>
        </Dialog>
      )}
    </section>
  );
}
