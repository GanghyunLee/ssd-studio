import type { ReactNode, Ref } from "react";
import { usePreferences } from "../../state/preferences";
import { AgentMouseGestures, type ConversationNavigation } from "./AgentMouseGestures";
import { ProviderIcon } from "./ProviderIcon";

export function AgentPanelHeader({ kind, titleRef, scope, scopeTitle, navigation, children }: {
  kind?: string;
  titleRef?: Ref<HTMLHeadingElement>;
  scope?: ReactNode;
  scopeTitle?: string;
  navigation?: ConversationNavigation;
  children?: ReactNode;
}) {
  const { mouseGestures } = usePreferences();
  return (
    <>
      {mouseGestures && <AgentMouseGestures navigation={navigation} />}
      <div className="ss-agent__bar">
        <ProviderIcon kind={kind} size={15} className="ss-agent__bar-icon" />
        <h2 ref={titleRef} className="ss-agent__title ss-truncate" tabIndex={-1}
          aria-label="에이전트" aria-description={typeof scope === "string" ? scope : undefined} title={scopeTitle}>
          {scope ?? "에이전트"}
        </h2>
        {children}
      </div>
    </>
  );
}
