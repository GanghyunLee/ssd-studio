import { Copy } from "lucide-react";
import { useState } from "react";
import { useApi } from "../../state/StudioContext";
import { useResource } from "../../state/useResource";
import { Button } from "../ui/Button";
import { Field } from "../ui/Field";
import { LoadingBlock } from "../ui/Spinner";
import { InlineError } from "../ui/Feedback";
import { useNotify } from "../ui/Toasts";
import { SettingsHeader, useDevStudio } from "./settingsCommon";

export function CliSettings() {
  const dev = useDevStudio();
  const api = useApi();
  const notify = useNotify();
  const status = useResource("cli-token", api.cliTokenStatus);
  const [token, setToken] = useState<string | null>(null);
  const [activeOverride, setActiveOverride] = useState<boolean | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const active = activeOverride ?? status.data?.active ?? false;

  async function copy(value: string, label: string) {
    try {
      await navigator.clipboard.writeText(value);
      notify.info(`${label}을 복사했습니다.`);
    } catch (failure) {
      notify.error(`${label}을 복사하지 못했습니다`, failure);
    }
  }

  async function change(issue: boolean) {
    setBusy(true);
    setError(null);
    try {
      if (issue) {
        const issued = await api.issueCliToken();
        setToken(issued.token);
      } else {
        await api.revokeCliToken();
        setToken(null);
      }
      setActiveOverride(issue);
    } catch (failure) {
      setError(failure);
    } finally {
      setBusy(false);
    }
  }

  const command = status.data ? `sds --port ${status.data.port} environments` : "";

  return (
    <>
      <SettingsHeader title="sds CLI" description={dev
        ? "Studio 전체의 프로젝트, 터미널, 실행 환경 등을 조회합니다."
        : "프로젝트, 터미널, 실행 환경과 디스크를 조회합니다."} />
      {status.status === "loading" && <LoadingBlock>토큰 상태 조회 중…</LoadingBlock>}
      {status.status === "error" && <InlineError title="토큰 상태 조회 실패" error={status.error} onRetry={status.reload} />}
      {status.data && (
        <div className="ss-form-grid">
          <p>API 포트 <code>{status.data.port}</code> · 토큰 {active ? "활성" : "없음"}</p>
          <div className="ss-field--wide">
            <div className="ss-settings-cli-copy">
              <code className="ss-settings-code">{command}</code>
              <Button size="sm" icon={<Copy size={13} aria-hidden />} onClick={() => void copy(command, "명령")}>명령 복사</Button>
            </div>
            <p className="ss-field__hint">SDS_TOKEN이 없으면 터미널에서 조회 토큰을 묻습니다.</p>
          </div>
          <p className="ss-field__hint ss-field--wide">토큰을 재발급하거나 서버를 재시작하면 이전 토큰이 폐기됩니다.</p>
          {token && (
            <div className="ss-field--wide ss-settings-cli-copy">
              <Field label="조회 토큰" hint="이 화면을 닫기 전에 복사하세요.">
                <input className="ss-input ss-input--mono" value={token} readOnly onFocus={(event) => event.target.select()} />
              </Field>
              <Button size="sm" disabled={busy} icon={<Copy size={13} aria-hidden />} onClick={() => void copy(token, "토큰")}>토큰 복사</Button>
            </div>
          )}
          {error != null && <div className="ss-field--wide"><InlineError error={error} /></div>}
          <div className="ss-field--wide ss-settings-row__actions">
            <Button disabled={busy} onClick={() => void change(true)}>{active ? "토큰 재발급" : "토큰 발급"}</Button>
            <Button variant="secondary" disabled={busy || !active} onClick={() => void change(false)}>토큰 폐기</Button>
          </div>
        </div>
      )}
    </>
  );
}
