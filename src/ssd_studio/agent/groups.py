"""Resolve the targets of one message from Studio state, never from client labels."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Annotated

from agent_core import ToolError
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ssd_studio.agent.scope import WorkspaceScope, one_line, target_label
from ssd_studio.models import Environment, Terminal

_Id = Annotated[str, Field(min_length=1, max_length=256)]
_INVALID = "Target group is invalid or has changed. Stop and ask the user to reselect its members."
_OUTSIDE = "Target is outside the selected group. Check terminal_list. Do not substitute a target."


class _EnvironmentRef(BaseModel, extra="forbid"):
    id: _Id
    version: _Id | None


class _ConsoleRef(BaseModel, extra="forbid"):
    id: _Id
    vm_id: _Id


class _Selection(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=40)
    environments: list[_EnvironmentRef] = Field(max_length=32)
    consoles: list[_ConsoleRef] = Field(max_length=32)


@dataclass(frozen=True)
class TargetGroup:
    name: str
    environments: dict[str, Environment]
    consoles: dict[str, Terminal]

    def includes(self, terminal: Terminal) -> bool:
        return (
            terminal.vm_id is None
            and not terminal.host_changed
            and terminal.environment.id in self.environments
        )

    def check_environment(self, environment_id: str) -> None:
        if environment_id not in self.environments:
            raise ToolError(_OUTSIDE)

    def check_terminal(self, terminal: Terminal | None) -> None:
        if terminal is None or not self.includes(terminal):
            raise ToolError(_OUTSIDE)

    def lines(self) -> list[str]:
        return [
            f"Selected target group ({len(self.environments) + len(self.consoles)} targets): "
            f"{self.name}. Full list: terminal_list.",
            *(
                f"- environment {one_line(e.id, 256)} | {target_label(e)}"
                for e in self.environments.values()
            ),
            *(
                f"- VM guest {one_line(t.vm_id or '', 64)} | POSIX serial terminal_id={t.id}"
                for t in self.consoles.values()
            ),
        ]


def selected_group(scope: WorkspaceScope, context: Mapping[str, object]) -> TargetGroup | None:
    if "target_group" not in context:
        return None
    if scope.dev:
        raise ToolError("Target groups are unavailable in Dev Studio.")
    try:
        selection = _Selection.model_validate(context["target_group"])
    except ValidationError as exc:
        raise ToolError(_INVALID) from exc
    count = len(selection.environments) + len(selection.consoles)
    if not 1 <= count <= 32:
        raise ToolError(_INVALID)
    available = {env.id: env for env in scope.services.environments.list()}
    environments: dict[str, Environment] = {}
    for ref in selection.environments:
        env = available.get(ref.id)
        if not env or not env.available or env.connection_version != ref.version:
            raise ToolError(_INVALID)
        environments[env.id] = env
    consoles: dict[str, Terminal] = {}
    if selection.consoles:
        live = {
            t.id: t
            for t in scope.services.terminals.list()
            if t.workspace_id == scope.workspace_id
            and t.vm_id
            and not t.host_changed
            and t.status == "running"
        }
        for console in selection.consoles:
            terminal = live.get(console.id)
            if not terminal or terminal.vm_id != console.vm_id:
                raise ToolError(_INVALID)
            consoles[terminal.id] = terminal
    if len(environments) + len(consoles) != count:
        raise ToolError(_INVALID)
    return TargetGroup(one_line(selection.name, 40), environments, consoles)
