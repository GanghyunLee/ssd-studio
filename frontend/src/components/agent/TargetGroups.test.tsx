import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { expect, it } from "vitest";
import { writeStored } from "../../state/storage";
import { environmentFixture, renderStudio } from "../../test/harness";
import { requireSavedGroup, TargetGroups, type TargetGroup } from "./TargetGroups";

function Picker() {
  const [group, setGroup] = useState<TargetGroup | null>(null);
  return <TargetGroups workspaceId="w1" selected={group} onChange={setGroup} disabled={false} />;
}

it("requires explicit removal of stale members before reusing changed SSH settings", async () => {
  const user = userEvent.setup();
  const saved = { name: "Lab", environments: [{ id: "ssh:a", version: "old" }], consoles: [] };
  writeStored("target-groups.w1", [saved]);
  renderStudio(<Picker />, { routes: {
    "GET /api/studio/environments": [environmentFixture({
      id: "ssh:a", kind: "ssh", label: "rig", location: "remote", connection_version: "new",
    })],
  } });
  await user.click(screen.getByRole("button", { name: "환경 그룹" }));
  expect(screen.getByRole("button", { name: /Lab · 1개/ })).toBeDisabled();
  await user.click(screen.getByRole("button", { name: "Lab 수정" }));
  await user.click(await screen.findByRole("checkbox", { name: /rig/ }));
  const save = screen.getByRole("button", { name: "저장하고 선택" });
  expect(save).toBeDisabled();
  await user.click(screen.getByRole("button", { name: "목록에서 제외" }));
  await user.click(save);
  expect(screen.getByRole("button", { name: "Lab · 1개" })).toBeVisible();
  expect(() => requireSavedGroup("w1", saved)).toThrow(/다시 선택/);
});

it("adds only the filtered hosts and keeps earlier selections", async () => {
  const user = userEvent.setup();
  const hosts = Array.from({ length: 6 }, (_, i) =>
    environmentFixture({ id: `ssh:${i}`, kind: "ssh", label: `rig-${i}`, location: "remote" }));
  renderStudio(<Picker />, { routes: {
    "GET /api/studio/environments": [environmentFixture(), ...hosts],
  } });
  await user.click(screen.getByRole("button", { name: "환경 그룹" }));
  const editor = within(screen.getByRole("dialog"));
  await user.type(editor.getByLabelText("그룹 이름"), "점검");
  await user.click(editor.getByRole("checkbox", { name: /PowerShell/ }));
  await user.type(editor.getByRole("searchbox"), "rig");
  await user.click(editor.getByRole("button", { name: "검색 결과 선택" }));
  await user.click(editor.getByRole("button", { name: "저장하고 선택" }));
  expect(screen.getByRole("button", { name: "점검 · 7개" })).toBeVisible();
});
