import type { ToolCallActionTarget } from "@agent-loom/chat-ui";
import type { Bootstrap } from "../../api";
import type { ArtifactPrefill } from "../artifacts/ArtifactEditor";

/** Where Claude's own shell tools run on the Studio server's machine (`/bootstrap`). */
export type ClaudeShellEnvironments = Bootstrap["claude_shell_environments"];

const EXEC_TOOLS = new Set(["exec_command", "mcp__host__exec_command"]);
const CLAUDE_SHELL_TOOLS = new Set(["Bash", "PowerShell"]);

/** Help under 작업 폴더 for pinned Claude shell commands. */
export const CLAUDE_SHELL_CWD_HINT =
  "Claude 셸은 호출 사이에 이동한 폴더가 유지될 수 있어, 에이전트가 실행한 폴더와 다를 수 있습니다. 필요하면 작업 폴더를 지정하세요.";

/** The redaction marker of agent-loom's argument preview; a redacted command cannot be restored. */
const REDACTED = "[redacted]";

/**
 * Texts in a tool result that mean the command was refused or never ran, although the call may be
 * reported as `success`. Extra defence: such a call gets no pin button.
 */
export const REFUSAL_MARKERS: readonly string[] = [
  // SSD Studio `ssd_studio/agent/command_policy.py` `remote_hop_message`: a command that logs in to
  // another host was not run (guidance to use an artifact instead).
  "Nothing was run: this command logs in to another host",
  // SSD Studio `ssd_studio/agent/tools.py` `_not_shell`: the terminal is an artifact terminal.
  "Nothing was run: terminal '",
  // agent-loom `agent_claude/_command_policy.py`: plan mode does not run commands.
  "Plan mode does not run",
  // agent-loom `agent_claude/_host_tools.py`: the run ended before the command ran.
  "The run has ended",
  // agent-loom `agent_claude/_command_policy.py` / `_host_tools.py`: no approval channel.
  "cannot ask for approval",
  // agent-loom `agent_core/tools/approval.py`: denied or expired approval.
  "was not executed",
  // agent-loom `agent_claude/_permissions.py`: the user denied the approval card.
  "This tool call was not approved.",
  // agent-loom `agent_claude/_permissions.py`: the call could not be shown on an approval card.
  "could not be safely presented for approval",
  // agent-loom `agent_claude/_command_policy.py` `POLICY_FAILED`, `UNREADABLE_COMMAND`.
  "so it was not run.",
  // agent-loom `agent_claude/_command_policy.py` `MODE_CANNOT_ASK`.
  "permission mode does not ask for command approval",
];

/** Whether a tool result says the command was refused or not run (`REFUSAL_MARKERS`). */
export function isRefusalResult(result: string | null): boolean {
  return result !== null && REFUSAL_MARKERS.some((marker) => result.includes(marker));
}

function nonEmptyString(value: unknown): value is string {
  return typeof value === "string" && value.trim() !== "";
}

/**
 * Default artifact name for a command: the file name of its first word, without directory and
 * extension (`./out/smart-log.exe -a` → `smart-log`). A leading PowerShell call operator (`&`) is
 * skipped and a quoted first word is taken whole.
 */
export function commandName(command: string): string {
  let rest = command.trim();
  if (rest.startsWith("& ")) rest = rest.slice(2).trimStart();
  let word: string;
  const quote = rest[0];
  if (quote === '"' || quote === "'") {
    const end = rest.indexOf(quote, 1);
    word = end === -1 ? rest.slice(1) : rest.slice(1, end);
  } else {
    word = rest.split(/\s/, 1)[0] ?? "";
  }
  const file = word.split(/[\\/]/).pop() ?? "";
  const dot = file.lastIndexOf(".");
  const name = dot > 0 ? file.slice(0, dot) : file;
  return name || "명령";
}

/**
 * What the "고정" button of a tool call pre-fills, or null when the call gets no button
 * (architecture.md §9.4): a successful Studio `exec_command` or Claude `Bash` / `PowerShell` call
 * whose command is readable as is (not redacted), not a background shell call, and whose result
 * does not say it was refused (`REFUSAL_MARKERS`). Pure and cheap: chat-ui calls it while rendering.
 */
export function pinPrefill(
  call: ToolCallActionTarget,
  claudeShellEnvironments: ClaudeShellEnvironments | undefined,
): Extract<ArtifactPrefill, { kind: "command" }> | null {
  const isExec = EXEC_TOOLS.has(call.toolName);
  const isShell = CLAUDE_SHELL_TOOLS.has(call.toolName);
  if (!isExec && !isShell) return null;
  if (call.status !== "success") return null;
  if (isRefusalResult(call.result)) return null;
  const args = call.parsedArguments;
  if (!args || typeof args !== "object" || Array.isArray(args)) return null;
  const command = args.command;
  if (!nonEmptyString(command) || command.includes(REDACTED)) return null;

  if (isExec) {
    // A saved command has no input file. Replaying it could truncate the destination.
    if (args.stdin_file != null) return null;
    const environmentId = args.environment_id;
    if (!nonEmptyString(environmentId)) return null;
    return {
      kind: "command",
      environmentId,
      command,
      cwd: typeof args.cwd === "string" ? args.cwd : "",
      name: commandName(command),
    };
  }

  // A background call's result is a start notice, not the outcome of the command.
  if (args.run_in_background === true) return null;
  const environmentId = claudeShellEnvironments?.[call.toolName as keyof ClaudeShellEnvironments];
  if (!nonEmptyString(environmentId)) return null;
  return {
    kind: "command",
    environmentId,
    command,
    // Where the shell call ran is not known; empty is the workspace folder at run time.
    cwd: "",
    name: commandName(command),
    cwdHint: CLAUDE_SHELL_CWD_HINT,
  };
}
