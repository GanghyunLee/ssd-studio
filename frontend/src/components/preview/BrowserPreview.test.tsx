import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { BrowserPreview } from "./BrowserPreview";

const workspace = { projectId: "p1", workspaceId: "w1" };
const currentHost = window.location.hostname;
const otherHost = currentHost === "localhost" ? "127.0.0.1" : "localhost";
const localPage = `http://${currentHost}:4210/status?mode=dev#ready`;
const externalPage = `http://${otherHost}:4210/status?mode=dev#ready`;
const credentialless = Object.getOwnPropertyDescriptor(HTMLIFrameElement.prototype, "credentialless");

function enableCredentialless() {
  Object.defineProperty(HTMLIFrameElement.prototype, "credentialless", { configurable: true, value: false });
}

function renderPreview(props: Partial<typeof workspace> = {}, onClose = vi.fn()) {
  return render(<BrowserPreview {...workspace} {...props} onClose={onClose} />);
}

function previewInput() {
  return screen.getByRole("textbox", { name: "미리보기 주소" });
}

function navigate(address: string) {
  fireEvent.change(previewInput(), { target: { value: address } });
  fireEvent.click(screen.getByRole("button", { name: "주소 열기" }));
}

afterEach(() => {
  if (credentialless) Object.defineProperty(HTMLIFrameElement.prototype, "credentialless", credentialless);
  else Reflect.deleteProperty(HTMLIFrameElement.prototype, "credentialless");
  vi.restoreAllMocks();
  vi.unstubAllEnvs();
});

describe("BrowserPreview", () => {
  it("sets every frame restriction before navigating and keeps fallback controls outside the frame", async () => {
    enableCredentialless();
    const setAttribute = Element.prototype.setAttribute;
    const navigations: object[] = [];
    vi.spyOn(Element.prototype, "setAttribute").mockImplementation(function (this: Element, name, value) {
      if (this instanceof HTMLIFrameElement && name === "src") {
        navigations.push({
          url: value,
          credentialless: this.hasAttribute("credentialless"),
          sandbox: this.getAttribute("sandbox"),
          referrer: this.getAttribute("referrerpolicy"),
        });
      }
      setAttribute.call(this, name, value);
    });
    const user = userEvent.setup();
    renderPreview();

    expect(previewInput()).toHaveFocus();
    expect(screen.queryByTitle("로컬 페이지 미리보기")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "새 탭에서 열기" })).toBeDisabled();
    await user.type(previewInput(), `${localPage}{Enter}`);

    const frame = screen.getByTitle("로컬 페이지 미리보기");
    expect(navigations).toEqual([{
      url: localPage, credentialless: true, sandbox: "allow-scripts allow-forms allow-same-origin", referrer: "no-referrer",
    }]);
    expect(frame).toHaveAttribute("src", localPage);
    const link = screen.getByRole("link", { name: "새 탭에서 열기" });
    expect(link).toHaveAttribute("href", externalPage);
    expect(link).toHaveAttribute("target", "_blank");
    expect(link).toHaveAttribute("rel", "noopener noreferrer");
    expect(link).toHaveAccessibleDescription(new RegExp(otherHost.replaceAll(".", "\\.")));
    fireEvent.load(frame);
    expect(screen.getByText(/화면이 비어 있으면/)).toBeVisible();
    expect(frame.parentElement).not.toContainElement(link);
    expect(frame.parentElement).not.toContainElement(previewInput());
  });

  it("keeps the external link available without creating a frame in unsupported browsers", () => {
    Reflect.deleteProperty(HTMLIFrameElement.prototype, "credentialless");
    const view = renderPreview();
    navigate(externalPage);

    expect(screen.getByText(/이 브라우저에서는 미리보기를 지원하지 않습니다/)).toBeVisible();
    expect(view.container.querySelector("iframe")).toBeNull();
    expect(screen.getByRole("button", { name: "새로고침" })).toBeDisabled();
    const link = screen.getByRole("link", { name: "새 탭에서 열기" });
    expect(link).toHaveAttribute("href", externalPage);
    expect(link).not.toHaveAttribute("aria-describedby");
    expect(window.localStorage).toHaveLength(0);
    const preventNavigation = (event: MouseEvent) => event.preventDefault();
    link.addEventListener("click", preventNavigation);
    fireEvent.click(link);

    view.unmount();
    renderPreview();
    expect(previewInput()).toHaveValue(externalPage);
    expect(screen.queryByTitle("로컬 페이지 미리보기")).not.toBeInTheDocument();
  });

  it.each([
    "https://example.test:4210/",
    "http://localhost.example.test:4210/",
    "https://guest:pass@localhost:4210/",
    "http://@localhost:4210/",
    "http://127.1:4210/",
    "http://[::1]:4210/",
    "http://%6cocalhost:4210/",
    "http://localhost:65536/",
    "//localhost:4210/",
    "file:///localhost:4210/",
    "javascript:alert(1)",
  ])("rejects %s as a preview or external target", (address) => {
    enableCredentialless();
    const view = renderPreview();
    navigate(address);

    expect(screen.getByRole("alert")).toHaveTextContent(/localhost 또는 127\.0\.0\.1 주소/);
    expect(previewInput()).toHaveAttribute("aria-invalid", "true");
    expect(view.container.querySelector("iframe")).toBeNull();
    expect(screen.queryByRole("link", { name: "새 탭에서 열기" })).not.toBeInTheDocument();
    expect(window.localStorage).toHaveLength(0);
  });

  it("blocks the Studio page and dev backend ports on both permitted host spellings", () => {
    enableCredentialless();
    vi.stubEnv("VITE_SSD_STUDIO_BACKEND_PORT", "4812");
    const view = renderPreview();
    const currentPort = window.location.port || (window.location.protocol === "https:" ? "443" : "80");
    for (const host of ["localhost", "127.0.0.1"]) {
      for (const port of [currentPort, "4812"]) {
        navigate(`http://${host}:${port}/`);
        expect(screen.getByRole("alert")).toHaveTextContent("SSD Studio가 사용하는 포트입니다");
      }
    }
    expect(view.container.querySelector("iframe")).toBeNull();
    expect(screen.queryByRole("link", { name: "새 탭에서 열기" })).not.toBeInTheDocument();
  });

  it.each([["http", "80"], ["https", "443"]])("blocks a known backend's implicit %s port", (protocol, port) => {
    enableCredentialless();
    vi.stubEnv("VITE_SSD_STUDIO_BACKEND_PORT", port);
    renderPreview();
    navigate(`${protocol}://127.0.0.1/status`);
    expect(screen.getByRole("alert")).toHaveTextContent("SSD Studio가 사용하는 포트입니다");
    expect(screen.queryByTitle("로컬 페이지 미리보기")).not.toBeInTheDocument();
  });

  it("refreshes the committed address and remembers one opened address per project and workspace", () => {
    enableCredentialless();
    const onClose = vi.fn();
    const view = renderPreview({}, onClose);
    navigate(localPage);
    const previousFrame = screen.getByTitle("로컬 페이지 미리보기");
    fireEvent.change(previewInput(), { target: { value: "http://localhost:4310/draft" } });
    fireEvent.click(screen.getByRole("button", { name: "새로고침" }));

    expect(screen.getByTitle("로컬 페이지 미리보기")).not.toBe(previousFrame);
    expect(screen.getByTitle("로컬 페이지 미리보기")).toHaveAttribute("src", localPage);
    expect(previewInput()).toHaveValue(localPage);
    fireEvent.change(previewInput(), { target: { value: "http://localhost:4310/unsaved" } });
    fireEvent.click(screen.getByRole("button", { name: "미리보기 닫기" }));
    expect(onClose).toHaveBeenCalledOnce();

    view.unmount();
    const differentWorkspace = renderPreview({ workspaceId: "w2" });
    expect(previewInput()).toHaveValue("");
    differentWorkspace.unmount();
    const differentProject = renderPreview({ projectId: "p2" });
    expect(previewInput()).toHaveValue("");
    differentProject.unmount();
    renderPreview();
    expect(previewInput()).toHaveValue(localPage);
    expect(screen.getByTitle("로컬 페이지 미리보기")).toHaveAttribute("src", localPage);
  });

  it("revalidates a remembered address when the dev backend port changes", () => {
    enableCredentialless();
    const view = renderPreview();
    navigate(localPage);
    expect(screen.getByTitle("로컬 페이지 미리보기")).toBeInTheDocument();
    view.unmount();

    vi.stubEnv("VITE_SSD_STUDIO_BACKEND_PORT", "4210");
    renderPreview();
    expect(previewInput()).toHaveValue("");
    expect(screen.queryByTitle("로컬 페이지 미리보기")).not.toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "새 탭에서 열기" })).not.toBeInTheDocument();
  });
});
