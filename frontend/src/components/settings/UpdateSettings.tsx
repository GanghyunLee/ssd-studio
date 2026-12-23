import { Copy, Download, RotateCw } from "lucide-react";
import { useEffect } from "react";
import type { StudioUpdates } from "../../state/updates";
import { Button } from "../ui/Button";
import { ConfirmDialog } from "../ui/Dialog";
import { InlineError } from "../ui/Feedback";
import { useNotify } from "../ui/Toasts";
import { useReloading } from "./settingsCommon";

export function UpdateSettings({ updates }: { updates: StudioUpdates }) {
  const {
    check, update, prepared, preparing, prepareError, prepare, canRestart, failure,
    applying, restarting, applyError, apply, reloadLocal, confirmVersion, closeConfirmation,
  } = updates;
  const notify = useNotify();
  const { reload, reloading } = useReloading(check);
  const checking = check.status === "loading" || reloading;
  const executable = prepared?.executable;
  const busy = applying || restarting;
  const releaseUrl = update?.release_url ?? (check.error ? "https://github.com/GanghyunLee/ssd-studio/releases" : undefined);

  useEffect(reloadLocal, [reloadLocal]);

  function refresh() {
    reloadLocal();
    reload();
  }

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
          {update?.notice && <div className="ss-settings-row__meta">{update.notice}</div>}
        </div>
        <div className="ss-settings-row__actions">
          <Button size="sm" busy={checking} disabled={preparing || busy} icon={<RotateCw size={14} aria-hidden />} onClick={refresh}>
            업데이트 확인
          </Button>
          {update?.can_prepare && prepared?.version !== update.version && (
            <Button
              size="sm"
              variant="primary"
              busy={preparing}
              disabled={checking || busy}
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
      {applyError ? <InlineError title="업데이트를 적용하지 못했습니다" error={applyError} /> : null}
      {failure && (
        <div className="ss-settings-update-ready" role="alert">
          <p>{failure.reason}</p>
          <p>업데이트 로그 <code>{failure.log_path}</code></p>
        </div>
      )}
      {prepared && executable && (
        <div className="ss-settings-update-ready">
          <p role="status">{restarting ? "SSD Studio를 종료하고 새 버전을 시작합니다…" : `v${prepared.version} 업데이트가 준비됐습니다.`}</p>
          {canRestart && (
            <Button
              size="sm"
              variant="primary"
              busy={applying}
              disabled={restarting || preparing || confirmVersion !== null}
              icon={<RotateCw size={14} aria-hidden />}
              onClick={() => void apply(prepared.version)}
            >
              업데이트 후 재시작
            </Button>
          )}
          <p>수동으로 실행하려면 Studio를 종료한 뒤 아래 파일을 여세요. <code>--data-dir</code>을 사용 중이면 같은 경로를 지정하세요.</p>
          <code>{executable}</code>
          <div>
            <Button size="sm" icon={<Copy size={14} aria-hidden />} onClick={() => void copyPath(executable)}>
              경로 복사
            </Button>
          </div>
        </div>
      )}
      {confirmVersion && (
        <ConfirmDialog
          title="실행 중인 작업을 종료하시겠습니까?"
          message="업데이트 후 재시작하면 열린 터미널과 실행 중인 에이전트 작업이 종료됩니다."
          confirmLabel="종료하고 재시작"
          tone="danger"
          onConfirm={() => apply(confirmVersion, true)}
          onClose={closeConfirmation}
        />
      )}
    </section>
  );
}
