import { Snowflake } from "lucide-react";
import { useId, useState } from "react";
import { useBootstrap } from "../../state/catalog";
import { useApi } from "../../state/StudioContext";
import { useResource } from "../../state/useResource";
import { Button } from "../ui/Button";
import { Badge, InlineError } from "../ui/Feedback";
import { LoadingBlock } from "../ui/Spinner";
import { SsdProfilesDialog, type SsdProfileAction } from "./SsdProfilesDialog";
import "./SsdProfilePanel.css";

export function SsdProfilePanel() {
  const enabled = useBootstrap().features.freeze_dry;
  const api = useApi();
  const headingId = useId();
  const [action, setAction] = useState<SsdProfileAction | null>(null);
  const profiles = useResource(enabled ? "profiles" : null, (signal) => api.listSsdProfiles(signal));

  function close() {
    setAction(null);
    profiles.reload();
  }

  return (
    <section className="ss-ssd-profile-panel" aria-labelledby={headingId}>
      <header className="ss-ssd-profile-panel__row">
        <h2 id={headingId}>
          <Snowflake size={16} aria-hidden />
          SSD 동결건조
        </h2>
        {enabled ? <>
          <Button size="sm" variant="primary" onClick={() => setAction({ page: "capture" })}>로컬 NVMe 수집</Button>
          <Button size="sm" onClick={() => setAction({ page: "remote" })}>SSH Linux 수집</Button>
          <Button size="sm" onClick={() => setAction({ page: "edit" })}>규칙으로 만들기</Button>
          <Button size="sm" variant="ghost" onClick={profiles.reload}>새로고침</Button>
        </> : <Badge tone="subtle">예정</Badge>}
      </header>
      {enabled ? <>
        <p>NVMe 응답을 수집하거나 규칙을 직접 만들어 재생을 검사합니다. VM 연결에는 동결건조 확장을 지원하는 Linux 호스트의 QEMU가 필요합니다.</p>
        {profiles.status === "loading" && <LoadingBlock>프로파일 목록을 읽는 중…</LoadingBlock>}
        {profiles.error != null && <InlineError error={profiles.error} onRetry={profiles.reload} />}
        {profiles.data && (profiles.data.profiles.length === 0 ? <p>저장한 SSD 프로파일이 없습니다.</p> :
          <ul className="ss-vm-list" aria-label="저장한 프로파일">
            {profiles.data.profiles.map((profile) => (
              <li className="ss-vm-list__item" key={profile.id}>
                <div className="ss-vm-list__main">
                  <div className="ss-ssd-profile-panel__row">
                    <strong>{profile.name}</strong><code className="ss-muted" title={profile.id}>{profile.id.slice(0, 8)}</code>
                  </div>
                  <span className="ss-muted">장치 수집 {profile.captured_count}개 · 직접 정의 {profile.rule_count - profile.captured_count}개</span>
                </div>
                <div className="ss-ssd-profile-panel__row">
                  <Button size="sm" onClick={() => setAction({ page: "open", id: profile.id })}>규칙 보기</Button>
                  <Button size="sm" variant="ghost" onClick={() => setAction({ page: "delete", profile })}>삭제</Button>
                </div>
              </li>
            ))}
          </ul>
        )}
        {action && <SsdProfilesDialog action={action} onClose={close} />}
      </> : <p>실제 SSD 응답을 프로파일로 저장하고 여러 VM에 적용하는 기능을 준비 중입니다.</p>}
    </section>
  );
}
