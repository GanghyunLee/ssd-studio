import { CirclePlus, FilePlus2, FolderOpen, List, RefreshCw, Save, Snowflake, Trash2 } from "lucide-react";
import { useId, useState } from "react";
import { useBootstrap } from "../../state/catalog";
import { useApi } from "../../state/StudioContext";
import { useResource } from "../../state/useResource";
import { IconButton } from "../ui/Button";
import { Badge, InlineError } from "../ui/Feedback";
import { LoadingBlock } from "../ui/Spinner";
import { SsdCaptureControls } from "./SsdCaptureControls";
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
          <SsdCaptureControls onSelect={page => setAction({ page })} />
          <IconButton label="프로파일 파일 열기" icon={<FolderOpen size={17} />} onClick={() => setAction({ page: "import" })} />
          <IconButton label="규칙으로 만들기" icon={<FilePlus2 size={16} />} onClick={() => setAction({ page: "edit" })} />
          <IconButton label="프로파일 새로고침" icon={<RefreshCw size={15} />} onClick={profiles.reload} />
        </> : <Badge tone="subtle">예정</Badge>}
      </header>
      {enabled ? <>
        <p><strong>실제 SSD의 NVMe 응답을 캡처해 가상 SSD를 만듭니다.</strong>{" "}
          저장한 프로파일을 VM에 연결하면 실제 장치 없이도 같은 명령에 대한 응답을 재현할 수 있습니다.
          디스크의 파일은 복사하지 않습니다.</p>
        <p>VM 연결에는 Linux 호스트와 동결건조 지원 QEMU가 필요합니다.</p>
        {profiles.data?.storage_path && <p>자동 저장 위치 <code>{profiles.data.storage_path}</code></p>}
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
                <div className="ss-ssd-controls" role="group" aria-label={profile.name}>
                  <IconButton label="녹화 추가" icon={<CirclePlus size={17} />}
                    onClick={() => setAction({ page: "open", id: profile.id, intent: "append" })} />
                  <IconButton label="규칙 보기" icon={<List size={17} />} onClick={() => setAction({ page: "open", id: profile.id })} />
                  <IconButton label="프로파일을 파일로 저장" icon={<Save size={16} />}
                    onClick={() => setAction({ page: "open", id: profile.id, intent: "export" })} />
                  <IconButton label="삭제" tone="danger" icon={<Trash2 size={16} />} onClick={() => setAction({ page: "delete", profile })} />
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
