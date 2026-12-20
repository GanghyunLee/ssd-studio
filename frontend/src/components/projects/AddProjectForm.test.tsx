import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { bootstrapFixture, jsonResponse, projectFixture, renderStudio } from "../../test/harness";
import { AddProjectForm } from "./AddProjectForm";

const PICK = "POST /api/studio/dialogs/folder";

function deferred<T>() {
  let resolve: (value: T) => void = () => {};
  const promise = new Promise<T>((done) => {
    resolve = done;
  });
  return { promise, resolve };
}

describe("AddProjectForm folder picker", () => {
  it("opens the picker from the typed folder, stays pending while it is open, then fills the path", async () => {
    const user = userEvent.setup();
    const answer = deferred<unknown>();
    const { calls } = renderStudio(<AddProjectForm onDone={vi.fn()} />, {
      routes: {
        [PICK]: () => answer.promise,
        "POST /api/studio/projects": projectFixture({ id: "p9", name: "fw", path: "D:\\work\\fw" }),
      },
    });

    const path = screen.getByLabelText("폴더 경로");
    await user.type(path, '"D:\\work"');
    const browse = screen.getByRole("button", { name: "찾아보기…" });
    await user.click(browse);

    expect(browse).toBeDisabled();
    expect(browse).toHaveAttribute("aria-busy", "true");
    expect(
      screen.getByText("열린 폴더 선택 창에서 폴더를 고르세요. 아래 '취소'나 Esc를 누르면 그 창이 닫힙니다."),
    ).toBeInTheDocument();
    expect(calls.find((call) => call.path === "/api/studio/dialogs/folder")?.body).toEqual({ initial: "D:\\work" });

    answer.resolve({ path: "D:\\work\\fw" });
    await waitFor(() => expect(path).toHaveValue("D:\\work\\fw"));
    expect(browse).toBeEnabled();
    expect(screen.getByLabelText(/표시 이름/)).toHaveAttribute("placeholder", "fw");
    // Choosing only fills the field; registering is still the user's call.
    expect(calls.some((call) => call.path === "/api/studio/projects" && call.method === "POST")).toBe(false);

    await user.click(screen.getByRole("button", { name: "등록" }));
    await waitFor(() =>
      expect(calls.find((call) => call.method === "POST" && call.path === "/api/studio/projects")?.body).toEqual({
        path: "D:\\work\\fw",
      }),
    );
  });

  it("leaves the field as it was when the picker is cancelled", async () => {
    const user = userEvent.setup();
    const { calls } = renderStudio(<AddProjectForm onDone={vi.fn()} />, { routes: { [PICK]: { path: null } } });

    const browse = screen.getByRole("button", { name: "찾아보기…" });
    await user.click(browse);
    await waitFor(() => expect(browse).toBeEnabled());
    const path = screen.getByLabelText("폴더 경로");
    expect(path).toHaveValue("");
    // An empty field sends no initial folder.
    expect(calls.find((call) => call.path === "/api/studio/dialogs/folder")?.body).toEqual({});

    await user.type(path, "D:\\old");
    await user.click(browse);
    await waitFor(() => expect(calls.filter((call) => call.path === "/api/studio/dialogs/folder")).toHaveLength(2));
    await waitFor(() => expect(browse).toBeEnabled());
    expect(path).toHaveValue("D:\\old");
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("shows a picker error under the path field like other form errors", async () => {
    const user = userEvent.setup();
    renderStudio(<AddProjectForm onDone={vi.fn()} />, {
      routes: {
        [PICK]: () =>
          jsonResponse(
            { error: { code: "dialog_open", message: "폴더 선택 창이 이미 열려 있다. 열린 창에서 폴더를 고르거나 닫은 뒤 다시 시도한다." } },
            409,
          ),
      },
    });

    const path = screen.getByLabelText("폴더 경로");
    await user.type(path, "D:\\work");
    await user.click(screen.getByRole("button", { name: "찾아보기…" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("폴더 선택 창이 이미 열려 있다");
    expect(path).toHaveAttribute("aria-invalid", "true");
    expect(path).toHaveValue("D:\\work");
    expect(screen.getByRole("button", { name: "찾아보기…" })).toBeEnabled();
  });

  it("cannot be submitted while the picker is open; 취소 and Escape close the picker, not the form", async () => {
    const user = userEvent.setup();
    const onDone = vi.fn();
    const { calls } = renderStudio(<AddProjectForm onDone={onDone} />, {
      routes: {
        [PICK]: () => new Promise(() => {}),
        "POST /api/studio/projects": projectFixture({ id: "p9", name: "fw", path: "D:\\work\\fw" }),
      },
    });
    const picks = () => calls.filter((call) => call.path === "/api/studio/dialogs/folder");

    const path = screen.getByLabelText("폴더 경로");
    await user.type(path, "D:\\work\\fw");
    const browse = screen.getByRole("button", { name: "찾아보기…" });
    await user.click(browse);

    expect(screen.getByText(/아래 '취소'나 Esc를 누르면 그 창이 닫힙니다/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "등록" })).toBeDisabled();
    expect(path).toHaveAttribute("readonly");
    path.focus();
    await user.keyboard("{Enter}");
    expect(calls.some((call) => call.method === "POST" && call.path === "/api/studio/projects")).toBe(false);

    // 취소 drops the request (the server then closes its window); the form stays with its value.
    const cancel = screen.getByRole("button", { name: "취소" });
    expect(cancel).toBeEnabled();
    await user.click(cancel);
    expect(picks()[0]?.signal?.aborted).toBe(true);
    await waitFor(() => expect(browse).toBeEnabled());
    expect(onDone).not.toHaveBeenCalled();
    expect(path).toHaveValue("D:\\work\\fw");
    expect(path).not.toHaveAttribute("readonly");
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();

    // Escape does the same while the picker is open…
    await user.click(browse);
    await waitFor(() => expect(picks()).toHaveLength(2));
    path.focus();
    await user.keyboard("{Escape}");
    expect(picks()[1]?.signal?.aborted).toBe(true);
    await waitFor(() => expect(browse).toBeEnabled());
    expect(onDone).not.toHaveBeenCalled();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();

    // …and closes the form again once it is not.
    await user.keyboard("{Escape}");
    expect(onDone).toHaveBeenCalledWith(null);
  });

  it("aborts the picker request when the form goes away", async () => {
    const user = userEvent.setup();
    const { calls, unmount } = renderStudio(<AddProjectForm onDone={vi.fn()} />, {
      routes: { [PICK]: () => new Promise(() => {}) },
    });

    await user.click(screen.getByRole("button", { name: "찾아보기…" }));
    const pick = calls.find((call) => call.path === "/api/studio/dialogs/folder");
    expect(pick?.signal?.aborted).toBe(false);

    unmount();
    expect(pick?.signal?.aborted).toBe(true);
  });

  it("has no browse button when the server is not on Windows", () => {
    const { calls } = renderStudio(<AddProjectForm onDone={vi.fn()} />, {
      routes: {},
      bootstrap: { ...bootstrapFixture, host: { os: "linux", hostname: "lab" } },
    });

    expect(screen.getByLabelText("폴더 경로")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "찾아보기…" })).not.toBeInTheDocument();
    expect(screen.getByText(/탐색기 주소 표시줄이나 '경로로 복사'로 복사한 경로를 붙여넣으세요/)).toBeInTheDocument();
    expect(calls.some((call) => call.path === "/api/studio/dialogs/folder")).toBe(false);
  });
});
