import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it } from "vitest";
import { bootstrapFixture, renderStudio } from "../../test/harness";
import { SettingsDialog } from "./SettingsDialog";

it("issues a lookup token, displays the API port and revokes the token", async () => {
  const user = userEvent.setup();
  const { calls } = renderStudio(<SettingsDialog initialTarget="cli" onClose={() => {}} />, {
    bootstrap: { ...bootstrapFixture, features: { ...bootstrapFixture.features, sds_cli: true } },
    routes: {
      "GET /api/studio/cli-token": { active: false, port: 8877 },
      "POST /api/studio/cli-token": { token: "lookup-test-token", port: 8877 },
      "DELETE /api/studio/cli-token": () => new Response(null, { status: 204 }),
    },
  });
  const issue = await screen.findByRole("button", { name: "토큰 발급" });
  expect(screen.getByText("sds --port 8877 environments")).toBeVisible();
  await user.click(screen.getByRole("button", { name: "명령 복사" }));
  expect(await navigator.clipboard.readText()).toBe("sds --port 8877 environments");
  expect(screen.getByRole("button", { name: "토큰 폐기" })).toBeDisabled();
  await user.click(issue);
  expect(await screen.findByLabelText("조회 토큰")).toHaveValue("lookup-test-token");
  await user.click(screen.getByRole("button", { name: "토큰 복사" }));
  expect(await navigator.clipboard.readText()).toBe("lookup-test-token");
  await user.click(screen.getByRole("button", { name: "토큰 폐기" }));
  expect(await screen.findByRole("button", { name: "토큰 발급" })).toBeVisible();
  expect(screen.queryByLabelText("조회 토큰")).not.toBeInTheDocument();
  expect(calls.filter((call) => call.path === "/api/studio/cli-token").map(({ method }) => method))
    .toEqual(["GET", "POST", "DELETE"]);
});
