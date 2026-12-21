import { ShieldExclamationPoint } from "lucide-react";
import type { Bootstrap } from "../../api";
import { useBootstrap } from "../../state/catalog";
import type { StudioUpdates } from "../../state/updates";
import { Badge } from "../ui/Feedback";
import { UpdateSettings } from "./UpdateSettings";
import { SettingsNotice } from "./settingsCommon";

const FEATURES: { key: keyof Bootstrap["features"]; label: string }[] = [
  { key: "freeze_dry", label: "SSD 프로파일 (동결건조)" },
  { key: "vm", label: "가상 머신 (QEMU)" },
  { key: "sds_cli", label: "sds CLI" },
  { key: "codex", label: "Codex 런타임" },
];

/**
 * docs/roadmap.md. Stages 1–2 are this MVP. Stage 3 is partly implemented (environment roles,
 * per-terminal test SSDs, Claude shell command policy; docs/architecture.md section 7); the rest
 * of it and every later stage are not implemented.
 */
const ROADMAP: { stage: number; title: string; summary: string; inMvp: boolean; partial?: boolean }[] = [
  {
    stage: 1,
    title: "Foundation",
    summary: "agent-loom 패키지 의존, 저장소 분리, 범용 에이전트 UI 재사용",
    inMvp: true,
  },
  {
    stage: 2,
    title: "SSD Studio MVP",
    summary: "프로젝트, Worktree, 터미널, SSH, 모델 선택, 에이전트 연동",
    inMvp: true,
  },
  {
    stage: 3,
    title: "Agent Integration",
    summary:
      "실행 환경 역할·테스트 SSD 지정·Claude 셸 명령 정책(구현), sds CLI, 디스크 판별, 공유 터미널 안정화(OSC 133), 산출물 배포, 데스크톱 패키징",
    inMvp: false,
    partial: true,
  },
  {
    stage: 4,
    title: "SSD Freeze-Dry",
    summary: "실제 SSD 응답 수집, SSD 프로파일 관리, QEMU 정적 응답 재현",
    inMvp: false,
  },
  {
    stage: 5,
    title: "Virtual Machine Integration",
    summary: "QEMU VM 관리, Guest OS 터미널 통합, 에이전트 제어",
    inMvp: false,
  },
  {
    stage: 6,
    title: "Advanced Emulation",
    summary: "상태 머신, 동적 SMART, 오류 주입, Windows/Linux Guest 검증",
    inMvp: false,
  },
  {
    stage: 7,
    title: "Automated QA",
    summary: "Build → Deploy → Test → Analyze → Fix → Retest",
    inMvp: false,
  },
];

export function AboutSettings({ updates }: { updates?: StudioUpdates }) {
  const bootstrap = useBootstrap();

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

      <dl className="ss-settings-dl">
        <dt>사용자</dt>
        <dd>{bootstrap.user.name}</dd>
        <dt>호스트</dt>
        <dd>
          {bootstrap.host.hostname} <span className="ss-muted">· {bootstrap.host.os}</span>
        </dd>
        <dt>버전</dt>
        <dd className="ss-mono">{bootstrap.version}</dd>
      </dl>

      <section className="ss-settings-group" aria-labelledby="ss-settings-features">
        <h4 id="ss-settings-features" className="ss-settings-group__title">
          기능 상태
        </h4>
        <ul className="ss-settings-card ss-settings-list">
          {FEATURES.map(({ key, label }) => (
            <li key={key} className="ss-settings-row ss-settings-row--compact">
              <div className="ss-settings-row__main">
                <span className="ss-settings-row__title">{label}</span>
              </div>
              <div className="ss-settings-row__actions">
                {bootstrap.features[key] ? (
                  <Badge tone="success">사용 가능</Badge>
                ) : (
                  <Badge tone="subtle">미구현</Badge>
                )}
              </div>
            </li>
          ))}
        </ul>
      </section>

      <section className="ss-settings-group" aria-labelledby="ss-settings-roadmap">
        <h4 id="ss-settings-roadmap" className="ss-settings-group__title">
          로드맵
        </h4>
        <ol className="ss-settings-card ss-settings-list">
          {ROADMAP.map((item) => (
            <li key={item.stage} className="ss-settings-row" data-unavailable={!item.inMvp || undefined}>
              <div className="ss-settings-row__main">
                <div className="ss-settings-row__title">
                  <span className="ss-settings-roadmap__stage">{item.stage}</span>
                  <span className="ss-truncate">{item.title}</span>
                </div>
                <div className="ss-settings-row__meta">{item.summary}</div>
              </div>
              <div className="ss-settings-row__actions">
                {item.inMvp ? (
                  <Badge tone="accent">MVP</Badge>
                ) : item.partial ? (
                  <Badge tone="warning">일부 구현</Badge>
                ) : (
                  <Badge tone="subtle">예정 · 미구현</Badge>
                )}
              </div>
            </li>
          ))}
        </ol>
      </section>

      <SettingsNotice icon={<ShieldExclamationPoint size={14} aria-hidden />}>
        에이전트 명령 안전 검사는 패턴 기반 휴리스틱입니다. 스크립트나 외부 실행 파일을 통한 장치 접근은 탐지하지
        못하며, 사용자가 터미널에 직접 입력한 명령은 검사하지 않습니다. 장치 식별 기반 보호는 3단계 예정입니다.
      </SettingsNotice>
    </>
  );
}
