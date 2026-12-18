import { Bot, FileCode, RotateCw } from "lucide-react";
import { useAgentProviders } from "../../state/catalog";
import { Button } from "../ui/Button";
import { Badge, EmptyState, InlineError } from "../ui/Feedback";
import { LoadingBlock } from "../ui/Spinner";
import { SettingsHeader, SettingsNotice, useReloading } from "./settingsCommon";

export function ProvidersSettings() {
  const providers = useAgentProviders();
  const { reloading, reload } = useReloading(providers);
  const catalog = providers.data;
  const list = catalog?.providers ?? [];

  return (
    <>
      <SettingsHeader
        title="Provider"
        description="에이전트가 사용할 수 있는 모델 공급자입니다. 이 화면에서는 상태만 확인할 수 있습니다."
        actions={
          <Button
            size="sm"
            variant="ghost"
            icon={<RotateCw size={13} aria-hidden />}
            busy={reloading}
            onClick={reload}
          >
            다시 불러오기
          </Button>
        }
      />

      <SettingsNotice icon={<FileCode size={14} aria-hidden />}>
        Provider는 아래 <code className="ss-settings-code">providers.yaml</code>에서 설정합니다. 저장한 내용은 다시
        불러오면 반영되며 서버를 다시 시작할 필요는 없습니다. API 키는 파일에 적지 않고 환경 변수 이름만
        적습니다.
        {catalog && (
          <span className="ss-settings-path">
            <code className="ss-settings-code">{catalog.config_path}</code>
          </span>
        )}
      </SettingsNotice>

      {catalog?.error && (
        <div className="ss-settings-file-error" role="alert">
          <strong>providers.yaml을 읽지 못했습니다</strong>
          <span>{catalog.error}</span>
        </div>
      )}

      {providers.status === "loading" && <LoadingBlock>Provider를 불러오는 중…</LoadingBlock>}
      {providers.status === "error" && (
        <InlineError title="Provider 목록을 불러오지 못했습니다" error={providers.error} onRetry={reload} />
      )}
      {providers.status === "ready" && providers.error !== null && (
        <InlineError title="목록을 새로 고치지 못했습니다" error={providers.error} onRetry={reload} />
      )}
      {providers.status === "ready" && list.length === 0 && (
        <EmptyState
          compact
          icon={<Bot size={18} aria-hidden />}
          title="설정된 Provider가 없습니다"
          description="providers.yaml에 Provider를 추가한 뒤 다시 불러오세요."
        />
      )}
      {list.length > 0 && (
        <ul className="ss-settings-card ss-settings-list" aria-label="Provider 목록">
          {list.map((provider) => (
            <li key={provider.id} className="ss-settings-row" data-unavailable={!provider.available || undefined}>
              <div className="ss-settings-row__main">
                <div className="ss-settings-row__title">
                  <span className="ss-truncate">{provider.label}</span>
                  <Badge tone="neutral">{provider.kind}</Badge>
                </div>
                <div className="ss-settings-row__meta">
                  <span className="ss-mono">{provider.id}</span>
                </div>
                {!provider.available && provider.reason && (
                  <div className="ss-settings-row__reason">{provider.reason}</div>
                )}
              </div>
              <div className="ss-settings-row__actions">
                {provider.available ? (
                  <Badge tone="success">사용 가능</Badge>
                ) : (
                  <Badge tone="danger">사용 불가</Badge>
                )}
              </div>
            </li>
          ))}
        </ul>
      )}
    </>
  );
}
