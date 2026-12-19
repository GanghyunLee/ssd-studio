import type { Artifact, Environment, SshHost } from "../../api";
import { joinArgs } from "./args";

/** Longest `command` the server accepts (architecture.md §9.1). */
export const MAX_COMMAND_LENGTH = 8000;

/** `\r\n` and `\r` as `\n`, like the server stores them. */
export function normalizeNewlines(text: string): string {
  return text.replace(/\r\n?/g, "\n");
}

/** First line of a command, with "…" when more lines follow. */
export function commandFirstLine(command: string): string {
  const lines = normalizeNewlines(command).split("\n");
  return lines.length > 1 ? `${lines[0] ?? ""} …` : (lines[0] ?? "");
}

/** One-line summary of what an artifact runs: path and default arguments, or the command's first line. */
export function artifactCommandSummary(artifact: Pick<Artifact, "kind" | "path" | "command" | "args">): string {
  if (artifact.kind === "command") return commandFirstLine(artifact.command ?? "");
  return [artifact.path ?? "", joinArgs(artifact.args ?? [])].filter(Boolean).join(" ");
}

/** The whole command (tooltips): path and default arguments, or every line of the command. */
export function artifactCommandText(artifact: Pick<Artifact, "kind" | "path" | "command" | "args">): string {
  if (artifact.kind === "command") return normalizeNewlines(artifact.command ?? "");
  return [artifact.path ?? "", joinArgs(artifact.args ?? [])].filter(Boolean).join(" ");
}

/** SSH environment ids are `ssh:<host id>`. */
export function sshHostId(environmentId: string): string | null {
  return environmentId.startsWith("ssh:") ? environmentId.slice("ssh:".length) : null;
}

/**
 * Whether the environment's shell is cmd (local CMD, or an SSH host with `remote_shell: "cmd"`),
 * where `cmd /c` runs only the first line of a command. `undefined` while the SSH host list is
 * unknown.
 */
export function isCmdEnvironment(
  environmentId: string,
  environments: readonly Environment[] | undefined,
  sshHosts: readonly SshHost[] | undefined,
): boolean | undefined {
  const hostId = sshHostId(environmentId);
  if (hostId !== null) {
    if (!sshHosts) return undefined;
    return sshHosts.find((host) => host.id === hostId)?.remote_shell === "cmd";
  }
  const environment = environments?.find((item) => item.id === environmentId);
  return environment ? environment.kind === "cmd" : environmentId === "cmd";
}
