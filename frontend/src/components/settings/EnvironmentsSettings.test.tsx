import { screen } from "@testing-library/react";
import { expect, it } from "vitest";
import { environmentFixture, renderStudio } from "../../test/harness";
import { EnvironmentsSettings } from "./EnvironmentsSettings";

const wsl = environmentFixture({ id: "wsl:Ubuntu", kind: "wsl", location: "wsl", label: "Ubuntu" });
const ssh = environmentFixture({
  id: "ssh:lab",
  kind: "ssh",
  location: "remote",
  label: "lab",
  detail: "qa@10.0.0.5",
});

it("lists local, WSL and SSH environments without role settings", async () => {
  renderStudio(<EnvironmentsSettings />, {
    routes: { "GET /api/studio/environments": [environmentFixture(), wsl, ssh] },
  });
  expect(await screen.findByText("wsl:Ubuntu")).toBeInTheDocument();
  expect(screen.getByText("Ubuntu")).toBeInTheDocument();
  expect(screen.getByText("lab · qa@10.0.0.5")).toBeInTheDocument();
  expect(screen.queryByText("lab")).not.toBeInTheDocument();
  expect(screen.getByText("ssh:lab")).toBeInTheDocument();
  expect(screen.queryByRole("combobox")).not.toBeInTheDocument();
});
