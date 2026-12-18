"""에이전트 하나가 볼 수 있는 범위. Tool과 Context가 같은 규칙을 쓰게 한 곳에 둔다."""

from __future__ import annotations

import re
from dataclasses import dataclass

from ssd_studio.agent.terminal_input import TerminalInputs
from ssd_studio.errors import NotFoundError
from ssd_studio.models import Environment, Terminal
from ssd_studio.services import StudioServices

_BLANK = re.compile(r"[\s\x00-\x1f\x7f]+")


@dataclass(frozen=True)
class WorkspaceScope:
    """Hub가 (Workspace, Provider)별 앱을 만들 때 고정한다. 대화 중에는 바뀌지 않는다."""

    services: StudioServices
    project_id: str
    workspace_id: str
    workspace_path: str
    terminal_inputs: TerminalInputs
    """공유 터미널마다 에이전트가 보낸 입력. Hub가 하나를 가지고 모든 앱이 함께 쓴다."""

    def owns(self, terminal: Terminal) -> bool:
        """이 Workspace의 터미널이거나 어느 Workspace에도 속하지 않은 터미널인가.

        다른 프로젝트의 터미널을 이 대화의 에이전트가 조작하지 못하게 하는 기준이다.
        """
        return terminal.workspace_id is None or terminal.workspace_id == self.workspace_id

    def terminals(self) -> list[Terminal]:
        return [t for t in self.services.terminals.list() if self.owns(t)]

    def find_terminal(self, terminal_id: str) -> Terminal | None:
        try:
            terminal = self.services.terminals.get(terminal_id)
        except NotFoundError:
            return None
        return terminal if self.owns(terminal) else None

    def find_environment(self, environment_id: str) -> Environment | None:
        try:
            return self.services.environments.get(environment_id)
        except NotFoundError:
            return None


def one_line(value: str, limit: int) -> str:
    """목록 한 줄에 넣을 수 있게 공백·제어 문자를 정리하고 길이를 제한한다."""
    text = _BLANK.sub(" ", value).strip()
    return text if len(text) <= limit else text[: limit - 1] + "…"


def target_label(environment: Environment) -> str:
    """모델에게 실행 대상을 알리는 표기. 예: `Ubuntu (WSL) [wsl]`, `lab1 [remote: root@host]`."""
    label = one_line(environment.label, 80)
    if environment.location == "remote" and environment.detail:
        return f"{label} [remote: {one_line(environment.detail, 80)}]"
    return f"{label} [{environment.location}]"
