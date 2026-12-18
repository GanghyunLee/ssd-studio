import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import type { SshHost } from "../../api";
import { renderStudio } from "../../test/harness";
import { SshHostsSettings } from "./SshHostsSettings";

const lab: SshHost = {
  id: "h1",
  name: "lab",
  host: "10.0.0.5",
  port: 22,
  user: "qa",
  identity_file: null,
  remote_shell: "posix",
  role: "test",
};

describe("SshHostsSettings", () => {
  it("shows each host's role and saves the role chosen in the form", async () => {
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
    expect(within(list).getByText("테스트")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "호스트 추가" }));
    const form = screen.getByRole("form", { name: "새 SSH 호스트" });
    // New hosts default to a development PC; the user picks the test role explicitly.
    expect(within(form).getByLabelText("역할")).toHaveValue("dev");
    await user.type(within(form).getByLabelText("이름"), "rig");
    await user.type(within(form).getByLabelText("호스트"), "10.0.0.9");
    await user.selectOptions(within(form).getByLabelText("역할"), "테스트 PC");
    await user.click(within(form).getByRole("button", { name: "추가" }));

    await waitFor(() =>
      expect(created).toEqual([
        { name: "rig", host: "10.0.0.9", port: 22, user: null, identity_file: null, remote_shell: "posix", role: "test" },
      ]),
    );
  });

  it("keeps or changes the role when editing a host", async () => {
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
    expect(within(form).getByLabelText("역할")).toHaveValue("test");
    await user.selectOptions(within(form).getByLabelText("역할"), "개발 PC");
    await user.click(within(form).getByRole("button", { name: "저장" }));

    await waitFor(() => expect(updates).toEqual([expect.objectContaining({ name: "lab", role: "dev" })]));
  });
});
