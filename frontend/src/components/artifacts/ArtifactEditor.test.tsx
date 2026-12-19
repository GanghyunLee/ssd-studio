import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import type { Artifact, SshHost } from "../../api";
import { environmentFixture, renderStudio } from "../../test/harness";
import {
  ArtifactEditor,
  CMD_MULTILINE_ERROR,
  COMMAND_CONTROL_CHAR_ERROR,
  CONTROL_CHAR_ERROR,
  type ArtifactEditorProps,
} from "./ArtifactEditor";

const wsl = environmentFixture({ id: "wsl:Ubuntu", kind: "wsl", location: "wsl", label: "Ubuntu" });
const cmd = environmentFixture({ id: "cmd", kind: "cmd", label: "CMD" });
const winSsh = environmentFixture({ id: "ssh:h2", kind: "ssh", location: "remote", label: "win-rig", detail: "qa@10.0.0.6" });
const linuxSsh = environmentFixture({ id: "ssh:h1", kind: "ssh", location: "remote", label: "lab", detail: "qa@10.0.0.5" });
const sshHost = (id: string, remote_shell: SshHost["remote_shell"]): SshHost => ({
  id,
  name: id,
  host: "10.0.0.5",
  port: 22,
  user: "qa",
  identity_file: null,
  remote_shell,
  role: "dev",
});

const program: Artifact = {
  id: "a1",
  project_id: "p1",
  name: "smart-log",
  kind: "program",
  path: "./out/smart-log",
  command: null,
  environment_id: "wsl:Ubuntu",
  args: ["-H", "/dev/nvme0"],
  cwd: null,
  description: "SMART 로그",
};

function renderEditor(props: Partial<ArtifactEditorProps>, saved: unknown[]) {
  const record = ({ body }: { body: unknown }) => {
    saved.push(body);
    return { ...program, ...(body as object) };
  };
  return renderStudio(<ArtifactEditor projectId="p1" artifact={null} onClose={vi.fn()} {...props} />, {
    routes: {
      "GET /api/studio/environments": [environmentFixture(), cmd, wsl, linuxSsh, winSsh],
      "GET /api/studio/ssh-hosts": [sshHost("h1", "posix"), sshHost("h2", "cmd")],
      "POST /api/studio/projects/p1/artifacts": record,
      "PUT /api/studio/projects/p1/artifacts/a1": record,
    },
  });
}

describe("ArtifactEditor", () => {
  it("adds a program: path and default arguments, no command", async () => {
    const user = userEvent.setup();
    const saved: unknown[] = [];
    renderEditor({ defaultEnvironmentId: "wsl:Ubuntu" }, saved);

    const dialog = await screen.findByRole("dialog", { name: "실행 파일 추가" });
    expect(dialog).toHaveTextContent(
      "빌드 결과물 같은 CLI 실행 파일이나 자주 쓰는 명령을 등록해 두면 + 메뉴에서 새 터미널로 실행할 수 있습니다.",
    );
    expect(dialog).toHaveTextContent("비워 두면 실행할 때 선택된 Workspace 폴더(SSH는 원격 로그인 폴더)입니다.");
    expect(within(dialog).getByRole("radio", { name: "실행 파일 경로" })).toBeChecked();
    expect(within(dialog).queryByRole("textbox", { name: "명령 줄" })).not.toBeInTheDocument();

    await user.type(within(dialog).getByLabelText("이름"), "smart");
    await user.type(within(dialog).getByLabelText("경로"), "./out/smart-log");
    await user.type(within(dialog).getByLabelText(/기본 인자/), "-H /dev/nvme0");
    await user.click(within(dialog).getByRole("button", { name: "등록" }));

    await waitFor(() =>
      expect(saved).toEqual([
        {
          name: "smart",
          kind: "program",
          path: "./out/smart-log",
          args: ["-H", "/dev/nvme0"],
          environment_id: "wsl:Ubuntu",
          cwd: null,
          description: null,
        },
      ]),
    );
  });

  it("adds a command line: the command only, multi-line kept, no path or arguments", async () => {
    const user = userEvent.setup();
    const saved: unknown[] = [];
    renderEditor({ defaultEnvironmentId: "wsl:Ubuntu" }, saved);
    const dialog = await screen.findByRole("dialog", { name: "실행 파일 추가" });

    await user.type(within(dialog).getByLabelText("이름"), "smart");
    // Typed path stays in the form but is not sent once the kind is switched.
    await user.type(within(dialog).getByLabelText("경로"), "./ignored");
    await user.click(within(dialog).getByRole("radio", { name: "명령 줄" }));
    expect(within(dialog).queryByLabelText("경로")).not.toBeInTheDocument();
    const command = within(dialog).getByRole("textbox", { name: "명령 줄" });
    expect(command.tagName).toBe("TEXTAREA");
    expect(dialog).toHaveTextContent("이 실행 환경의 셸 문법 그대로 실행합니다. 경로를 바꾸지 않습니다.");
    await user.type(command, "cd build{Enter}make test | tee log.txt");
    await user.click(within(dialog).getByRole("button", { name: "등록" }));

    await waitFor(() =>
      expect(saved).toEqual([
        {
          name: "smart",
          kind: "command",
          command: "cd build\nmake test | tee log.txt",
          environment_id: "wsl:Ubuntu",
          cwd: null,
          description: null,
        },
      ]),
    );
  });

  it("switches an existing program to a command line when editing", async () => {
    const user = userEvent.setup();
    const saved: unknown[] = [];
    renderEditor({ artifact: program }, saved);
    const dialog = await screen.findByRole("dialog", { name: "실행 파일 편집" });
    expect(within(dialog).getByLabelText("경로")).toHaveValue("./out/smart-log");
    expect(within(dialog).getByLabelText(/기본 인자/)).toHaveValue("-H /dev/nvme0");

    await user.click(within(dialog).getByRole("radio", { name: "명령 줄" }));
    await user.type(within(dialog).getByRole("textbox", { name: "명령 줄" }), "./out/smart-log -H /dev/nvme0 | head");
    await user.click(within(dialog).getByRole("button", { name: "저장" }));

    await waitFor(() =>
      expect(saved).toEqual([
        {
          name: "smart-log",
          kind: "command",
          command: "./out/smart-log -H /dev/nvme0 | head",
          environment_id: "wsl:Ubuntu",
          cwd: null,
          description: "SMART 로그",
        },
      ]),
    );
  });

  it.each([
    ["local CMD", "cmd"],
    ["an SSH host with a cmd shell", "ssh:h2"],
  ])("refuses a multi-line command for %s before saving", async (_name, environmentId) => {
    const user = userEvent.setup();
    const saved: unknown[] = [];
    renderEditor({ defaultEnvironmentId: environmentId }, saved);
    const dialog = await screen.findByRole("dialog", { name: "실행 파일 추가" });

    await user.type(within(dialog).getByLabelText("이름"), "two");
    await user.click(within(dialog).getByRole("radio", { name: "명령 줄" }));
    await user.type(within(dialog).getByRole("textbox", { name: "명령 줄" }), "cd build{Enter}make");
    expect(await within(dialog).findByText(CMD_MULTILINE_ERROR)).toBeInTheDocument();
    await user.click(within(dialog).getByRole("button", { name: "등록" }));
    expect(saved).toEqual([]);

    // One line is fine.
    await user.clear(within(dialog).getByRole("textbox", { name: "명령 줄" }));
    await user.type(within(dialog).getByRole("textbox", { name: "명령 줄" }), "cd build && make");
    await user.click(within(dialog).getByRole("button", { name: "등록" }));
    await waitFor(() => expect(saved).toEqual([expect.objectContaining({ kind: "command", command: "cd build && make" })]));
  });

  it("accepts a multi-line command on an SSH host with a POSIX shell", async () => {
    const user = userEvent.setup();
    const saved: unknown[] = [];
    renderEditor({ defaultEnvironmentId: "ssh:h1" }, saved);
    const dialog = await screen.findByRole("dialog", { name: "실행 파일 추가" });

    await user.type(within(dialog).getByLabelText("이름"), "two");
    await user.click(within(dialog).getByRole("radio", { name: "명령 줄" }));
    await user.type(within(dialog).getByRole("textbox", { name: "명령 줄" }), "cd build{Enter}make");
    await user.click(within(dialog).getByRole("button", { name: "등록" }));
    await waitFor(() => expect(saved).toEqual([expect.objectContaining({ command: "cd build\nmake" })]));
    expect(screen.queryByText(CMD_MULTILINE_ERROR)).not.toBeInTheDocument();
  });

  it("pins an agent command: titled, pre-filled, with the project and the folder note", async () => {
    const user = userEvent.setup();
    const saved: unknown[] = [];
    renderEditor(
      {
        projectName: "firmware",
        prefill: {
          kind: "command",
          environmentId: "gitbash",
          command: "./build.sh --release",
          cwd: "",
          name: "build",
          cwdHint: "Claude 셸은 호출 사이에 이동한 폴더가 유지될 수 있어, 에이전트가 실행한 폴더와 다를 수 있습니다. 필요하면 작업 폴더를 지정하세요.",
        },
      },
      saved,
    );
    const dialog = await screen.findByRole("dialog", { name: "에이전트 명령 고정" });
    expect(dialog).toHaveTextContent("프로젝트 firmware");
    expect(within(dialog).getByLabelText("이름")).toHaveValue("build");
    expect(within(dialog).getByRole("radio", { name: "명령 줄" })).toBeChecked();
    expect(within(dialog).getByRole("textbox", { name: "명령 줄" })).toHaveValue("./build.sh --release");
    expect(within(dialog).getByLabelText(/작업 폴더/)).toHaveValue("");
    expect(within(dialog).getByLabelText(/설명/)).toHaveValue("");
    expect(dialog).toHaveTextContent("Claude 셸은 호출 사이에 이동한 폴더가 유지될 수 있어");
    // Git Bash was not detected: kept, marked, and left to the server to refuse.
    const environment = within(dialog).getByLabelText("실행 환경");
    await waitFor(() => expect(environment).toHaveValue("gitbash"));
    expect(within(environment).getByRole("option", { name: "gitbash (목록에 없음)" })).toBeInTheDocument();

    await user.click(within(dialog).getByRole("button", { name: "등록" }));
    await waitFor(() =>
      expect(saved).toEqual([
        {
          name: "build",
          kind: "command",
          command: "./build.sh --release",
          environment_id: "gitbash",
          cwd: null,
          description: null,
        },
      ]),
    );
  });

  it("shows control characters as errors right away, like the server refuses them", async () => {
    const user = userEvent.setup();
    const saved: unknown[] = [];
    renderEditor({ defaultEnvironmentId: "wsl:Ubuntu" }, saved);
    const dialog = await screen.findByRole("dialog", { name: "실행 파일 추가" });
    const set = (label: string | RegExp, value: string) =>
      fireEvent.change(within(dialog).getByLabelText(label), { target: { value } });

    set("이름", "smart\tlog");
    set("경로", "./out/smart\u0007log");
    set(/기본 인자/, '"-H\tx" /dev/nvme0');
    set(/작업 폴더/, "build\u007f");
    const field = (label: string | RegExp) => within(dialog).getByLabelText(label);
    for (const label of ["이름", "경로", /기본 인자/, /작업 폴더/]) {
      expect(field(label)).toHaveAttribute("aria-invalid", "true");
      expect(field(label)).toHaveAccessibleDescription(CONTROL_CHAR_ERROR);
    }
    await user.click(within(dialog).getByRole("button", { name: "등록" }));
    expect(saved).toEqual([]);

    // A tab between arguments only separates them; surrounding whitespace is trimmed.
    set("이름", " smart ");
    set("경로", "./out/smart-log");
    set(/기본 인자/, "-H\t/dev/nvme0");
    set(/작업 폴더/, "");
    expect(within(dialog).queryByText(CONTROL_CHAR_ERROR)).not.toBeInTheDocument();
    await user.click(within(dialog).getByRole("button", { name: "등록" }));
    await waitFor(() => expect(saved).toEqual([expect.objectContaining({ name: "smart", args: ["-H", "/dev/nvme0"] })]));
  });

  it("allows only line breaks in a command line", async () => {
    const user = userEvent.setup();
    const saved: unknown[] = [];
    renderEditor({ defaultEnvironmentId: "wsl:Ubuntu" }, saved);
    const dialog = await screen.findByRole("dialog", { name: "실행 파일 추가" });
    await user.type(within(dialog).getByLabelText("이름"), "x");
    await user.click(within(dialog).getByRole("radio", { name: "명령 줄" }));
    const command = within(dialog).getByRole("textbox", { name: "명령 줄" });

    fireEvent.change(command, { target: { value: "printf 'a\tb'" } });
    expect(command).toHaveAccessibleDescription(COMMAND_CONTROL_CHAR_ERROR);
    await user.click(within(dialog).getByRole("button", { name: "등록" }));
    expect(saved).toEqual([]);

    // \r\n and \r are line breaks, stored as \n.
    fireEvent.change(command, { target: { value: "cd build\r\nmake\rmake install" } });
    expect(within(dialog).queryByText(COMMAND_CONTROL_CHAR_ERROR)).not.toBeInTheDocument();
    await user.click(within(dialog).getByRole("button", { name: "등록" }));
    await waitFor(() => expect(saved).toEqual([expect.objectContaining({ command: "cd build\nmake\nmake install" })]));
  });

  it("grows the command box with its lines up to a cap and counts lines and characters", async () => {
    const user = userEvent.setup();
    renderEditor({ defaultEnvironmentId: "wsl:Ubuntu" }, []);
    const dialog = await screen.findByRole("dialog", { name: "실행 파일 추가" });
    await user.click(within(dialog).getByRole("radio", { name: "명령 줄" }));
    const command = within(dialog).getByRole("textbox", { name: "명령 줄" });
    expect(command).toHaveAttribute("rows", "3");
    expect(dialog).toHaveTextContent("0줄 · 0 / 8,000자");

    fireEvent.change(command, { target: { value: "cd build\nmake" } });
    expect(dialog).toHaveTextContent("2줄 · 13 / 8,000자");

    fireEvent.change(command, { target: { value: Array.from({ length: 6 }, (_, i) => `step ${i}`).join("\n") } });
    expect(command).toHaveAttribute("rows", "6");
    fireEvent.change(command, { target: { value: Array.from({ length: 40 }, (_, i) => `step ${i}`).join("\n") } });
    expect(command).toHaveAttribute("rows", "16");
    expect(dialog).toHaveTextContent("40줄 ·");

    fireEvent.change(command, { target: { value: "x".repeat(8001) } });
    expect(dialog).toHaveTextContent("1줄 · 8,001 / 8,000자");
    expect(command).toHaveAccessibleDescription("명령 줄은 8,000자까지 입력할 수 있습니다.");
  });
});
