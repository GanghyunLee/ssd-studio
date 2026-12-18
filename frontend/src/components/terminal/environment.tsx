import { Boxes, Monitor, Server, type LucideIcon } from "lucide-react";
import type { Environment, EnvironmentRole, Location } from "../../api";

interface LocationMeta {
  /** Group heading, e.g. in the new-terminal menu. */
  label: string;
  /** Badge text. */
  short: string;
  Icon: LucideIcon;
}

/** Execution target → name, icon and (via `data-location` in CSS) colour. */
export const LOCATION_META: Record<Location, LocationMeta> = {
  local: { label: "로컬", short: "로컬", Icon: Monitor },
  wsl: { label: "WSL", short: "WSL", Icon: Boxes },
  remote: { label: "원격 SSH", short: "SSH", Icon: Server },
};

interface RoleMeta {
  /** Full name, e.g. in the settings select. */
  label: string;
  /** Badge text. */
  short: string;
}

/** Environment role → name. `test` badges are coloured (via `data-role` in CSS). */
export const ROLE_META: Record<EnvironmentRole, RoleMeta> = {
  dev: { label: "개발 PC", short: "개발" },
  test: { label: "테스트 PC", short: "테스트" },
};

export const ENVIRONMENT_ROLES: EnvironmentRole[] = ["dev", "test"];

/** `dev` when the server did not send a role (older server). */
export function environmentRole(environment: Pick<Environment, "role">): EnvironmentRole {
  return environment.role === "test" ? "test" : "dev";
}

/** "개발" / "테스트" marker of an environment role. */
export function RoleBadge({ role, className }: { role: EnvironmentRole; className?: string }) {
  const meta = ROLE_META[role];
  return (
    <span
      className={["ss-role-badge", className].filter(Boolean).join(" ")}
      data-role={role}
      title={role === "test" ? "테스트 PC: 실제 테스트 SSD가 연결된 환경" : "개발 PC"}
    >
      {meta.short}
    </span>
  );
}

const LOCATION_ORDER: Location[] = ["local", "wsl", "remote"];

export interface EnvironmentGroup {
  location: Location;
  label: string;
  environments: Environment[];
}

/** Environments grouped by location in a fixed order (local, WSL, remote); empty groups dropped. */
export function groupEnvironments(environments: readonly Environment[]): EnvironmentGroup[] {
  return LOCATION_ORDER.map((location) => ({
    location,
    label: LOCATION_META[location].label,
    environments: environments.filter((environment) => environment.location === location),
  })).filter((group) => group.environments.length > 0);
}

/** Second line describing the target: the SSH destination, WSL distro, shell path, … */
export function environmentTarget(environment: Environment): string {
  return environment.detail || environment.label;
}

/** Why an environment cannot be used (the backend puts the reason in `detail`). */
export function unavailableReason(environment: Environment): string {
  return environment.detail ? `사용할 수 없음 · ${environment.detail}` : "사용할 수 없음";
}

export interface EnvironmentBadgeProps {
  environment: Pick<Environment, "location" | "label" | "detail">;
  /** `compact`: icon + location only (tabs); `full`: also the environment name. */
  variant?: "compact" | "full";
  className?: string;
}

/**
 * Unmistakable execution-target marker: location colour + icon + name. Remote targets also show
 * their destination (`user@host`).
 */
export function EnvironmentBadge({ environment, variant = "full", className }: EnvironmentBadgeProps) {
  const meta = LOCATION_META[environment.location] ?? LOCATION_META.local;
  const { Icon } = meta;
  const name =
    environment.location === "remote" && environment.detail
      ? `${environment.label} · ${environment.detail}`
      : environment.label;
  const title = `${meta.label} · ${environment.label}${environment.detail ? ` (${environment.detail})` : ""}`;
  return (
    <span
      className={["ss-env-badge", `ss-env-badge--${variant}`, className].filter(Boolean).join(" ")}
      data-location={environment.location}
      title={title}
    >
      <span className="ss-env-badge__location">
        <Icon size={12} aria-hidden strokeWidth={2.2} />
        {meta.short}
      </span>
      {variant === "full" && <span className="ss-env-badge__name">{name}</span>}
    </span>
  );
}
