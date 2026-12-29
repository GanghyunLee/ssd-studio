import { ShieldExclamationPoint } from "lucide-react";
import type { Bootstrap } from "../../api";
import { useBootstrap } from "../../state/catalog";
import type { StudioUpdates } from "../../state/updates";
import { Badge } from "../ui/Feedback";
import { UpdateSettings } from "./UpdateSettings";
import { SettingsNotice, useDevStudio } from "./settingsCommon";

const FEATURES: { key: keyof Bootstrap["features"]; label: string }[] = [
  { key: "freeze_dry", label: "SSD 프로파일 (동결건조)" },
  { key: "vm", label: "가상 머신 (QEMU)" },
  { key: "sds_cli", label: "sds CLI" },
  { key: "codex", label: "Codex 런타임" },
];

const ROADMAP_STATUS = {
  complete: { label: "구현 완료", tone: "success" },
  partial: { label: "일부 구현", tone: "warning" },
  planned: { label: "예정 · 미구현", tone: "subtle" },
} as const;

// Keep the stage summaries in sync with docs/roadmap.md.
const ROADMAP: {
  stage: number;
  title: string;
  summary: string;
  remaining?: string;
  status: keyof typeof ROADMAP_STATUS;
}[] = [
  {
    stage: 1,
    title: "Foundation",
    summary: "agent-loom 패키지 의존, 저장소 분리, 범용 에이전트 UI 재사용",
    status: "complete",
  },
  {
    stage: 2,
    title: "SSD Studio MVP",
    summary: "프로젝트, Worktree, 터미널, SSH, 모델 선택, 에이전트 연동",
    status: "complete",
  },
  {
    stage: 3,
    title: "Agent Integration",
    summary:
      "허용 디스크와 시스템 디스크 판별, Claude 셸 정책, Codex 연동, Worktree 검토, SSH·WSL 배포, sds 조회, 공유 터미널 안정화",
    remaining: "실제 SSH·SSD 검증, OS 장치 접근 제어, 데스크톱 셸 패키징",
    status: "partial",
  },
  {
    stage: 4,
    title: "SSD Freeze-Dry",
    summary: "로컬 NVMe 응답 수집, 프로파일 관리와 재생 검사, 전용 QEMU에서 정적 응답 재현",
    remaining: "Security Send/Receive 자동 수집, 실제 장치와 게스트 검증",
    status: "partial",
  },
  {
    stage: 5,
    title: "Virtual Machine Integration",
    summary: "Linux·Windows 호스트의 격리된 QEMU 영구 VM, Linux·Windows Server 2025 게스트 프로필, Linux 호스트의 임시 이미지, 설치 ISO 관리, 사용자 시리얼 콘솔과 그래픽 콘솔",
    remaining: "게스트 에이전트 제어, 실제 장치 검증",
    status: "partial",
  },
  {
    stage: 6,
    title: "Advanced Emulation",
    summary: "상태 머신, 동적 SMART, 오류 주입, Windows/Linux Guest 검증",
    status: "planned",
  },
  {
    stage: 7,
    title: "Automated QA",
    summary: "Build → Deploy → Test → Analyze → Fix → Retest",
    status: "planned",
  },
];

export function AboutSettings({ updates }: { updates?: StudioUpdates }) {
  const bootstrap = useBootstrap();
  const dev = useDevStudio();
  const features = dev ? FEATURES.filter(({ key }) => key !== "vm" && key !== "freeze_dry") : FEATURES;

  return (
    <>
      <div className="ss-settings-about">
        <span className="ss-settings-about__mark" aria-hidden>
          <svg viewBox="0 0 32 32" width="28" height="28">
            <rect x="7" y="9" width="18" height="14" rx="2.5" fill="none" stroke="currentColor" strokeWidth="2" />
            <path d="M11 13.5h4M11 17h7" stroke="currentColor" strokeWidth="2" strokeLinecap="round" />
            <path d="M21 13.5v5" stroke="var(--ss-text)" strokeWidth="2" strokeLinecap="round" />
          </svg>
        </span>
        <div>
          <h3 className="ss-settings-about__name">SSD Studio</h3>
          <p className="ss-settings-about__version ss-mono">v{bootstrap.version}</p>
        </div>
      </div>

      {updates && <UpdateSettings updates={updates} />}

      {navigator.userAgent.endsWith(" SSDStudioDesktop") && (
        <div className="ss-settings-row">
          <div className="ss-settings-row__main">
            <span className="ss-settings-row__title">화면 복구 · Ctrl+Shift+R</span>
            <span className="ss-muted">자동 재출력 설정과 최근 결과를 확인합니다.</span>
          </div>
          <a href="/_studio/display-recovery" target="_blank" rel="noopener noreferrer">
            화면 복구 열기
          </a>
        </div>
      )}

      <dl className="ss-settings-dl">
        <dt>사용자</dt>
        <dd>{bootstrap.user.name}</dd>
        <dt>호스트</dt>
        <dd>
          {bootstrap.host.hostname} <span className="ss-muted">· {bootstrap.host.os}</span>
        </dd>
      </dl>

      <section className="ss-settings-group" aria-labelledby="ss-settings-features">
        <h4 id="ss-settings-features" className="ss-settings-group__title">
          기능 상태
        </h4>
        <ul className="ss-settings-card ss-settings-list">
          {features.map(({ key, label }) => (
            <li key={key} className="ss-settings-row ss-settings-row--compact">
              <div className="ss-settings-row__main">
                <span className="ss-settings-row__title">{label}</span>
              </div>
              <div className="ss-settings-row__actions">
                {bootstrap.features[key] ? (
                  <Badge tone="success">사용 가능</Badge>
                ) : (
                  <Badge tone="subtle">사용 불가</Badge>
                )}
              </div>
            </li>
          ))}
        </ul>
      </section>

      {!dev && <section className="ss-settings-group" aria-labelledby="ss-settings-roadmap">
        <details>
          <summary id="ss-settings-roadmap">로드맵</summary>
          <ol className="ss-settings-card ss-settings-list">
            {ROADMAP.map((item) => {
              const unavailable = (item.stage === 5 && !bootstrap.features.vm)
                || (item.stage === 4 && !bootstrap.features.freeze_dry);
              const status = unavailable ? "planned" : item.status;
              return (
                <li key={item.stage} className="ss-settings-row" data-unavailable={status === "planned" || undefined}>
                  <div className="ss-settings-row__main">
                    <div className="ss-settings-row__title">
                      <span className="ss-settings-roadmap__stage">{item.stage}</span>
                      <span className="ss-truncate">{item.title}</span>
                    </div>
                    <div className="ss-settings-row__meta">{item.summary}</div>
                    {item.remaining && status !== "planned" && (
                      <div className="ss-settings-row__meta">남은 작업 · {item.remaining}</div>
                    )}
                  </div>
                  <div className="ss-settings-row__actions">
                    <Badge tone={ROADMAP_STATUS[status].tone}>{ROADMAP_STATUS[status].label}</Badge>
                  </div>
                </li>
              );
            })}
          </ol>
        </details>
      </section>}

      <SettingsNotice icon={<ShieldExclamationPoint size={14} aria-hidden />}>
        {dev
          ? "에이전트 명령은 패턴으로 검사하므로 모든 위험을 감지할 수 없습니다. 명령 실행 권한은 운영체제 계정의 권한을 따릅니다."
          : "안전 검사는 에이전트가 전달한 명령 문자열을 패턴으로 판정합니다. 마지막 디스크 목록으로 시스템 디스크와 장치 이름을 판별합니다. 실제 장치 접근은 운영체제 계정의 권한을 따릅니다."}
      </SettingsNotice>
    </>
  );
}
