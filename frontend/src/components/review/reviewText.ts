import type { ChangeFile, CreateReviewCommentInput, DiffLine, ReviewComment } from "../../api";

export const diffPrefix = { add: "+", delete: "-", context: " " } as const;
const sideLabel = { add: "추가", delete: "삭제" } as const;

export function reviewLineLabel(side: ReviewComment["side"], line: number): string {
  return `${sideLabel[side]} 줄 ${line}`;
}

export function reviewAnchor(file: ChangeFile, index: number): Omit<CreateReviewCommentInput, "body"> | null {
  const row = file.lines[index];
  if (!row || (row.kind !== "add" && row.kind !== "delete")) return null;
  const line = row.kind === "add" ? row.new_line : row.old_line;
  if (line === null) return null;

  let start = index;
  let end = index;
  while (start > Math.max(0, index - 2) && file.lines[start - 1]?.kind !== "hunk") start--;
  while (end < Math.min(file.lines.length - 1, index + 2) && file.lines[end + 1]?.kind !== "hunk") end++;
  const context = file.lines.slice(start, end + 1).map(contextLine).join("\n");

  return { path: file.path, side: row.kind, line, text: row.text, context };
}

function contextLine(line: DiffLine): string {
  return line.kind === "hunk" ? line.text : diffPrefix[line.kind] + line.text;
}

export function reviewAttachment(comments: readonly ReviewComment[]): string {
  const entries = comments.map(({ path, side, line, stale, context, body }) => [
    `${path} · ${reviewLineLabel(side, line)} · ${stale ? "이전 변경분" : "현재 변경분"}`,
    context.split("\n").map((row) => `    ${row}`).join("\n"),
    body,
  ].join("\n\n"));
  return ["Worktree 검토 코멘트", ...entries].join("\n\n");
}
