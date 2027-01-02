import { HardDrive, RotateCw, Server } from "lucide-react";
import { useId, useState } from "react";
import type { Environment } from "../../api";
import { useEnvironments, useRefreshEnvironments } from "../../state/catalog";
import {
  groupEnvironments,
  LOCATION_META,
  type EnvironmentGroup,
} from "../terminal/environment";
import { Button } from "../ui/Button";
import { Badge, EmptyState, InlineError } from "../ui/Feedback";
import { SettingsHeader, SettingsListStatus, SettingsNotice, useDevStudio } from "./settingsCommon";

export function EnvironmentsSettings() {
  const dev = useDevStudio();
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

      {!dev && <SettingsNotice icon={<HardDrive size={14} aria-hidden />}>
        허용 디스크는 실행 중인 셸 탭 하단에서 지정합니다.
      </SettingsNotice>}

      {refreshError !== null && (
        <InlineError title="실행 환경을 다시 탐지하지 못했습니다" error={refreshError} onRetry={() => void refresh()} />
      )}

      <SettingsListStatus resource={environments} loading="실행 환경을 불러오는 중…" failure="실행 환경을 불러오지 못했습니다" />
      {environments.status === "ready" && groups.length === 0 && (
        <EmptyState
          compact
          icon={<Server size={18} aria-hidden />}
          title="탐지된 실행 환경이 없습니다"
          description="환경을 설치하거나 SSH 호스트를 등록한 뒤 다시 탐지하세요."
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
        {group.environments.length > 1 && <span className="ss-settings-group__count">
          {available}/{group.environments.length} 사용 가능
        </span>}
      </h4>
      <ul className="ss-settings-list">
        {group.environments.map((environment) => (
          <EnvironmentRow key={environment.id} environment={environment} />
        ))}
      </ul>
    </section>
  );
}

function EnvironmentRow({ environment }: { environment: Environment }) {
  const { id, available, location, label, detail } = environment;
  return (
    <li className="ss-environment-row">
      <span>{available && location === "remote" && detail ? `${label} · ${detail}` : label}</span>
      <code className="ss-muted">{id}</code>
      {available ? <span className="ss-muted">사용 가능</span> : <Badge tone="danger">사용 불가</Badge>}
      {detail && (!available || location !== "remote") && (
        <div className={available ? "ss-muted" : "ss-settings-row__reason"}>{detail}</div>
      )}
    </li>
  );
}
