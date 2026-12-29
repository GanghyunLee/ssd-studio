"""에이전트 하나가 볼 수 있는 범위. Tool과 Context가 같은 규칙을 쓰게 한 곳에 둔다."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

from ssd_studio.agent.terminal_input import TerminalInputs
from ssd_studio.errors import NotFoundError, StudioError
from ssd_studio.models import Artifact, Environment, Terminal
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
    """공유 터미널마다 에이전트가 보낸 입력. 같은 셸에 접근하는 모든 앱이 함께 쓴다."""
    dev: bool = False
    """Dev Studio는 공유 셸만 사용한다. Hub가 고정하며 클라이언트가 선택하지 않는다."""

    def owns(self, terminal: Terminal) -> bool:
        """이 Workspace에서 에이전트와 공유하는 터미널인가.

        다른 프로젝트의 터미널을 이 대화의 에이전트가 조작하지 못하게 하는 기준이다.
        """
        return (
            terminal.vm_id is None
            and (not self.dev or terminal.artifact_id is None)
            and terminal.workspace_id in (None, self.workspace_id)
        )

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

    def _dev_default_terminal(self, terminal: Terminal) -> bool:
        if terminal.workspace_id != self.workspace_id or terminal.host_changed:
            return False
        if terminal.environment.location == "remote":
            return True
        # A missing local or WSL cwd starts in the user's home directory.
        if not terminal.cwd:
            return False
        if terminal.launch_cwd is None:
            return Path(os.path.normpath(terminal.cwd)).is_relative_to(self.workspace_path)
        # A shell stays at its launch target when the registered junction is retargeted.
        try:
            return Path(terminal.launch_cwd).is_relative_to(Path(self.workspace_path).resolve())
        except (OSError, RuntimeError, ValueError):
            return False

    def dev_environment(self, active_id: object) -> Environment | None:
        """Resolve the viewed shell on the server. Never default to another machine."""
        terminal = self.find_terminal(active_id) if isinstance(active_id, str) else None
        if (
            terminal is not None
            and terminal.status == "running"
            and self._dev_default_terminal(terminal)
        ):
            current = self.find_environment(terminal.environment.id)
            if (
                current is not None
                and current.available
                and current.connection_version == terminal.environment.connection_version
            ):
                return current
        return next(
            (e for e in self.services.environments.list() if e.available and e.location == "local"),
            None,
        )

    def dev_terminals(self, default: Environment | None) -> list[Terminal]:
        if default is None:
            return []
        return [
            t
            for t in self.terminals()
            if t.environment.id == default.id
            and self._dev_default_terminal(t)
            and t.environment.connection_version == default.connection_version
        ]

    def artifact_note(self, terminal: Terminal) -> str | None:
        """산출물 터미널 표시(docs 6.1): `runs artifact '<이름>' (not a shell)`. 셸이면 None.

        이름은 지금 등록된 산출물에서 찾고, 지워졌거나 찾지 못하면 터미널 제목을 쓴다.
        """
        if terminal.artifact_id is None:
            return None
        name = terminal.title
        try:
            artifacts: list[Artifact] = self.services.artifacts.list(self.project_id)
        except StudioError:
            artifacts = []
        for artifact in artifacts:
            if artifact.id == terminal.artifact_id:
                name = artifact.name
                break
        return f"runs artifact '{one_line(name, 60)}' (not a shell)"


# `command=` 표기에서 줄바꿈 자리. 공백으로 합치면 여러 문장이 한 문장처럼 보인다.
NEWLINE_MARK = " ⏎ "


def artifact_target(artifact: Artifact, limit: int) -> str:
    """산출물 목록 표기의 실행 대상 부분: `path=…` 또는 `command=…`(docs 9.1).

    `command`의 줄바꿈은 `⏎`로 보인다."""
    if artifact.kind == "command":
        command = (artifact.command or "").replace("\n", NEWLINE_MARK)
        return f"command={one_line(command, limit)}"
    return f"path={one_line(artifact.path or '', limit)}"


def dev_path(path: str) -> str:
    """Preserve repeated spaces in paths shown to the model."""
    if len(path) > 1024:
        return "(path too long to display, use relative paths)"
    return re.sub(r"[\x00-\x1f\x7f]", " ", path)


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
