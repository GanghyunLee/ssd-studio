import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it } from "vitest";
import { bootstrapFixture, renderStudio } from "../../test/harness";
import { SettingsDialog } from "./SettingsDialog";

it("omits storage and VM instructions from Dev settings while retaining SSH and runtime controls", async () => {
  const user = userEvent.setup();
  renderStudio(<SettingsDialog initialTarget="ssh-add" onClose={() => {}} />, {
    shell: { dev: true },
    bootstrap: {
      ...bootstrapFixture,
      features: { ...bootstrapFixture.features, vm: true, freeze_dry: true, sds_cli: true },
    },
    routes: {
      "GET /api/studio/ssh-hosts": [],
      "GET /api/studio/cli-token": { active: false, port: 8000 },
    },
  });
  const panel = screen.getByRole("tabpanel");
  const excluded = /디스크|가상 머신|VM|SSD 프로파일/;
  expect(panel).toHaveTextContent("POSIX 파일 전송");
  expect(panel).not.toHaveTextContent(excluded);
  await user.selectOptions(screen.getByRole("combobox", { name: "로그인 방식" }), "openssh");
  expect(panel).toHaveTextContent("공개 키 인증");
  expect(panel).not.toHaveTextContent(excluded);
  for (const name of ["실행 환경", "sds CLI", "정보"]) {
    await user.click(screen.getByRole("tab", { name }));
    expect(panel).toHaveAccessibleName(name);
    expect(panel).not.toHaveTextContent(excluded);
  }
  expect(panel).toHaveTextContent("Codex 런타임");
});
