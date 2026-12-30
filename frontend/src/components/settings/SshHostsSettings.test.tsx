import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import type { SshHost } from "../../api";
import { renderStudio } from "../../test/harness";
import { SettingsDialog } from "./SettingsDialog";
import { SshHostsSettings } from "./SshHostsSettings";

const lab: SshHost = {
  id: "h1",
  name: "lab",
  host: "10.0.0.5",
  port: 22,
  user: "qa",
  identity_file: null,
  remote_shell: "posix",
};

describe("SshHostsSettings", () => {
  it("registers an SSH host without a device role", async () => {
    const user = userEvent.setup();
    const created: unknown[] = [];
    let hosts: SshHost[] = [lab];
    renderStudio(<SshHostsSettings />, {
      routes: {
        "GET /api/studio/ssh-hosts": () => hosts,
        "POST /api/studio/ssh-hosts": ({ body }: { body: unknown }) => {
          created.push(body);
          const host = { ...(body as Omit<SshHost, "id">), id: "h2" };
          hosts = [...hosts, host];
          return host;
        },
      },
    });

    const list = await screen.findByRole("list", { name: "SSH 호스트 목록" });
    expect(within(list).getByText("lab")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "호스트 추가" }));
    const form = screen.getByRole("form", { name: "새 SSH 호스트" });
    expect(within(form).queryByLabelText("역할")).not.toBeInTheDocument();
    await user.type(within(form).getByLabelText("이름"), "rig");
    await user.type(within(form).getByLabelText("호스트"), "10.0.0.9");
    await user.click(within(form).getByRole("button", { name: "추가" }));

    await waitFor(() =>
      expect(created).toEqual([
        { name: "rig", host: "10.0.0.9", port: 22, user: null, identity_file: null, remote_shell: "posix" },
      ]),
    );
  });

  it("matches imported aliases by name or full destination, including the default port", async () => {
    const user = userEvent.setup();
    renderStudio(<SshHostsSettings />, { routes: {
      "GET /api/studio/ssh-hosts": [lab],
      "GET /api/studio/ssh-hosts/discovered": [
        { name: "lab", host: "other" },
        { name: "same", host: lab.host, user: lab.user },
        { name: "other-user", host: lab.host, user: "admin" },
        { name: "other-port", host: lab.host, user: lab.user, port: 2222 },
      ],
    } });
    await user.click(screen.getByRole("button", { name: /config에서 가져오기/ }));
    expect(await screen.findAllByText("등록됨")).toHaveLength(2);
    expect(screen.getByRole("button", { name: "other-user 추가" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "other-port 추가" })).toBeEnabled();
  });

  it("updates the remote shell and shared login when editing a host", async () => {
    const user = userEvent.setup();
    const updates: unknown[] = [];
    renderStudio(<SshHostsSettings />, {
      routes: {
        "GET /api/studio/ssh-hosts": [lab],
        "PUT /api/studio/ssh-hosts/h1": ({ body }: { body: unknown }) => {
          updates.push(body);
          return { ...lab, ...(body as object) };
        },
      },
    });

    await user.click(await screen.findByRole("button", { name: "lab 편집" }));
    const form = screen.getByRole("form", { name: "lab 편집" });
    expect(within(form).getByLabelText("원격 셸")).toHaveValue("posix");
    await user.selectOptions(within(form).getByLabelText("원격 셸"), "powershell");
    await user.selectOptions(within(form).getByLabelText("로그인 방식"), "shared");
    expect(within(form).getByText(/실제 주소와 사용자로 직접 연결/)).toBeInTheDocument();
    await user.click(within(form).getByRole("button", { name: "저장" }));

    await waitFor(() => expect(updates).toEqual([expect.objectContaining({ name: "lab", remote_shell: "powershell", shared_login: true })]));
  });

  it("opens the requested SSH host directly in its edit form", async () => {
    const { calls } = renderStudio(<SettingsDialog initialTarget={{ sshHostId: "h1" }} onClose={() => {}} />, {
      routes: { "GET /api/studio/ssh-hosts": [{ ...lab, id: "h2", name: "other" }, lab] },
    });
    expect(screen.getByRole("tab", { name: "SSH 호스트", selected: true })).toBeInTheDocument();
    const form = await screen.findByRole("form", { name: "lab 편집" });
    expect(within(form).getByLabelText("로그인 방식")).toHaveValue("auto");
    expect(calls.some((call) => call.method === "PUT")).toBe(false);
  });
});
