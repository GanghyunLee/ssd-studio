import { HardDrive, RotateCw, Server } from "lucide-react";
import { useEffect, useId, useState } from "react";
import { errorMessage, type Environment, type EnvironmentRole } from "../../api";
import { useEnvironments, useRefreshEnvironments } from "../../state/catalog";
import { useApi } from "../../state/StudioContext";
import {
  ENVIRONMENT_ROLES,
  EnvironmentBadge,
  environmentRole,
  groupEnvironments,
  LOCATION_META,
  RoleBadge,
  ROLE_META,
  unavailableReason,
  type EnvironmentGroup,
} from "../terminal/environment";
import { Button } from "../ui/Button";
import { Badge, EmptyState, InlineError } from "../ui/Feedback";
import { LoadingBlock } from "../ui/Spinner";
import { SettingsHeader, SettingsNotice } from "./settingsCommon";

export function EnvironmentsSettings() {
  const environments = useEnvironments();
  const refreshEnvironments = useRefreshEnvironments();
  const [refreshing, setRefreshing] = useState(false);
  const [refreshError, setRefreshError] = useState<unknown>(null);
  const groups = groupEnvironments(environments.data ?? []);

  async function refresh() {
    setRefreshing(true);
    setRefreshError(null);
    try {
      await refreshEnvironments();
    } catch (error) {
      setRefreshError(error);
    } finally {
      setRefreshing(false);
    }
  }

  return (
    <>
      <SettingsHeader
        title="실행 환경"
        description="이 PC의 PowerShell, CMD, Git Bash, WSL 배포판과 등록한 SSH 호스트입니다. 셸이나 WSL 배포판을 새로 설치했다면 다시 탐지하세요."
        actions={
          <Button
            size="sm"
            variant="ghost"
            icon={<RotateCw size={13} aria-hidden />}
            busy={refreshing}
            onClick={() => void refresh()}
          >
            다시 탐지
          </Button>
        }
      />

      <SettingsNotice icon={<HardDrive size={14} aria-hidden />}>
        환경마다 역할(개발 PC / 테스트 PC)을 고르세요. Studio는 역할을 추측하지 않으며 기본값은 개발 PC입니다. 테스트
        PC 터미널에서만 테스트 SSD를 지정할 수 있고, 개발 PC로 바꾸면 그 환경 터미널의 지정이 지워집니다. SSH 호스트의
        역할은 SSH 호스트 설정에서 바꿉니다.
      </SettingsNotice>

      {refreshError !== null && (
        <InlineError title="실행 환경을 다시 탐지하지 못했습니다" error={refreshError} onRetry={() => void refresh()} />
      )}

      {environments.status === "loading" && <LoadingBlock>실행 환경을 불러오는 중…</LoadingBlock>}
      {environments.status === "error" && (
        <InlineError title="실행 환경을 불러오지 못했습니다" error={environments.error} onRetry={environments.reload} />
      )}
      {environments.status === "ready" && environments.error !== null && (
        <InlineError title="목록을 새로 고치지 못했습니다" error={environments.error} onRetry={environments.reload} />
      )}
      {environments.status === "ready" && groups.length === 0 && (
        <EmptyState
          compact
          icon={<Server size={18} aria-hidden />}
          title="탐지된 실행 환경이 없습니다"
          description="PowerShell, CMD, Git Bash, WSL 배포판과 등록한 SSH 호스트가 여기에 나타납니다."
        />
      )}
      {groups.map((group) => (
        <EnvironmentGroupView key={group.location} group={group} />
      ))}
    </>
  );
}

function EnvironmentGroupView({ group }: { group: EnvironmentGroup }) {
  const headingId = useId();
  const { Icon } = LOCATION_META[group.location];
  const available = group.environments.filter((environment) => environment.available).length;
  return (
    <section className="ss-settings-group" aria-labelledby={headingId}>
      <h4 id={headingId} className="ss-settings-group__title" data-location={group.location}>
        <Icon size={12} aria-hidden className="ss-settings-group__location-icon" />
        {group.label}
        <span className="ss-settings-group__count">
          {available}/{group.environments.length} 사용 가능
        </span>
      </h4>
      <ul className="ss-settings-card ss-settings-list">
        {group.environments.map((environment) => (
          <EnvironmentRow key={environment.id} environment={environment} />
        ))}
      </ul>
    </section>
  );
}

function EnvironmentRow({ environment }: { environment: Environment }) {
  const api = useApi();
  const { reload } = useEnvironments();
  const role = environmentRole(environment);
  // The role just chosen or saved, shown until the reloaded list carries it.
  const [chosen, setChosen] = useState<EnvironmentRole | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);

  useEffect(() => {
    setChosen(null);
  }, [role]);

  async function changeRole(next: EnvironmentRole) {
    setChosen(next);
    setBusy(true);
    setError(null);
    try {
      const updated = await api.setEnvironmentRole(environment.id, next);
      setChosen(environmentRole(updated));
      // The server also announces `environments_changed`; reloading here covers a dropped socket.
      reload();
    } catch (failure) {
      setChosen(null);
      setError(failure);
    } finally {
      setBusy(false);
    }
  }

  // SSH hosts take their role from the SSH host form.
  const editable = environment.location !== "remote";

  return (
    <li className="ss-settings-row" data-unavailable={!environment.available || undefined}>
      <div className="ss-settings-row__main">
        <div className="ss-settings-row__title">
          <EnvironmentBadge environment={environment} />
        </div>
        <div className="ss-settings-row__meta ss-truncate">
          <span className="ss-mono">{environment.id}</span>
          {environment.detail && environment.location !== "remote" && <> · {environment.detail}</>}
        </div>
        {error !== null && (
          <p className="ss-field__error" role="alert">
            역할을 바꾸지 못했습니다: {errorMessage(error)}
          </p>
        )}
      </div>
      <div className="ss-settings-row__actions">
        {editable ? (
          <select
            className="ss-select ss-settings-role-select"
            aria-label={`${environment.label} 역할`}
            value={chosen ?? role}
            disabled={busy}
            onChange={(event) => void changeRole(event.currentTarget.value as EnvironmentRole)}
          >
            {ENVIRONMENT_ROLES.map((item) => (
              <option key={item} value={item}>
                {ROLE_META[item].label}
              </option>
            ))}
          </select>
        ) : (
          <RoleBadge role={role} />
        )}
        {environment.available ? (
          <Badge tone="success">사용 가능</Badge>
        ) : (
          <Badge tone="danger" title={unavailableReason(environment)}>
            사용 불가
          </Badge>
        )}
      </div>
    </li>
  );
}
