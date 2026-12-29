// Only a hint to ask the server. Git registration and the observed run determine the target.
export function worktreeCommand(tool: string, args: string) {
  if (!/(^|__)(codex_shell|Bash|PowerShell|exec_command|host_exec_command|terminal_run)$/i.test(tool)) return false;
  try {
    const input = JSON.parse(args);
    const command = input?.command ?? input?.cmd;
    return typeof command === "string" && /\bgit(?:\.exe)?\s/i.test(command) && /\bworktree\s+add\s/i.test(command);
  } catch {
    return false;
  }
}
