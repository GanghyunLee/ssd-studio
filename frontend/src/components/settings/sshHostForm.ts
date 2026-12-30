import type { DiscoveredSshHost, ShellFamily, SshHost, SshHostInput } from "../../api";

export const REMOTE_SHELL_LABELS: Record<ShellFamily, string> = {
  posix: "POSIX 셸 (bash/sh)",
  powershell: "PowerShell",
  cmd: "CMD",
};

export const DEFAULT_SSH_PORT = 22;

/** Form state: everything as typed (port included), converted by `toSshHostInput`. */
export interface SshHostFormValues {
  name: string;
  host: string;
  port: string;
  user: string;
  identity_file: string;
  remote_shell: ShellFamily;
  loginMode: "auto" | "openssh" | "shared";
}

export type SshHostFormErrors = Partial<Record<keyof SshHostFormValues, string>>;

export function formValuesFromHost(host?: SshHost): SshHostFormValues {
  return {
    loginMode: host?.shared_login ? "shared" : host?.openssh_only ? "openssh" : "auto",
    name: host?.name ?? "",
    host: host?.host ?? "",
    port: String(host?.port ?? DEFAULT_SSH_PORT),
    user: host?.user ?? "",
    identity_file: host?.identity_file ?? "",
    remote_shell: host?.remote_shell ?? "posix",
  };
}

export function validateSshHostForm(values: SshHostFormValues): SshHostFormErrors {
  const errors: SshHostFormErrors = {};
  if (!values.name.trim()) errors.name = "이름을 입력하세요.";
  const host = values.host.trim();
  if (!host) errors.host = "호스트를 입력하세요.";
  else if (/\s/.test(host)) errors.host = "공백 없이 입력하세요.";
  const port = values.port.trim();
  if (!/^\d+$/.test(port) || Number(port) < 1 || Number(port) > 65535) {
    errors.port = "1–65535 사이의 숫자";
  }
  if (/\s/.test(values.user.trim())) errors.user = "공백 없이 입력하세요.";
  if (values.loginMode === "shared" && !values.user.trim()) errors.user = "SSH로 접속할 사용자 이름을 입력하세요.";
  return errors;
}

export function toSshHostInput(values: SshHostFormValues): SshHostInput {
  return {
    ...(values.loginMode === "shared" && { shared_login: true }),
    ...(values.loginMode === "openssh" && { openssh_only: true }),
    name: values.name.trim(),
    host: values.host.trim(),
    port: Number(values.port.trim()),
    user: values.user.trim() || null,
    identity_file: values.identity_file.trim() || null,
    remote_shell: values.remote_shell,
  };
}

/** `user@host[:port]` (port only when not 22). */
export function sshDestination(host: { host: string; user?: string | null; port?: number | null }): string {
  const port = host.port ?? DEFAULT_SSH_PORT;
  return `${host.user ? `${host.user}@` : ""}${host.host}${port !== DEFAULT_SSH_PORT ? `:${port}` : ""}`;
}

/** Match either the name or the complete destination, including the default SSH port. */
export function registeredSshHosts(hosts: readonly SshHost[]) {
  const destination = ({ host, port, user }: SshHost | DiscoveredSshHost) =>
    JSON.stringify([host, port ?? DEFAULT_SSH_PORT, user ?? null]);
  const names = new Set(hosts.map(host => host.name));
  const destinations = new Set(hosts.map(destination));
  return (entry: DiscoveredSshHost) => names.has(entry.name) || destinations.has(destination(entry));
}

export function discoveredToInput(entry: DiscoveredSshHost): SshHostInput {
  return {
    name: entry.name,
    host: entry.host,
    port: entry.port ?? DEFAULT_SSH_PORT,
    user: entry.user ?? null,
    identity_file: entry.identity_file ?? null,
    remote_shell: "posix",
  };
}
