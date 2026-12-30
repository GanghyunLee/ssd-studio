import { act, fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it, vi } from "vitest";
import { ConfirmDialog, Dialog } from "./Dialog";
import { MenuButton } from "./Menu";

it("skips hidden and programmatic targets and leaves IME cancellation to the editor", async () => {
  const user = userEvent.setup();
  const close = vi.fn();
  render(<Dialog title="이름 변경" onClose={close}>
    <div hidden><button>숨김</button></div>
    <button tabIndex={-1}>비활성 탭</button>
    <input aria-label="이름" />
    <button disabled>저장</button>
  </Dialog>);

  const input = screen.getByRole("textbox");
  expect(input).toHaveFocus();
  fireEvent.keyDown(input, { key: "Escape", isComposing: true });
  expect(close).not.toHaveBeenCalled();
  await user.tab();
  expect(screen.getByRole("button", { name: "닫기" })).toHaveFocus();
  await user.tab({ shift: true });
  expect(input).toHaveFocus();
  await user.keyboard("{Escape}");
  expect(close).toHaveBeenCalledOnce();
});

it("includes the last disclosure in the focus loop and skips its collapsed contents", async () => {
  const user = userEvent.setup();
  render(<Dialog title="설정" onClose={vi.fn()}>
    <button>업데이트 확인</button>
    <details><summary>로드맵</summary><button>단계 보기</button></details>
  </Dialog>);
  const summary = screen.getByText("로드맵");
  const close = screen.getByRole("button", { name: "닫기" });
  await user.tab();
  expect(summary).toHaveFocus();
  await user.tab();
  expect(close).toHaveFocus();
  await user.tab({ shift: true });
  expect(summary).toHaveFocus();
  await user.click(summary);
  await user.tab();
  expect(screen.getByRole("button", { name: "단계 보기" })).toHaveFocus();
  await user.tab();
  expect(close).toHaveFocus();
});

it("returns focus to the parent dialog when a reload removes the opener", () => {
  function Dashboard({ query, refreshed }: { query: boolean; refreshed: boolean }) {
    return <Dialog title="디스크 목록" onClose={vi.fn()}>
      {!refreshed && <button>SSH로 로그인해 조회</button>}
      {query && <Dialog title="SSH로 디스크 조회" onClose={vi.fn()} />}
    </Dialog>;
  }
  const { rerender } = render(<Dashboard query={false} refreshed={false} />);
  expect(screen.getByText("SSH로 로그인해 조회")).toHaveFocus();
  rerender(<Dashboard query refreshed={false} />);
  rerender(<Dashboard query refreshed />);
  rerender(<Dashboard query={false} refreshed />);
  expect(screen.getByRole("dialog", { name: "디스크 목록" })).toHaveFocus();
});

it("keeps focus in a pending confirmation and restores navigation on failure", async () => {
  const user = userEvent.setup();
  const close = vi.fn();
  let fail!: (reason: Error) => void;
  const pending = new Promise<void>((_, reject) => { fail = reject; });
  render(<ConfirmDialog title="삭제" message="test" tone="danger" onClose={close}
    onConfirm={() => pending} confirmLabel="삭제" />);
  expect(screen.getByRole("button", { name: "취소" })).toHaveFocus();
  await user.click(screen.getByRole("button", { name: "삭제" }));
  const dialog = screen.getByRole("dialog");
  await user.click(dialog.parentElement!);
  expect(dialog).toHaveFocus();
  await user.tab();
  expect(dialog).toHaveFocus();
  await user.keyboard("{Escape}");
  expect(close).not.toHaveBeenCalled();
  await act(async () => fail(new Error("access denied")));
  expect(screen.getByRole("alert")).toHaveTextContent("access denied");
  await user.tab();
  expect(screen.getByRole("button", { name: "닫기" })).toHaveFocus();
});

it("closes an empty menu before its dialog and tabs from the trigger", async () => {
  const user = userEvent.setup();
  const close = vi.fn();
  const getSections = vi.fn(() => []);
  render(<Dialog title="선택" onClose={close}>
    <MenuButton label="메뉴" getSections={getSections}>메뉴</MenuButton>
    <button>다음</button>
  </Dialog>);
  const button = screen.getByRole("button", { name: "메뉴" });
  expect(getSections).not.toHaveBeenCalled();
  await user.click(button);
  expect(getSections).toHaveBeenCalled();
  expect(screen.getByRole("menu")).toHaveFocus();
  await user.keyboard("{Escape}");
  expect(close).not.toHaveBeenCalled();
  expect(button).toHaveFocus();
  await user.click(button);
  await user.tab();
  expect(screen.getByRole("button", { name: "다음" })).toHaveFocus();
});
