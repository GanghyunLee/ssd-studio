import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useLayoutEffect, useState } from "react";
import { describe, expect, it, vi } from "vitest";
import type { ChangeFile, CreateReviewCommentInput, ReviewComment, WorkspaceChanges } from "../../api";
import { Terminal as FakeXTerm } from "../../test/fakeXterm";
import {
  FakeWebSocket, jsonResponse, projectFixture, renderStudio, terminalFixture, workspaceFixture,
} from "../../test/harness";
import { ReviewTargetProvider, useReviewDraft } from "../agent/reviewTarget";
import { AppShell } from "../layout/AppShell";
import { WorktreeReview } from "./WorktreeReview";

vi.mock("@xterm/xterm", () => import("../../test/fakeXterm"));
vi.mock("@xterm/addon-fit", () => import("../../test/fakeXterm"));
vi.mock("@xterm/addon-web-links", () => import("../../test/fakeXterm"));

const project = projectFixture();
const main = workspaceFixture();
const feature = workspaceFixture({ id: "w2", kind: "worktree", branch: "feature/x", is_main: false });
const changesPath = "/api/studio/projects/p1/workspaces/w1/changes";
const sourceFile: ChangeFile = {
  path: "src/io.c",
  status: "modified",
  reason: null,
  lines: [
    { kind: "hunk", old_line: null, new_line: null, text: "@@ -5,4 +5,4 @@" },
    { kind: "context", old_line: 5, new_line: 5, text: "read()" },
    { kind: "delete", old_line: 6, new_line: null, text: "old()" },
    { kind: "add", old_line: null, new_line: 6, text: "new()" },
    { kind: "context", old_line: 7, new_line: 7, text: "reset()" },
    { kind: "context", old_line: 8, new_line: 8, text: "close()" },
    { kind: "hunk", old_line: null, new_line: null, text: "@@ -42,1 +42,2 @@" },
    { kind: "context", old_line: 42, new_line: 42, text: "finish()" },
    { kind: "add", old_line: null, new_line: 43, text: "cleanup()" },
  ],
};
const comments: ReviewComment[] = [
  {
    id: "c1", path: sourceFile.path, side: "add", line: 6, text: "new()",
    context: " read()\n-old()\n+new()\n reset()\n close()", body: "반환 값을 확인해 주세요.", stale: false,
  },
  {
    id: "c2", path: "src/removed.c", side: "delete", line: 12, text: "fallback()",
    context: "-fallback()", body: "이전 동작도 확인해 주세요.", stale: true,
  },
];

function snapshot(files = [sourceFile], entries: ReviewComment[] = []): WorkspaceChanges {
  return { head: main.head, files, comments: entries };
}

function review() {
  return <WorktreeReview project={project} workspace={main} onClose={vi.fn()} />;
}

async function showComments(user: ReturnType<typeof userEvent.setup>) {
  await user.click(await screen.findByRole("button", { name: /^코멘트/ }));
}

const provider = { id: "claude", kind: "claude", available: true, label: "Claude" };

function Draft({ session, wrongWorkspace }: { session: string; wrongWorkspace: boolean }) {
  const { composerDraft, setReady } = useReviewDraft(wrongWorkspace ? feature : main, provider, session, true);
  useLayoutEffect(() => setReady(true), [setReady]);
  return <textarea aria-label="대화 초안" value={composerDraft?.value ?? ""} onChange={(event) => composerDraft?.onChange(event.target.value)} />;
}

function ReviewWithDraft({ onReveal }: { onReveal: () => void }) {
  const [session, setSession] = useState("s1");
  const [wrongWorkspace, setWrongWorkspace] = useState(true);
  return (
    <ReviewTargetProvider onReveal={onReveal}>
      <button type="button" onClick={() => setWrongWorkspace((previous) => !previous)}>대상 Workspace 변경</button>
      <button type="button" onClick={() => setSession((previous) => previous === "s1" ? "s2" : "s1")}>대화 변경</button>
      <Draft session={session} wrongWorkspace={wrongWorkspace} />
      {review()}
    </ReviewTargetProvider>
  );
}

describe("Worktree review", () => {
  it("filters changed paths and restores the selected file when the filter is cleared", async () => {
    const user = userEvent.setup();
    renderStudio(review(), { routes: {
      ["GET " + changesPath]: snapshot([sourceFile, { ...sourceFile, path: "docs/notes.md" }]),
    } });
    const files = within(await screen.findByRole("navigation", { name: "변경 파일" }));
    await user.click(files.getByText("docs/notes.md"));
    const search = screen.getByRole("searchbox", { name: "변경 파일 경로 검색" });
    await user.type(search, "SRC/");
    expect(screen.getByRole("heading", { name: "src/io.c" })).toBeInTheDocument();
    expect(files.queryByText("docs/notes.md")).toBeNull();
    await user.clear(search);
    await user.type(search, "missing");
    expect(screen.getByText("검색과 일치하는 파일이 없습니다")).toBeInTheDocument();
    await user.keyboard("{Escape}");
    expect(search).toHaveValue("");
    expect(screen.getByRole("heading", { name: "docs/notes.md" })).toBeInTheDocument();
  });

  it("saves a line comment on Ctrl+Enter only after IME composition", async () => {
    const { calls } = renderStudio(review(), { routes: {
      ["GET " + changesPath]: snapshot(),
      ["POST " + changesPath + "/comments"]: comments[0],
    } });
    fireEvent.click(await screen.findByRole("button", { name: "추가 줄 6에 코멘트 추가" }));
    const input = screen.getByRole("textbox", { name: "코멘트" });
    fireEvent.change(input, { target: { value: "확인" } });
    fireEvent.keyDown(input, { key: "Enter", ctrlKey: true, isComposing: true });
    expect(calls.some((call) => call.method === "POST")).toBe(false);
    fireEvent.keyDown(input, { key: "Enter", ctrlKey: true });
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(calls.filter((call) => call.method === "POST")).toHaveLength(1);
  });

  it("renders diff coordinates and file status, then creates, edits and deletes a comment", async () => {
    const user = userEvent.setup();
    const create = ({ body }: { body: CreateReviewCommentInput }) => ({ ...body, id: "created", stale: false });
    const { calls } = renderStudio(review(), { routes: {
      [`GET ${changesPath}`]: snapshot([
        sourceFile,
        { path: "build/blob.bin", status: "added", reason: "binary", lines: [] },
        { path: "src/legacy.c", status: "deleted", reason: "empty_file", lines: [] },
      ]),
      [`POST ${changesPath}/comments`]: create,
      [`PATCH ${changesPath}/comments/created`]: { ...comments[0], id: "created", body: "확인 완료" },
      [`DELETE ${changesPath}/comments/created`]: jsonResponse(undefined, 204),
    } });

    const add = await screen.findByRole("button", { name: "추가 줄 6에 코멘트 추가" });
    expect(add.closest("tr")?.cells[1]).toBeEmptyDOMElement();
    expect(add.closest("tr")?.cells[2]).toHaveTextContent("6");
    const remove = screen.getByRole("button", { name: "삭제 줄 6에 코멘트 추가" });
    expect(remove.closest("tr")?.cells[1]).toHaveTextContent("6");
    expect(remove.closest("tr")?.cells[2]).toBeEmptyDOMElement();
    const files = within(screen.getByRole("navigation", { name: "변경 파일" }));
    await user.click(files.getByRole("button", { name: /추가.*build\/blob\.bin/ }));
    expect(screen.getByText("바이너리 파일입니다.")).toBeInTheDocument();
    await user.click(files.getByRole("button", { name: /삭제.*legacy\.c/ }));
    expect(screen.getByText("빈 파일입니다.")).toBeInTheDocument();
    await user.click(files.getByRole("button", { name: /수정.*io\.c/ }));
    await user.click(screen.getByRole("button", { name: "추가 줄 6에 코멘트 추가" }));
    const editor = within(screen.getByRole("dialog", { name: "줄 코멘트 추가" }));
    expect(editor.getByRole("textbox", { name: "코멘트" })).toHaveFocus();
    await user.type(editor.getByRole("textbox"), comments[0]!.body);
    await user.click(editor.getByRole("button", { name: "저장" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(calls.find((call) => call.method === "POST" && call.path === `${changesPath}/comments`)?.body).toEqual({
      path: sourceFile.path, side: "add", line: 6, text: "new()", context: comments[0]!.context, body: comments[0]!.body,
    });
    expect(screen.getByRole("button", { name: "추가 줄 6에 코멘트 추가 (코멘트 1개)" })).toBeInTheDocument();

    await showComments(user);
    expect(screen.getByText(comments[0]!.body)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "코멘트 수정" }));
    const edit = within(screen.getByRole("dialog", { name: "코멘트 수정" }));
    await user.clear(edit.getByRole("textbox"));
    await user.type(edit.getByRole("textbox"), "확인 완료");
    await user.click(edit.getByRole("button", { name: "저장" }));
    expect(await screen.findByText("확인 완료")).toBeInTheDocument();
    expect(calls.find((call) => call.method === "PATCH")?.body).toEqual({ body: "확인 완료" });
    await user.click(screen.getByRole("button", { name: "코멘트 삭제" }));
    await user.click(within(screen.getByRole("dialog", { name: "코멘트 삭제" })).getByRole("button", { name: "삭제" }));
    expect(await screen.findByText("검토 코멘트가 없습니다")).toBeInTheDocument();
    expect(calls.find((call) => call.method === "DELETE")?.path).toBe(`${changesPath}/comments/created`);
  });

  it("refreshes after a stale anchor rejection and keeps the comment text available", async () => {
    const user = userEvent.setup();
    const load = vi.fn().mockReturnValueOnce(snapshot()).mockReturnValue(snapshot([], [comments[1]!]));
    const { calls } = renderStudio(review(), { routes: {
      [`GET ${changesPath}`]: load,
      [`POST ${changesPath}/comments`]: jsonResponse({ error: {
        code: "stale_review_comment", message: "검토 대상 줄이 바뀌었다.",
      } }, 409),
    } });

    await user.click(await screen.findByRole("button", { name: "추가 줄 43에 코멘트 추가" }));
    const editor = within(screen.getByRole("dialog", { name: "줄 코멘트 추가" }));
    await user.type(editor.getByRole("textbox"), "남은 메모");
    await user.click(editor.getByRole("button", { name: "저장" }));
    expect(await editor.findByRole("alert")).toHaveTextContent("대상 줄이 바뀌었습니다");
    expect(editor.getByRole("textbox")).toHaveValue("남은 메모");
    expect(editor.getByRole("button", { name: "저장" })).toBeDisabled();
    expect(load).toHaveBeenCalledTimes(2);
    expect(calls.find((call) => call.method === "POST")?.body).toMatchObject({
      line: 43, context: " finish()\n+cleanup()",
    });
    await user.keyboard("{Escape}");
    expect(await screen.findByText("변경된 파일이 없습니다")).toBeInTheDocument();
    await showComments(user);
    expect(screen.getByText("이전 변경분")).toBeInTheDocument();
  });

  it("previews selected current and stale comments and requires a fresh confirmation after a target change", async () => {
    const user = userEvent.setup();
    const reveal = vi.fn();
    const { calls } = renderStudio(<ReviewWithDraft onReveal={reveal} />, {
      routes: { [`GET ${changesPath}`]: snapshot([sourceFile], comments) },
    });

    await showComments(user);
    await user.click(screen.getByRole("button", { name: "전체 선택" }));
    expect(screen.getByText("2개 선택")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "첨부 미리보기" })).toBeDisabled();
    await user.click(screen.getByRole("button", { name: "대상 Workspace 변경" }));
    const draft = screen.getByRole<HTMLTextAreaElement>("textbox", { name: "대화 초안" });
    await user.type(draft, "기존 초안");
    await user.click(screen.getByRole("button", { name: "첨부 미리보기" }));
    const preview = within(screen.getByRole("dialog", { name: "첨부 미리보기" }));
    expect(preview.getByText("main · Claude · 대화 s1")).toBeInTheDocument();
    const text = preview.getByRole<HTMLTextAreaElement>("textbox", { name: "첨부 내용" }).value;
    expect(text).toContain("src/io.c · 추가 줄 6 · 현재 변경분");
    expect(text).toContain("src/removed.c · 삭제 줄 12 · 이전 변경분");
    expect(text).toContain("-fallback()");
    expect(text).toContain(comments[1]!.body);
    expect(draft).toHaveValue("기존 초안");
    expect(reveal).not.toHaveBeenCalled();

    const switchConversation = screen.getByRole("button", { name: "대화 변경" });
    fireEvent.click(switchConversation);
    expect(preview.getByRole("alert")).toHaveTextContent("대화 대상이 바뀌었습니다");
    expect(preview.getByRole("button", { name: "초안에 첨부" })).toBeDisabled();
    fireEvent.click(switchConversation);
    expect(preview.getByRole("button", { name: "초안에 첨부" })).toBeDisabled();

    await user.click(preview.getByRole("button", { name: "취소" }));
    await user.click(screen.getByRole("button", { name: "첨부 미리보기" }));
    expect(reveal).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "초안에 첨부" }));
    expect(draft).toHaveValue(`기존 초안\n\n${text}`);
    expect(reveal).toHaveBeenCalledTimes(1);
    expect(calls.every((call) => call.method === "GET")).toBe(true);
  });

  it("preserves the running terminal and discards pending changes when switching workspaces", async () => {
    const user = userEvent.setup();
    FakeXTerm.reset();
    FakeWebSocket.reset();
    window.localStorage.setItem("ssd-studio.selection", JSON.stringify({ projectId: project.id, workspaceId: main.id }));
    let resolveMain!: (value: WorkspaceChanges) => void;
    const pending = new Promise<WorkspaceChanges>((resolve) => { resolveMain = resolve; });
    const { calls, container } = renderStudio(<AppShell />, { routes: {
      "GET /api/studio/projects": [project],
      "GET /api/studio/projects/p1/workspaces": [main, feature],
      "GET /api/studio/terminals": [terminalFixture()],
      [`GET ${changesPath}`]: () => pending,
      "GET /api/studio/projects/p1/workspaces/w2/changes": snapshot([], comments),
    } });
    const terminal = await screen.findByRole("tab", { name: /PowerShell/ });
    const sockets = () => FakeWebSocket.instances.filter((socket) => socket.url.endsWith("/terminals/t1/ws"));
    await waitFor(() => expect(sockets()).toHaveLength(1));
    const [socket] = sockets();
    act(() => socket!.open());
    const xterm = FakeXTerm.last();

    const toggle = await screen.findByRole("button", { name: "변경분" });
    await user.click(toggle);
    expect(screen.getByRole("heading", { name: "변경분 검토" })).toHaveFocus();
    expect(container.querySelector(".ss-terminals")).toHaveAttribute("inert");
    expect(terminal).toBeInTheDocument();
    expect(xterm.disposed).toBe(false);
    expect(socket!.readyState).toBe(1);

    await user.click(screen.getByRole("button", { name: "feature/x worktree" }));
    expect(screen.queryByRole("region", { name: "변경분 검토" })).not.toBeInTheDocument();
    const mainRequest = calls.find((call) => call.path === changesPath);
    expect(mainRequest?.signal?.aborted).toBe(true);
    await user.click(toggle);
    await act(async () => resolveMain(snapshot()));
    expect(await screen.findByText("변경된 파일이 없습니다")).toBeInTheDocument();
    expect(screen.queryByText("src/io.c")).not.toBeInTheDocument();
    await user.keyboard("{Escape}");
    expect(toggle).toHaveFocus();
    expect(container.querySelector(".ss-terminals")).not.toHaveAttribute("inert");
    expect(FakeXTerm.last()).toBe(xterm);
    expect(sockets()).toEqual([socket]);
  });
});
