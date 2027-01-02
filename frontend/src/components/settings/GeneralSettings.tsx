import { ArrowDown, ArrowLeft, ArrowRight, CornerDownRight, MonitorCog, Moon, Sun, type LucideIcon } from "lucide-react";
import { useId } from "react";
import { TERMINAL_FONT_SIZES, usePreferences, type ThemePreference } from "../../state/preferences";
import { Field } from "../ui/Field";
import { SettingsHeader } from "./settingsCommon";

const THEMES: { id: ThemePreference; label: string; Icon: LucideIcon }[] = [
  { id: "dark", label: "다크", Icon: Moon },
  { id: "light", label: "라이트", Icon: Sun },
  { id: "system", label: "시스템 설정", Icon: MonitorCog },
];

export function GeneralSettings() {
  const preferences = usePreferences();
  const themeLabelId = useId();
  const gestureHintId = useId();

  return (
    <>
      <SettingsHeader title="일반" description="이 브라우저에 자동 저장됩니다." />

      <section className="ss-settings-group" aria-labelledby={themeLabelId}>
        <h4 id={themeLabelId} className="ss-settings-group__title">
          테마
        </h4>
        <div className="ss-settings-choices" role="radiogroup" aria-labelledby={themeLabelId}>
          {THEMES.map(({ id, label, Icon }) => (
            <label key={id} className="ss-settings-choice" data-checked={preferences.theme === id || undefined}>
              <input
                type="radio"
                name="ss-theme"
                value={id}
                checked={preferences.theme === id}
                onChange={() => preferences.update({ theme: id })}
              />
              <Icon size={16} aria-hidden className="ss-settings-choice__icon" />
              {label}
            </label>
          ))}
        </div>
      </section>

      <section className="ss-settings-group">
        <h4 className="ss-settings-group__title">에이전트</h4>
        <label className="ss-check">
          <input type="checkbox" checked={preferences.completionNotifications}
            onChange={(event) => preferences.update({ completionNotifications: event.currentTarget.checked })} />
          작업 완료 알림
        </label>
        <label className="ss-check">
          <input type="checkbox" checked={preferences.mouseGestures} aria-describedby={gestureHintId}
            onChange={(event) => preferences.update({ mouseGestures: event.currentTarget.checked })} />
          마우스 제스처
        </label>
        <div className="ss-settings-gestures" id={gestureHintId}>
          <p>에이전트 패널에서 오른쪽 버튼으로 드래그 · Esc 취소</p>
          <div><CornerDownRight size={16} aria-hidden /> 아래로 그은 뒤 오른쪽으로 <strong>새 대화 (/clear)</strong></div>
          <div><ArrowDown size={16} aria-hidden /> 아래로 곧게 <strong>최신 메시지로 이동</strong></div>
          <div><ArrowLeft size={16} aria-hidden /> 왼쪽으로 <strong>이전 대화</strong> (Dev·SSD)</div>
          <div><ArrowRight size={16} aria-hidden /> 오른쪽으로 <strong>다음 대화</strong> (Dev·SSD)</div>
        </div>
      </section>

      <section className="ss-settings-group">
        <h4 className="ss-settings-group__title">터미널</h4>
        <div className="ss-settings-font">
          <Field label="글꼴 크기">
            <select
              className="ss-select"
              value={preferences.terminalFontSize}
              onChange={(event) => preferences.update({ terminalFontSize: Number(event.currentTarget.value) })}
            >
              {TERMINAL_FONT_SIZES.map((size) => (
                <option key={size} value={size}>
                  {size}px
                </option>
              ))}
            </select>
          </Field>
          <div
            className="ss-settings-preview"
            style={{ fontSize: preferences.terminalFontSize }}
            aria-label="터미널 글꼴 미리보기"
            role="img"
          >
            <span className="ss-settings-preview__prompt">PS C:\work&gt;</span> nvme list
            <br />
            <span className="ss-settings-preview__muted"># 한글 미리보기: 장치 목록 조회</span>
          </div>
        </div>
      </section>
    </>
  );
}
