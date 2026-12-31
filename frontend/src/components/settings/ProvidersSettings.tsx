import { Bot, FileCode, RotateCw } from "lucide-react";
import { useId } from "react";
import { useAgentProviders, useBootstrap } from "../../state/catalog";
import { Button } from "../ui/Button";
import { Badge, EmptyState } from "../ui/Feedback";
import { ProviderRow } from "./ProviderRow";
import { LocalLLMsSettings } from "./LocalLLMsSettings";
import { SettingsHeader, SettingsListStatus, SettingsNotice, useReloading } from "./settingsCommon";

export function ProvidersSettings() {
  const providers = useAgentProviders();
  const { features } = useBootstrap();
  const { reloading, reload } = useReloading(providers);
  const headingId = useId();
  const catalog = providers.data;
  const list = catalog?.providers ?? [];
  // Local LLMs (managed and `providers.yaml` ones) are listed in their own section.
  const fileProviders = list.filter((provider) => !provider.managed && provider.kind !== "local");
  const hasCodex = fileProviders.some((provider) => provider.kind === "codex");

  return (
    <>
      <SettingsHeader
        title="Provider"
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

      <SettingsListStatus resource={providers} loading="Provider를 불러오는 중…" failure="Provider 목록을 불러오지 못했습니다" onRetry={reload} />

      {catalog && <LocalLLMsSettings providers={list} onChanged={providers.reload} />}

      {catalog && (
        <section className="ss-settings-group" aria-labelledby={headingId}>
          <h4 id={headingId} className="ss-settings-group__title">
            providers.yaml
          </h4>
          <SettingsNotice icon={<FileCode size={14} aria-hidden />}>
            수정 후 다시 불러오세요. API 키는 환경 변수 이름으로 지정합니다.
            <span className="ss-settings-path">
              <code className="ss-settings-code">{catalog.config_path}</code>
            </span>
            {!catalog.error && catalog.auto_delegate !== undefined && (
              <span className="ss-settings-path">
                독립 작업 자동 위임 {catalog.auto_delegate ? "켜짐" : "꺼짐"} · 모든 프로젝트의 Claude, Codex, Local LLM에 적용됩니다.
                파일 최상위에 <code className="ss-settings-code">auto_delegate: {catalog.auto_delegate ? "false" : "true"}</code>를
                설정하면 {catalog.auto_delegate ? "끌" : "켤"} 수 있습니다.
              </span>
            )}
            {features.codex && (
              <>
                {!hasCodex && !catalog.error && (
                  <span className="ss-settings-path">
                    기존 설정 파일에 Codex를 추가하려면 <code className="ss-settings-code">providers</code> 목록에{" "}
                    <code className="ss-settings-code">{"- {id: codex, kind: codex}"}</code>를 넣으세요.
                  </span>
                )}
                <span className="ss-settings-path">
                  SSD Studio 서버를 실행하는 계정에서 <code className="ss-settings-code">codex login</code>을 실행해
                  ChatGPT에 로그인하세요. SSD·Dev 채팅에서 Codex는 로컬 전체 권한으로 실행됩니다.
                  ZIP 설치 시 SSDStudio 폴더에서 PowerShell로{" "}
                  <code className="ss-settings-code">.\_internal\codex_cli_bin\bin\codex.exe login</code>을 실행할 수 있습니다.
                </span>
              </>
            )}
          </SettingsNotice>

          {catalog.error && (
            <div className="ss-settings-file-error" role="alert">
              <strong>providers.yaml을 읽지 못했습니다</strong>
              <span>{catalog.error}</span>
            </div>
          )}

          {fileProviders.length === 0 ? !catalog.error && (
            <EmptyState
              compact
              icon={<Bot size={18} aria-hidden />}
              title="추가 Provider 없음"
            />
          ) : (
            <ul className="ss-settings-card ss-settings-list" aria-label="Provider 목록">
              {fileProviders.map((provider) => (
                <ProviderRow key={provider.id} provider={provider} badge={<Badge tone="neutral">{provider.kind}</Badge>} />
              ))}
            </ul>
          )}
        </section>
      )}
    </>
  );
}
