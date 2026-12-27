import { ArrowDown, ArrowLeft, ArrowRight, CornerDownRight, MonitorCog, Moon, Sun, type LucideIcon } from "lucide-react";
import { useId } from "react";
import { TERMINAL_FONT_SIZES, usePreferences, type ThemePreference } from "../../state/preferences";
import { Field } from "../ui/Field";
import { SettingsHeader } from "./settingsCommon";

const THEMES: { id: ThemePreference; label: string; description: string; Icon: LucideIcon }[] = [
  { id: "dark", label: "다크", description: "어두운 배경", Icon: Moon },
  { id: "light", label: "라이트", description: "밝은 배경", Icon: Sun },
  { id: "system", label: "시스템", description: "운영체제 설정을 따름", Icon: MonitorCog },
];

export function GeneralSettings() {
  const preferences = usePreferences();
  const themeLabelId = useId();
  const gestureHintId = useId();

  return (
    <>
      <SettingsHeader title="일반" description="변경 사항은 바로 적용되고 이 브라우저에 저장됩니다." />

      <section className="ss-settings-group" aria-labelledby={themeLabelId}>
        <h4 id={themeLabelId} className="ss-settings-group__title">
          테마
        </h4>
        <div className="ss-settings-choices" role="radiogroup" aria-labelledby={themeLabelId}>
          {THEMES.map(({ id, label, description, Icon }) => (
            <label key={id} className="ss-settings-choice" data-checked={preferences.theme === id || undefined}>
              <input
                type="radio"
                name="ss-theme"
                value={id}
                checked={preferences.theme === id}
                onChange={() => preferences.update({ theme: id })}
              />
              <Icon size={16} aria-hidden className="ss-settings-choice__icon" />
              <span className="ss-settings-choice__text">
                <span className="ss-settings-choice__label">{label}</span>
                <span className="ss-settings-choice__description">{description}</span>
              </span>
            </label>
          ))}
        </div>
      </section>

      <section className="ss-settings-group">
        <h4 className="ss-settings-group__title">에이전트</h4>
        <label className="ss-check">
          <input type="checkbox" checked={preferences.mouseGestures} aria-describedby={gestureHintId}
            onChange={(event) => preferences.update({ mouseGestures: event.currentTarget.checked })} />
          마우스 제스처
        </label>
        <div className="ss-settings-gestures" id={gestureHintId}>
          <p>에이전트 영역에서 마우스 오른쪽 버튼을 누른 채 그린 뒤 놓으세요. Esc로 취소할 수 있습니다.</p>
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
