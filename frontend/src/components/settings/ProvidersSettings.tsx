import { Bot, FileCode, RotateCw } from "lucide-react";
import { useId } from "react";
import { useAgentProviders } from "../../state/catalog";
import { Button } from "../ui/Button";
import { Badge, EmptyState, InlineError } from "../ui/Feedback";
import { LoadingBlock } from "../ui/Spinner";
import { AvailabilityBadge, LocalLLMsSettings } from "./LocalLLMsSettings";
import { SettingsHeader, SettingsNotice, useReloading } from "./settingsCommon";

export function ProvidersSettings() {
  const providers = useAgentProviders();
  const { reloading, reload } = useReloading(providers);
  const headingId = useId();
  const catalog = providers.data;
  const list = catalog?.providers ?? [];
  // Local LLMs (managed and `providers.yaml` ones) are listed in their own section.
  const fileProviders = list.filter((provider) => !provider.managed && provider.kind !== "local");

  return (
    <>
      <SettingsHeader
        title="Provider"
        description="에이전트가 사용할 수 있는 모델 공급자입니다. Local LLM은 이 화면에서 추가하고 고칠 수 있습니다."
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

      {providers.status === "loading" && <LoadingBlock>Provider를 불러오는 중…</LoadingBlock>}
      {providers.status === "error" && (
        <InlineError title="Provider 목록을 불러오지 못했습니다" error={providers.error} onRetry={reload} />
      )}
      {providers.status === "ready" && providers.error !== null && (
        <InlineError title="목록을 새로 고치지 못했습니다" error={providers.error} onRetry={reload} />
      )}

      {catalog && <LocalLLMsSettings providers={list} onChanged={providers.reload} />}

      {catalog && (
        <section className="ss-settings-group" aria-labelledby={headingId}>
          <h4 id={headingId} className="ss-settings-group__title">
            providers.yaml
          </h4>
          <SettingsNotice icon={<FileCode size={14} aria-hidden />}>
            Claude·OpenAI 호환 Provider와 직접 작성한 항목은 <code className="ss-settings-code">providers.yaml</code>
            에서 설정합니다. 저장한 내용은 다시 불러오면 반영되며 서버를 다시 시작할 필요는 없습니다. API 키는 파일에
            적지 않고 환경 변수 이름만 적습니다. Local LLM은 위에서 추가할 수 있습니다.
            <span className="ss-settings-path">
              <code className="ss-settings-code">{catalog.config_path}</code>
            </span>
          </SettingsNotice>

          {catalog.error && (
            <div className="ss-settings-file-error" role="alert">
              <strong>providers.yaml을 읽지 못했습니다</strong>
              <span>{catalog.error}</span>
            </div>
          )}

          {fileProviders.length === 0 ? (
            <EmptyState
              compact
              icon={<Bot size={18} aria-hidden />}
              title="providers.yaml에 설정된 Provider가 없습니다"
              description="Claude나 OpenAI 호환 Provider는 providers.yaml에 추가한 뒤 다시 불러오세요."
            />
          ) : (
            <ul className="ss-settings-card ss-settings-list" aria-label="Provider 목록">
              {fileProviders.map((provider) => (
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
                    <AvailabilityBadge provider={provider} />
                  </div>
                </li>
              ))}
            </ul>
          )}
        </section>
      )}
    </>
  );
}
