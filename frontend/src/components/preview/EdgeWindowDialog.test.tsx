import { fireEvent, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { jsonResponse, renderStudio } from "../../test/harness";
import { EdgeWindowDialog } from "./EdgeWindowDialog";

const path = "/api/studio/preview/edge";

function setup(suggestion?: string) {
  const onClose = vi.fn();
  const post = vi.fn(() => jsonResponse(undefined, 204));
  renderStudio(<EdgeWindowDialog suggestion={suggestion} onClose={onClose} />, {
    routes: { ["POST " + path]: post },
  });
  const input = screen.getByRole("textbox", { name: "웹 주소" });
  const submit = screen.getByRole("button", { name: "새 창에서 열기" });
  return { onClose, post, input, submit };
}

afterEach(() => vi.unstubAllEnvs());

describe("EdgeWindowDialog", () => {
  it.each(["https://staging.example.test/app?env=qa#cart", "http://10.1.2.3:4812/", "http://intranet:8080/"])(
    "opens %s in Edge only after user confirmation", async (url) => {
      vi.stubEnv("VITE_SSD_STUDIO_BACKEND_PORT", "4812");
      const { post, input, onClose } = setup(url);
      expect(post).not.toHaveBeenCalled();
      expect(input).toHaveFocus();
      expect(document.querySelector("iframe")).toBeNull();
      await userEvent.setup().keyboard("{Enter}");
      await waitFor(() => expect(onClose).toHaveBeenCalledOnce());
      expect(post).toHaveBeenCalledWith(expect.objectContaining({ body: { url } }));
      expect(JSON.stringify(window.localStorage)).not.toContain(url);
    },
  );

  it("keeps Studio cookies off the local server and allows retry on a launch error", async () => {
    const user = userEvent.setup();
    const { input, post, submit, onClose } = setup();
    const other = window.location.hostname === "localhost" ? "127.0.0.1" : "localhost";
    post.mockReturnValueOnce(jsonResponse({ error: { code: "unavailable", message: "Edge 설치를 확인하세요." } }, 503));
    fireEvent.change(input, { target: { value: "http://" + window.location.hostname + ":4271/app" } });
    expect(screen.getByText(/쿠키 보호/)).toHaveTextContent(other);
    await user.click(submit);
    expect(await screen.findByRole("alert")).toHaveTextContent("Edge 설치");
    expect(onClose).not.toHaveBeenCalled();
    expect(post).toHaveBeenCalledWith(expect.objectContaining({ body: { url: "http://" + other + ":4271/app" } }));
    await user.click(submit);
    await waitFor(() => expect(onClose).toHaveBeenCalledOnce());
  });

  it.each([
    "javascript:alert(1)", "file:///C:/", "https://user:password@host/", "http://@host/",
    "http://host:0", "http://bad host/", "//host/", "https://host:65536",
    "http://localhost:4812", "http://127.1:4812", "http://[::1]:4812", window.location.href,
  ])("rejects %s before contacting the server", async (value) => {
    vi.stubEnv("VITE_SSD_STUDIO_BACKEND_PORT", "4812");
    const { input, post, onClose, submit } = setup();
    fireEvent.change(input, { target: { value } });
    fireEvent.click(submit);
    expect(await screen.findByRole("alert")).toBeVisible();
    expect(post).not.toHaveBeenCalled();
    expect(onClose).not.toHaveBeenCalled();
  });
});
