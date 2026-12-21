import { Copy, Download, RotateCw } from "lucide-react";
import type { StudioUpdates } from "../../state/updates";
import { Button } from "../ui/Button";
import { InlineError } from "../ui/Feedback";
import { useNotify } from "../ui/Toasts";
import { useReloading } from "./settingsCommon";

export function UpdateSettings({ updates }: { updates: StudioUpdates }) {
  const { check, update, prepared, preparing, prepareError, prepare } = updates;
  const notify = useNotify();
  const { reload, reloading } = useReloading(check);
  const checking = check.status === "loading" || reloading;
  const executable = prepared?.version === update?.version ? prepared?.executable : undefined;
  const releaseUrl = update?.release_url ?? (check.error ? "https://github.com/GanghyunLee/ssd-studio/releases" : undefined);

  async function copyPath(path: string) {
    try {
      await navigator.clipboard.writeText(path);
      notify.info("새 실행 파일 경로를 복사했습니다.");
    } catch (error) {
      notify.error("실행 파일 경로를 복사할 수 없습니다", error);
    }
  }

  return (
    <section className="ss-settings-group" aria-labelledby="ss-settings-updates">
      <h4 id="ss-settings-updates" className="ss-settings-group__title">업데이트</h4>
      <div className="ss-settings-card ss-settings-row">
        <div className="ss-settings-row__main" role="status">
          <div className="ss-settings-row__title">
            {checking ? "GitHub 릴리스 확인 중…" : check.error ? "업데이트 확인 실패" :
              update ? `v${update.version} 업데이트 사용 가능` : "최신 버전입니다"}
          </div>
          {releaseUrl && (
            <div className="ss-settings-row__meta">
              <a href={releaseUrl} target="_blank" rel="noreferrer">GitHub 릴리스 보기</a>
              {update && !update.asset_name && " · 릴리스 페이지에서 배포 파일 확인"}
            </div>
          )}
        </div>
        <div className="ss-settings-row__actions">
          <Button size="sm" busy={checking} disabled={preparing} icon={<RotateCw size={14} aria-hidden />} onClick={reload}>
            업데이트 확인
          </Button>
          {update?.can_prepare && !executable && (
            <Button
              size="sm"
              variant="primary"
              busy={preparing}
              disabled={checking}
              icon={<Download size={14} aria-hidden />}
              onClick={() => void prepare()}
            >
              {preparing ? "다운로드 및 압축 해제 중…" : "새 버전 준비"}
            </Button>
          )}
        </div>
      </div>
      {check.error ? <InlineError error={check.error} /> : null}
      {prepareError ? <InlineError title="업데이트를 준비하지 못했습니다" error={prepareError} /> : null}
      {executable && (
        <div className="ss-settings-update-ready" role="status">
          <p>새 버전이 준비됐습니다. 현재 Studio를 종료한 뒤 아래 경로를 탐색기에서 여세요.</p>
          <code>{executable}</code>
          <div>
            <Button size="sm" icon={<Copy size={14} aria-hidden />} onClick={() => void copyPath(executable)}>
              경로 복사
            </Button>
          </div>
        </div>
      )}
    </section>
  );
}
