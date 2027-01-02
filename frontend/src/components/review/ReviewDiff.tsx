import { FileDiff, MessageSquarePlus } from "lucide-react";
import type { ChangeFile, CreateReviewCommentInput, ReviewComment } from "../../api";
import { Badge, EmptyState } from "../ui/Feedback";
import { diffPrefix, reviewAnchor, reviewLineLabel } from "./reviewText";

export const FILE_STATUS = {
  added: { label: "추가", mark: "A", tone: "success" },
  modified: { label: "수정", mark: "M", tone: "accent" },
  deleted: { label: "삭제", mark: "D", tone: "danger" },
} as const;

const FILE_REASON: Readonly<Partial<Record<string, string>>> = {
  binary: "바이너리 파일입니다.",
  binary_or_encoding: "UTF-8 텍스트로 읽을 수 없습니다.",
  symlink: "심볼릭 링크입니다.",
  submodule: "Git 서브모듈입니다.",
  nested_repository: "하위 Git 저장소입니다.",
  empty_file: "빈 파일입니다.",
  mode_change: "파일 모드만 변경되었습니다.",
  file_limit: "파일 크기 또는 줄 길이 제한을 초과했습니다.",
  diff_limit: "표시할 변경분의 크기 제한을 초과했습니다.",
  file_changed: "파일을 읽는 동안 변경되었습니다. 새로고침해 주세요.",
  read_error: "파일을 읽을 수 없습니다.",
  path_encoding: "파일 경로를 UTF-8로 읽을 수 없습니다.",
  unsafe_path: "이 경로에서 파일을 읽을 수 없습니다.",
  unsupported_file: "지원되지 않는 파일 형식입니다.",
};

type Anchor = Omit<CreateReviewCommentInput, "body">;

export function ReviewDiff({ files, path, filter, comments, loading, onFilter, onSelectFile, onAddComment }: {
  files: ChangeFile[];
  path: string | null;
  filter: string;
  comments: ReviewComment[];
  loading: boolean;
  onFilter: (filter: string) => void;
  onSelectFile: (path: string) => void;
  onAddComment: (anchor: Anchor) => void;
}) {
  if (files.length === 0) {
    return <EmptyState icon={<FileDiff size={20} aria-hidden />} title="변경된 파일이 없습니다" />;
  }

  const query = filter.trim().toLowerCase();
  const visible = query ? files.filter((entry) => entry.path.toLowerCase().includes(query)) : files;
  const file = visible.find((entry) => entry.path === path) ?? visible[0];
  const counts = new Map<string, number>();
  for (const comment of comments) {
    if (comment.path !== file?.path || comment.stale) continue;
    const key = `${comment.side}:${comment.line}`;
    counts.set(key, (counts.get(key) ?? 0) + 1);
  }

  return (
    <div className="ss-review-diff">
      <nav className="ss-review-files" aria-label="변경 파일">
        <div className="ss-review-files__filter">
          <input type="search" className="ss-input" aria-label="변경 파일 경로 검색"
            placeholder="파일 경로 검색" value={filter} onChange={(event) => onFilter(event.target.value)} />
        </div>
        <ul>
          {visible.map(({ path, status }) => (
            <li key={path}>
              <button
                type="button"
                title={path}
                aria-current={path === file?.path || undefined}
                onClick={() => onSelectFile(path)}
              >
                <Badge tone={FILE_STATUS[status].tone} title={FILE_STATUS[status].label}>
                  <span aria-hidden>{FILE_STATUS[status].mark}</span>
                  <span className="ss-visually-hidden">{FILE_STATUS[status].label}</span>
                </Badge>
                <span className="ss-truncate">{path}</span>
              </button>
            </li>
          ))}
        </ul>
      </nav>
      {!file ? <EmptyState compact title="검색과 일치하는 파일이 없습니다" /> : <div className="ss-review-file">
        <header className="ss-review-file__header">
          <Badge tone={FILE_STATUS[file.status].tone}>{FILE_STATUS[file.status].label}</Badge>
          <h3 title={file.path} className="ss-truncate">{file.path}</h3>
        </header>
        {file.reason ? (
          <EmptyState compact title="줄 단위로 볼 수 없는 파일입니다" description={FILE_REASON[file.reason] ?? file.reason} />
        ) : file.lines.length === 0 ? (
          <EmptyState compact title="표시할 변경 줄이 없습니다" />
        ) : (
          <div key={file.path} className="ss-review-code" role="region" aria-label="파일 변경 내역" tabIndex={0}>
            <table>
              <thead className="ss-visually-hidden">
                <tr><th>코멘트</th><th>이전 줄</th><th>현재 줄</th><th colSpan={2}>내용</th></tr>
              </thead>
              <tbody>
                {file.lines.map((row, index) => {
                  if (row.kind === "hunk") {
                    return <tr key={index} data-kind="hunk"><td colSpan={5}><code>{row.text}</code></td></tr>;
                  }
                  const side = row.kind;
                  const line = side === "add" ? row.new_line : side === "delete" ? row.old_line : null;
                  const label = side !== "context" && line !== null ? reviewLineLabel(side, line) : null;
                  const count = counts.get(`${side}:${line}`) ?? 0;
                  return (
                    <tr key={index} data-kind={row.kind}>
                      <td className="ss-review-code__action">
                        {label && (
                          <button
                            type="button"
                            title={`${label}에 코멘트 추가`}
                            aria-label={`${label}에 코멘트 추가${count ? ` (코멘트 ${count}개)` : ""}`}
                            disabled={loading}
                            data-comments={count > 0 || undefined}
                            onClick={() => {
                              const anchor = reviewAnchor(file, index);
                              if (anchor) onAddComment(anchor);
                            }}
                          >
                            <MessageSquarePlus size={13} aria-hidden />{count > 0 && <span aria-hidden>{count}</span>}
                          </button>
                        )}
                      </td>
                      <td className="ss-review-code__number">{row.old_line}</td>
                      <td className="ss-review-code__number">{row.new_line}</td>
                      <td className="ss-review-code__sign" aria-hidden>{diffPrefix[row.kind]}</td>
                      <td><code>{row.text}</code></td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </div>}
    </div>
  );
}
