import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import type { Environment } from "../../api";
import { environmentFixture, jsonResponse, renderStudio } from "../../test/harness";
import { EnvironmentsSettings } from "./EnvironmentsSettings";

const wsl = environmentFixture({ id: "wsl:Ubuntu", kind: "wsl", location: "wsl", label: "Ubuntu" });
const ssh = environmentFixture({
  id: "ssh:lab",
  kind: "ssh",
  location: "remote",
  label: "lab",
  detail: "qa@10.0.0.5",
  role: "test",
});

describe("EnvironmentsSettings", () => {
  it("changes the role of a local or WSL environment", async () => {
    const user = userEvent.setup();
    const puts: unknown[] = [];
    let environments: Environment[] = [environmentFixture(), wsl, ssh];
    renderStudio(<EnvironmentsSettings />, {
      routes: {
        "GET /api/studio/environments": () => environments,
        "PUT /api/studio/environments/wsl%3AUbuntu/role": ({ body }: { body: unknown }) => {
          puts.push(body);
          const updated = { ...wsl, role: "test" as const };
          environments = [environmentFixture(), updated, ssh];
          return updated;
        },
      },
    });

    // Studio does not guess roles: the page says so, and the default is a development PC.
    expect(screen.getByText(/Studio는 역할을 추측하지 않으며 기본값은 개발 PC입니다/)).toBeInTheDocument();
    const select = await screen.findByRole("combobox", { name: "Ubuntu 역할" });
    expect(select).toHaveValue("dev");
    expect(screen.getByRole("combobox", { name: "PowerShell 역할" })).toHaveValue("dev");
    // SSH hosts change their role in the SSH host form.
    expect(screen.queryByRole("combobox", { name: "lab 역할" })).not.toBeInTheDocument();

    await user.selectOptions(select, "테스트 PC");
    await waitFor(() => expect(puts).toEqual([{ role: "test" }]));
    await waitFor(() => expect(select).toHaveValue("test"));
    expect(select).toBeEnabled();
  });

  it("shows why a role change failed and keeps the old role", async () => {
    const user = userEvent.setup();
    renderStudio(<EnvironmentsSettings />, {
      routes: {
        "GET /api/studio/environments": [wsl],
        "PUT /api/studio/environments/wsl%3AUbuntu/role": () =>
          jsonResponse({ error: { code: "environment_not_found", message: "환경이 없습니다" } }, 404),
      },
    });

    const select = await screen.findByRole("combobox", { name: "Ubuntu 역할" });
    await user.selectOptions(select, "테스트 PC");
    expect(await screen.findByRole("alert")).toHaveTextContent("역할을 바꾸지 못했습니다: 환경이 없습니다");
    expect(select).toHaveValue("dev");
  });
});
