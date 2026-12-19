import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { bootstrapFixture, environmentFixture, projectFixture, renderStudio } from "../../test/harness";
import type { ToolCallActionTarget } from "@agent-loom/chat-ui";
import { usePinCommand } from "./usePinCommand";

/** Stands in for chat-ui: one row per call with the buttons `getToolCallActions` returns. */
function FakeChat({ projectId, calls }: { projectId: string; calls: ToolCallActionTarget[] }) {
  const pin = usePinCommand(projectId);
  return (
    <>
      {calls.map((call) => (
        <div key={call.callId} data-testid={`row-${call.callId}`}>
          {pin.getToolCallActions(call)?.map((action) => (
            <button key={action.id} type="button" title={action.title} onClick={action.onSelect}>
              {action.icon}
              {action.label}
            </button>
          ))}
        </div>
      ))}
      {pin.dialog}
    </>
  );
}

function call(callId: string, toolName: string, parsedArguments: Record<string, unknown> | null, status: ToolCallActionTarget["status"] = "success"): ToolCallActionTarget {
  return { toolName, callId, arguments: JSON.stringify(parsedArguments), parsedArguments, status, result: "", sessionId: "s1" };
}

const routes = {
  "GET /api/studio/projects": [projectFixture(), projectFixture({ id: "p2", name: "tools", path: "D:\\work\\tools" })],
  "GET /api/studio/environments": [
    environmentFixture(),
    environmentFixture({ id: "wsl:Ubuntu", kind: "wsl", location: "wsl", label: "Ubuntu" }),
    environmentFixture({ id: "bash", kind: "bash", label: "Bash" }),
  ],
};

describe("usePinCommand", () => {
  it("offers 고정 only on pinnable calls", async () => {
    renderStudio(
      <FakeChat
        projectId="p1"
        calls={[
          call("ok", "exec_command", { environment_id: "wsl:Ubuntu", command: "make" }),
          call("pending", "exec_command", { environment_id: "wsl:Ubuntu", command: "make" }, "pending"),
          call("terminal", "terminal_run", { terminal_id: "t1", command: "make" }),
          call("redacted", "Bash", { input: "[redacted]" }),
          call("background", "Bash", { command: "npm run dev", run_in_background: true }),
        ]}
      />,
      { routes },
    );

    expect(within(screen.getByTestId("row-ok")).getByRole("button", { name: "고정" })).toHaveAttribute(
      "title",
      "이 명령을 실행 파일로 등록",
    );
    for (const id of ["pending", "terminal", "redacted", "background"]) {
      expect(within(screen.getByTestId(`row-${id}`)).queryByRole("button")).not.toBeInTheDocument();
    }
  });

  it("opens the pin dialog of the chat workspace's project with the exec_command values", async () => {
    const user = userEvent.setup();
    const saved: unknown[] = [];
    renderStudio(
      <FakeChat
        projectId="p2"
        calls={[call("c1", "mcp__host__exec_command", { environment_id: "wsl:Ubuntu", command: "./out/smart-log -H", cwd: "/home/qa", timeout_seconds: 30 })]}
      />,
      {
        routes: {
          ...routes,
          "POST /api/studio/projects/p2/artifacts": ({ body }: { body: unknown }) => {
            saved.push(body);
            return { id: "a9", project_id: "p2", ...(body as object) };
          },
        },
      },
    );

    await user.click(screen.getByRole("button", { name: "고정" }));
    const dialog = screen.getByRole("dialog", { name: "에이전트 명령 고정" });
    await waitFor(() => expect(dialog).toHaveTextContent("프로젝트 tools"));
    expect(within(dialog).getByLabelText("이름")).toHaveValue("smart-log");
    expect(within(dialog).getByRole("textbox", { name: "명령 줄" })).toHaveValue("./out/smart-log -H");
    expect(within(dialog).getByLabelText(/작업 폴더/)).toHaveValue("/home/qa");
    await waitFor(() => expect(within(dialog).getByLabelText("실행 환경")).toHaveValue("wsl:Ubuntu"));
    expect(dialog).not.toHaveTextContent("Claude 셸은");

    await user.click(within(dialog).getByRole("button", { name: "등록" }));
    await waitFor(() =>
      expect(saved).toEqual([
        {
          name: "smart-log",
          kind: "command",
          command: "./out/smart-log -H",
          environment_id: "wsl:Ubuntu",
          cwd: "/home/qa",
          description: null,
        },
      ]),
    );
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
  });

  it("pins Claude Bash in Git Bash on a Windows server, marked when Git Bash is not listed", async () => {
    const user = userEvent.setup();
    renderStudio(<FakeChat projectId="p1" calls={[call("c1", "Bash", { command: "ls -la build", description: "목록" })]} />, {
      routes,
    });

    await user.click(screen.getByRole("button", { name: "고정" }));
    const dialog = screen.getByRole("dialog", { name: "에이전트 명령 고정" });
    await waitFor(() => expect(dialog).toHaveTextContent("프로젝트 firmware"));
    const environment = within(dialog).getByLabelText("실행 환경");
    expect(environment).toHaveValue("gitbash");
    await waitFor(() => expect(within(environment).getByRole("option", { name: "gitbash (목록에 없음)" })).toBeInTheDocument());
    expect(within(dialog).getByRole("textbox", { name: "명령 줄" })).toHaveValue("ls -la build");
    expect(within(dialog).getByLabelText(/작업 폴더/)).toHaveValue("");
    // The call's description is not used.
    expect(within(dialog).getByLabelText(/설명/)).toHaveValue("");
    expect(dialog).toHaveTextContent(
      "Claude 셸은 호출 사이에 이동한 폴더가 유지될 수 있어, 에이전트가 실행한 폴더와 다를 수 있습니다. 필요하면 작업 폴더를 지정하세요.",
    );
  });

  it("pins Claude Bash in bash on a non-Windows server", async () => {
    const user = userEvent.setup();
    renderStudio(<FakeChat projectId="p1" calls={[call("c1", "Bash", { command: "make" })]} />, {
      routes,
      bootstrap: { ...bootstrapFixture, host: { os: "Linux", hostname: "rig" }, claude_shell_environments: { Bash: "bash", PowerShell: "powershell" } },
    });

    await user.click(screen.getByRole("button", { name: "고정" }));
    const dialog = screen.getByRole("dialog", { name: "에이전트 명령 고정" });
    await waitFor(() => expect(within(dialog).getByLabelText("실행 환경")).toHaveValue("bash"));
    expect(within(dialog).queryByRole("option", { name: /목록에 없음/ })).not.toBeInTheDocument();
  });

  it("pins Claude PowerShell in the local PowerShell", async () => {
    const user = userEvent.setup();
    renderStudio(<FakeChat projectId="p1" calls={[call("c1", "PowerShell", { command: "Get-PhysicalDisk" })]} />, { routes });

    await user.click(screen.getByRole("button", { name: "고정" }));
    const dialog = screen.getByRole("dialog", { name: "에이전트 명령 고정" });
    await waitFor(() => expect(within(dialog).getByLabelText("실행 환경")).toHaveValue("powershell"));
    expect(within(dialog).getByLabelText("이름")).toHaveValue("Get-PhysicalDisk");
  });
});
