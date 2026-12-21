import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { expect, it, vi } from "vitest";
import { renderStudio } from "../../test/harness";
import { WorkspaceFileEditor } from "./WorkspaceFileEditor";

it("previews the current Markdown draft and keeps the view and source for each tab", async () => {
  const user = userEvent.setup();
  const markdownPath = "docs/Guide.MD";
  const textPath = "notes.txt";
  const paths = [markdownPath, textPath];
  const initialMarkdown = "# Guide";
  const draft = [
    "# Updated guide",
    "",
    "- **Build** the project",
    "- [Read the docs](https://example.com/docs)",
    "",
    "```sh",
    "cmake --build build",
    "```",
    "",
    "<em>Literal HTML</em>",
  ].join("\n");
  const fileEndpoint = "/api/studio/projects/p1/workspaces/w1/file";
  const onSaved = vi.fn();

  function Editor() {
    const [activePath, setActivePath] = useState(markdownPath);
    return <WorkspaceFileEditor tabs={{ projectId: "p1", workspaceId: "w1", activePath, paths }}
      visible onSelect={setActivePath} onClose={() => {}} onReturn={() => {}} onSaved={onSaved} />;
  }

  const { calls } = renderStudio(<Editor />, { routes: {
    [`GET ${fileEndpoint}`]: ({ url }: { url: URL }) => {
      const path = url.searchParams.get("path");
      return { path, text: path === markdownPath ? initialMarkdown : "plain text", version: "v1" };
    },
    [`PUT ${fileEndpoint}`]: { path: markdownPath, text: draft, version: "v2" },
  } });

  const source = await screen.findByRole("textbox", { name: "파일 내용" });
  expect(source).toHaveValue(initialMarkdown);
  const toggle = screen.getByRole("button", { name: "미리보기", pressed: false });
  fireEvent.change(source, { target: { value: draft } });
  toggle.focus();
  await user.keyboard(" ");

  expect(toggle).toHaveFocus();
  expect(toggle).toHaveAttribute("aria-pressed", "true");
  const preview = screen.getByRole("region", { name: "Markdown 미리보기" });
  expect(toggle).toHaveAttribute("aria-controls", preview.id);
  expect(within(preview).getByRole("heading", { name: "Updated guide" })).toBeVisible();
  expect(within(preview).getByRole("list")).toHaveTextContent("Build the project");
  expect(within(preview).getByRole("link", { name: "Read the docs" })).toHaveAttribute("href", "https://example.com/docs");
  expect(within(preview).getByText("cmake --build build", { selector: "code" })).toBeVisible();
  expect(within(preview).getByText("<em>Literal HTML</em>")).toBeVisible();
  expect(screen.queryByRole("textbox", { name: "파일 내용" })).not.toBeInTheDocument();
  expect(onSaved).not.toHaveBeenCalled();

  await user.click(screen.getByRole("tab", { name: textPath }));
  expect(screen.getByRole("textbox", { name: "파일 내용" })).toHaveValue("plain text");
  expect(screen.queryByRole("button", { name: "미리보기" })).not.toBeInTheDocument();
  await user.click(screen.getByRole("tab", { name: "Guide.MD" }));
  expect(screen.getByRole("region", { name: "Markdown 미리보기" })).toBe(preview);

  await user.keyboard("{Control>}s{/Control}");
  await waitFor(() => expect(onSaved).toHaveBeenCalledTimes(1));
  expect(calls.find((call) => call.method === "PUT" && call.path === fileEndpoint)?.body)
    .toEqual({ text: draft, version: "v1" });

  await user.click(toggle);
  expect(screen.getByRole("textbox", { name: "파일 내용" })).toBe(source);
  expect(source).toHaveValue(draft);
  expect(screen.queryByRole("region", { name: "Markdown 미리보기" })).not.toBeInTheDocument();
});
