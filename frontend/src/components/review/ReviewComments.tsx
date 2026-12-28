import { MessageSquare, Pencil, Trash2 } from "lucide-react";
import { useRef, useState, type FormEvent } from "react";
import { ApiError, type CreateReviewCommentInput, type ReviewComment } from "../../api";
import { Button, IconButton } from "../ui/Button";
import { Dialog } from "../ui/Dialog";
import { Badge, EmptyState, InlineError } from "../ui/Feedback";
import { reviewLineLabel } from "./reviewText";

export function ReviewComments({ comments, selected, loading, onToggle, onEdit, onDelete }: {
  comments: ReviewComment[];
  selected: ReadonlySet<string>;
  loading: boolean;
  onToggle: (id: string) => void;
  onEdit: (comment: ReviewComment) => void;
  onDelete: (comment: ReviewComment) => void;
}) {
  if (comments.length === 0) {
    return (
      <EmptyState
        icon={<MessageSquare size={20} aria-hidden />}
        title="검토 코멘트가 없습니다"
        description="변경 파일에서 추가·삭제 줄 옆의 코멘트 버튼을 누르세요."
      />
    );
  }

  return (
    <div className="ss-review-comments">
      <ul>
        {comments.map((comment) => {
          const line = reviewLineLabel(comment.side, comment.line);
          return (
            <li key={comment.id} className="ss-review-comment">
              <div className="ss-review-comment__header">
                <label className="ss-review-comment__selection">
                  <input
                    type="checkbox"
                    checked={selected.has(comment.id)}
                    onChange={() => onToggle(comment.id)}
                    aria-label={`${comment.path} ${line} ${comment.body} 선택`}
                  />
                  <code title={comment.path}>{comment.path}</code>
                  <span>{line}</span>
                </label>
                {comment.stale && <Badge tone="warning">이전 변경분</Badge>}
                <div className="ss-review-comment__actions">
                  <IconButton size="sm" label="코멘트 수정" icon={<Pencil size={13} aria-hidden />} disabled={loading} onClick={() => onEdit(comment)} />
                  <IconButton size="sm" label="코멘트 삭제" icon={<Trash2 size={13} aria-hidden />} tone="danger" disabled={loading} onClick={() => onDelete(comment)} />
                </div>
              </div>
              <p>{comment.body}</p>
              <details>
                <summary>{comment.stale ? "이전 문맥" : "코드 문맥"}</summary>
                <pre className="ss-review-context">{comment.context}</pre>
              </details>
            </li>
          );
        })}
      </ul>
    </div>
  );
}

export type CommentEditor =
  | { kind: "new"; anchor: Omit<CreateReviewCommentInput, "body"> }
  | { kind: "edit"; anchor: ReviewComment };

export function ReviewCommentDialog({ editor, onSave, onConflict, onClose }: {
  editor: CommentEditor;
  onSave: (body: string) => Promise<void>;
  onConflict: () => void;
  onClose: () => void;
}) {
  const { anchor } = editor;
  const [body, setBody] = useState(editor.kind === "edit" ? editor.anchor.body : "");
  const [busy, setBusy] = useState(false);
  const [conflict, setConflict] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const input = useRef<HTMLTextAreaElement>(null);

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy || conflict || !body.trim()) return;
    setBusy(true);
    setError(null);
    try {
      await onSave(body);
    } catch (caught) {
      if (editor.kind === "new" && caught instanceof ApiError && caught.code === "stale_review_comment") {
        setConflict(true);
        setError(new Error("대상 줄이 바뀌었습니다. 변경분에서 줄을 다시 선택하세요."));
        onConflict();
      } else {
        setError(caught);
      }
    } finally {
      setBusy(false);
    }
  }

  return (
    <Dialog
      title={editor.kind === "edit" ? "코멘트 수정" : "줄 코멘트 추가"}
      onClose={onClose}
      closeDisabled={busy}
      initialFocusRef={input}
      footer={
        <>
          <Button variant="ghost" disabled={busy} onClick={onClose}>{conflict ? "닫기" : "취소"}</Button>
          <Button form="ss-review-comment-form" type="submit" title="저장 (Ctrl+Enter / Cmd+Enter)" variant="primary" busy={busy} disabled={!body.trim() || conflict}>
            저장
          </Button>
        </>
      }
    >
      <form className="ss-dialog-form" id="ss-review-comment-form" onSubmit={(event) => void save(event)}>
        <div className="ss-review-anchor">
          <code>{anchor.path}</code>
          <span>{reviewLineLabel(anchor.side, anchor.line)}</span>
          {editor.kind === "edit" && editor.anchor.stale && <Badge tone="warning">이전 변경분</Badge>}
        </div>
        <pre className="ss-review-context">{anchor.context}</pre>
        <label className="ss-field">
          <span className="ss-field__label">코멘트</span>
          <textarea ref={input} className="ss-textarea" rows={4} value={body} disabled={busy}
            aria-keyshortcuts="Control+Enter Meta+Enter"
            onChange={(event) => setBody(event.target.value)}
            onKeyDown={(event) => {
              if (event.key !== "Enter" || !(event.ctrlKey || event.metaKey)) return;
              if (event.nativeEvent.isComposing || event.keyCode === 229) return;
              event.preventDefault();
              if (!event.repeat) event.currentTarget.form?.requestSubmit();
            }} />
        </label>
        {error != null && <InlineError error={error} />}
      </form>
    </Dialog>
  );
}
