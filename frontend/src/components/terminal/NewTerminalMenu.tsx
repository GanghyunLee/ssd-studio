import { KeyRound, Plus, RefreshCw, RotateCw } from "lucide-react";
import type { Environment } from "../../api";
import { useEnvironments, useRefreshEnvironments } from "../../state/catalog";
import { useShell } from "../layout/shellContext";
import { MenuButton, type MenuItem, type MenuSection } from "../ui/Menu";
import { useNotify } from "../ui/Toasts";
import { groupEnvironments, LOCATION_META, unavailableReason } from "./environment";

function environmentItem(environment: Environment, onOpen: (environment: Environment) => void): MenuItem {
  const { Icon } = LOCATION_META[environment.location];
  return {
    id: environment.id,
    label: environment.label,
    description: environment.available ? environment.detail || undefined : unavailableReason(environment),
    icon: (
      <span className="ss-location-icon" data-location={environment.location}>
        <Icon size={14} aria-hidden />
      </span>
    ),
    disabled: !environment.available,
    onSelect: () => onOpen(environment),
  };
}

/** "+" of the tab strip: detected environments grouped by execution target. */
export function NewTerminalMenu({ onOpen }: { onOpen: (environment: Environment) => void }) {
  const environments = useEnvironments();
  const refreshEnvironments = useRefreshEnvironments();
  const notify = useNotify();
  const { openSettings } = useShell();

  function refresh() {
    refreshEnvironments().then(
      () => notify.info("실행 환경을 다시 탐지했습니다."),
      (error: unknown) => notify.error("실행 환경을 다시 탐지하지 못했습니다", error),
    );
  }

  const sections: MenuSection[] = [];
  if (environments.data) {
    const groups = groupEnvironments(environments.data);
    for (const group of groups) {
      sections.push({
        id: group.location,
        label: group.label,
        items: group.environments.map((environment) => environmentItem(environment, onOpen)),
      });
    }
    if (!groups.some((group) => group.location === "remote")) {
      sections.push({
        id: "remote-empty",
        label: LOCATION_META.remote.label,
        items: [
          {
            id: "no-ssh",
            label: "등록된 SSH 호스트가 없습니다",
            disabled: true,
            onSelect: () => {},
          },
        ],
      });
    }
  } else if (environments.status === "error") {
    sections.push({
      id: "error",
      items: [
        {
          id: "retry",
          label: "실행 환경을 불러오지 못했습니다",
          description: "다시 불러오기",
          icon: <RotateCw size={14} aria-hidden />,
          onSelect: environments.reload,
        },
      ],
    });
  } else {
    sections.push({
      id: "loading",
      items: [{ id: "loading", label: "실행 환경을 확인하는 중…", disabled: true, onSelect: () => {} }],
    });
  }
  sections.push({
    id: "manage",
    items: [
      {
        id: "refresh-environments",
        label: "실행 환경 다시 탐지",
        description: "새로 설치한 셸·WSL 배포판 찾기",
        icon: <RefreshCw size={14} aria-hidden />,
        onSelect: refresh,
      },
      {
        id: "ssh-hosts",
        label: "SSH 호스트 관리…",
        icon: <KeyRound size={14} aria-hidden />,
        onSelect: () => openSettings("ssh"),
      },
    ],
  });

  return (
    <MenuButton label="새 터미널" className="ss-tabs__new" sections={sections} align="start">
      <Plus size={16} aria-hidden />
    </MenuButton>
  );
}
