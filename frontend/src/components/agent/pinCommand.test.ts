import type { ToolCallActionTarget } from "@agent-loom/chat-ui";
import { describe, expect, it } from "vitest";
import { CLAUDE_SHELL_CWD_HINT, commandName, pinPrefill, REFUSAL_MARKERS } from "./pinCommand";

const WINDOWS = { Bash: "gitbash", PowerShell: "powershell" };
const LINUX = { Bash: "bash", PowerShell: "powershell" };

function call(toolName: string, parsedArguments: Record<string, unknown> | null, overrides: Partial<ToolCallActionTarget> = {}) {
  return {
    toolName,
    callId: "c1",
    arguments: JSON.stringify(parsedArguments),
    parsedArguments,
    status: "success",
    result: "ok",
    sessionId: "s1",
    ...overrides,
  } satisfies ToolCallActionTarget;
}

const exec = { environment_id: "wsl:Ubuntu", command: "make test", cwd: "/home/qa/fw", timeout_seconds: 60 };

describe("pinPrefill", () => {
  it.each(["exec_command", "mcp__host__exec_command"])("pins a successful %s with its environment, command and cwd", (toolName) => {
    expect(pinPrefill(call(toolName, exec), WINDOWS)).toEqual({
      kind: "command",
      environmentId: "wsl:Ubuntu",
      command: "make test",
      cwd: "/home/qa/fw",
      name: "make",
    });
  });

  it("leaves the folder empty when exec_command had no cwd string", () => {
    const { cwd: _cwd, ...noCwd } = exec;
    expect(pinPrefill(call("exec_command", noCwd), WINDOWS)).toMatchObject({ cwd: "" });
    expect(pinPrefill(call("exec_command", { ...exec, cwd: null }), WINDOWS)).toMatchObject({ cwd: "" });
  });

  it("cannot pin a command that depends on a workspace file as stdin", () => {
    const transfer = { ...exec, command: "cat > app", stdin_file: "build/app" };
    expect(pinPrefill(call("exec_command", transfer), WINDOWS)).toBeNull();
    expect(pinPrefill(call("exec_command", { ...exec, stdin_file: null }), WINDOWS)).not.toBeNull();
  });

  it.each([
    ["Bash", WINDOWS, "gitbash"],
    ["Bash", LINUX, "bash"],
    ["PowerShell", WINDOWS, "powershell"],
    ["PowerShell", LINUX, "powershell"],
  ])("pins Claude %s in the server's local environment (%o)", (toolName, environments, environmentId) => {
    expect(
      pinPrefill(call(toolName, { command: "./tools/smart-log.exe -a", timeout: 120000, description: "읽기" }), environments),
    ).toEqual({
      kind: "command",
      environmentId,
      command: "./tools/smart-log.exe -a",
      cwd: "",
      name: "smart-log",
      cwdHint: CLAUDE_SHELL_CWD_HINT,
    });
  });

  it.each(["pending", "error", "interrupted"] as const)("has no pin for a %s call", (status) => {
    expect(pinPrefill(call("exec_command", exec, { status }), WINDOWS)).toBeNull();
    expect(pinPrefill(call("Bash", { command: "ls" }, { status }), WINDOWS)).toBeNull();
  });

  it.each(["terminal_run", "terminal_send_input", "artifact_run", "mcp__host__terminal_run", "Read", "bash"])(
    "has no pin for another tool (%s)",
    (toolName) => {
      expect(pinPrefill(call(toolName, { ...exec, terminal_id: "t1" }), WINDOWS)).toBeNull();
    },
  );

  it("has no pin when the arguments are not an object or a field is missing", () => {
    expect(pinPrefill(call("exec_command", null), WINDOWS)).toBeNull();
    expect(pinPrefill(call("Bash", null, { arguments: "not json" }), WINDOWS)).toBeNull();
    expect(pinPrefill(call("exec_command", { command: "make" }), WINDOWS)).toBeNull();
    expect(pinPrefill(call("exec_command", { ...exec, environment_id: "" }), WINDOWS)).toBeNull();
    expect(pinPrefill(call("exec_command", { ...exec, environment_id: 3 }), WINDOWS)).toBeNull();
    expect(pinPrefill(call("exec_command", { ...exec, command: "  " }), WINDOWS)).toBeNull();
    expect(pinPrefill(call("Bash", { command: 42 }), WINDOWS)).toBeNull();
    expect(pinPrefill(call("Bash", {}), WINDOWS)).toBeNull();
  });

  it("has no pin for redacted arguments or commands", () => {
    expect(pinPrefill(call("Bash", { input: "[redacted]" }), WINDOWS)).toBeNull();
    expect(pinPrefill(call("PowerShell", { input: "[redacted]" }), WINDOWS)).toBeNull();
    expect(pinPrefill(call("Bash", { command: "curl -u [redacted] https://x" }), WINDOWS)).toBeNull();
    expect(pinPrefill(call("exec_command", { ...exec, command: "login --password [redacted]" }), WINDOWS)).toBeNull();
  });

  it("has no pin for a background shell call", () => {
    expect(pinPrefill(call("Bash", { command: "npm run dev", run_in_background: true }), WINDOWS)).toBeNull();
    expect(pinPrefill(call("Bash", { command: "npm run dev", run_in_background: false }), WINDOWS)).not.toBeNull();
  });

  it.each(REFUSAL_MARKERS.map((marker) => [marker]))("has no pin when the result says it was refused (%s)", (marker) => {
    const result = `Error: ${marker} … more text`;
    expect(pinPrefill(call("exec_command", exec, { result }), WINDOWS)).toBeNull();
    expect(pinPrefill(call("Bash", { command: "ssh lab ls" }, { result }), WINDOWS)).toBeNull();
  });

  it("knows the Studio and agent-loom refusal texts", () => {
    expect(REFUSAL_MARKERS).toEqual([
      "Nothing was run: this command logs in to another host",
      "Nothing was run: terminal '",
      "Plan mode does not run",
      "The run has ended",
      "cannot ask for approval",
      "was not executed",
      "This tool call was not approved.",
      "could not be safely presented for approval",
      "so it was not run.",
      "permission mode does not ask for command approval",
    ]);
    // An ordinary result, even one mentioning a failure, keeps the button.
    expect(pinPrefill(call("exec_command", exec, { result: "exit code 2\nmake: *** [test] Error 2" }), WINDOWS)).not.toBeNull();
    expect(pinPrefill(call("exec_command", exec, { result: null }), WINDOWS)).not.toBeNull();
  });

  it("has no pin for a shell call when the server did not say where Claude shells run", () => {
    expect(pinPrefill(call("Bash", { command: "ls" }), undefined)).toBeNull();
  });
});

describe("commandName", () => {
  it.each([
    ["make test", "make"],
    ["./out/smart-log -H", "smart-log"],
    ["C:\\tools\\nvme.exe list", "nvme"],
    ['"C:\\Program Files\\x\\tool.exe" --a', "tool"],
    ['& "C:\\Program Files\\x\\tool.exe" --a', "tool"],
    ["python3 -m pytest", "python3"],
    ["  ls\n pwd", "ls"],
    [".bashrc", ".bashrc"],
  ])("%s → %s", (command, name) => {
    expect(commandName(command)).toBe(name);
  });
});
