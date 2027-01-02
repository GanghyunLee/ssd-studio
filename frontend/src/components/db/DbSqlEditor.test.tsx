import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { DbSqlEditor } from "./DbSqlEditor";

it("reviews with Ctrl+Enter and discards completions after the SQL changes externally", () => {
  const onEdit = vi.fn();
  const onReview = vi.fn();
  const props = {
    editor: null, hidden: false, locked: false, engine: "mysql" as const,
    names: { current: { tables: [], columns: [] } }, onEdit, onReview,
  };
  const { rerender } = render(<DbSqlEditor {...props} sql="SEL" />);
  const editor = screen.getByRole<HTMLTextAreaElement>("textbox", { name: "SQL" });
  editor.setSelectionRange(3, 3);
  fireEvent.keyDown(editor, { key: " ", ctrlKey: true });
  expect(screen.getByRole("option", { name: /SELECT/ })).toBeVisible();
  fireEvent.keyDown(editor, { key: "Enter", ctrlKey: true });
  expect(onReview).toHaveBeenCalledTimes(1);
  expect(onEdit).not.toHaveBeenCalled();

  fireEvent.keyDown(editor, { key: " ", ctrlKey: true });
  expect(screen.getByRole("listbox")).toBeVisible();
  rerender(<DbSqlEditor {...props} sql="SELECT 1" />);
  expect(screen.queryByRole("listbox")).toBeNull();
  rerender(<DbSqlEditor {...props} sql="SEL" />);
  expect(screen.queryByRole("listbox")).toBeNull();
  fireEvent.keyDown(editor, { key: "Enter" });
  expect(onEdit).not.toHaveBeenCalled();
});
