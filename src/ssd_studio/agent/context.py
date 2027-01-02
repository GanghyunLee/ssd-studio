"""Runtime Context (docs/architecture.md 6).

매 턴 현재 프로젝트, Workspace, 실행 환경, 터미널, 산출물을 모델에 알려 준다. agent-loom이 이 내용을
"지시가 아닌 참고 데이터" 블록으로 감싸므로 여기에는 사실만 적는다. Claude Runtime은 시스템
프롬프트와 이 블록을 합쳐 길이를 제한하므로 항목 수와 전체 길이를 묶어 둔다.
명시적인 팀 요청의 고정 역할 지침은 런타임 참고 데이터와 분리한다.
"""

from __future__ import annotations

import logging
import platform
from collections.abc import Callable, Sequence

from agent_core import ContextItem, ContextRequest, InstructionContextItem, ToolError

from ssd_studio.agent.delegation import ALLOW_LOCAL_DELEGATION, team_requested
from ssd_studio.agent.groups import TargetGroup, selected_group
from ssd_studio.agent.scope import WorkspaceScope, artifact_target, dev_path, one_line
from ssd_studio.errors import NotFoundError, StudioError
from ssd_studio.models import Environment

logger = logging.getLogger(__name__)

SOURCE = "ssd_studio"
MAX_CONTEXT_CHARS = 3_600
MAX_LISTED = 15
_TRUNCATED = "\n… (truncated)"


class StudioContextProvider:
    def __init__(self, scope: WorkspaceScope, *, team_prompt: str | None = None) -> None:
        self._scope = scope
        self._team_prompt = team_prompt
        self.name = "dev_studio" if scope.dev else SOURCE
        self._studio = "Dev Studio" if scope.dev else "SSD Studio"

    async def provide(self, request: ContextRequest) -> Sequence[ContextItem]:
        try:
            group = selected_group(self._scope, request.client_context)
        except ToolError as exc:
            return [ContextItem(source=self.name, title="Invalid target group", content=str(exc))]
        limit = request.client_context.get("max_subagents")
        active_id = request.client_context.get("active_terminal_id")
        try:
            default = self._scope.dev_environment(active_id) if self._scope.dev else None
        except StudioError:
            default = None
        lines = [
            *(group.lines() if group else []),
            f"Host: {platform.system()} {platform.release()}, hostname {platform.node()}. "
            f'{self._studio} and "local" environments run on this PC.',
            *(
                ["The user enabled Local LLM delegation for this message."]
                if request.client_context.get(ALLOW_LOCAL_DELEGATION) is True
                else []
            ),
            *(
                [f"Concurrent subagent limit: {limit}."]
                if not group and type(limit) is int and 1 <= limit <= 8
                else []
            ),
            *await self._workspace_lines(),
            *(
                []
                if group
                else _section(
                    "Default environment (id | label | location)"
                    if self._scope.dev
                    else "Environments (id | label | location)",
                    lambda: self._environment_lines(default),
                )
            ),
            *_section(
                (
                    "Matching workspace terminals in the default environment"
                    if self._scope.dev
                    else "Terminals of this workspace"
                )
                + " (id | title | environment | location | status | controller)",
                lambda: self._terminal_lines(active_id, group, default),
            ),
        ]
        if not self._scope.dev:
            lines += _section(
                "Artifacts of this project (name | environment id | path or command)",
                self._artifacts,
            )
        content = "\n".join(lines)
        if len(content) > MAX_CONTEXT_CHARS:
            content = content[: MAX_CONTEXT_CHARS - len(_TRUNCATED)] + _TRUNCATED
        runtime = ContextItem(
            source=self.name, title=f"{self._studio} runtime context", content=content
        )
        if self._team_prompt and team_requested(request.client_context):
            return [
                InstructionContextItem(
                    source=self.name,
                    title="Agent team for this request only",
                    content=(
                        f"{self._team_prompt} Wait for each prerequisite and hand off findings "
                        "and paths. Stop on failure or missing results. Report gaps to the user."
                    ),
                ),
                runtime,
            ]
        return [runtime]

    async def _workspace_lines(self) -> list[str]:
        scope = self._scope
        projects = scope.services.projects
        lines: list[str] = []
        if scope.dev:
            root = dev_path(scope.workspace_path)
        else:
            root = one_line(scope.workspace_path, 200)
            try:
                project = projects.get(scope.project_id)
            except NotFoundError:
                return [f"Project: no longer registered in {self._studio}."]
            except StudioError as exc:
                return [_unavailable("Project", scope.workspace_path, exc)]
            git = "git repository" if project.is_git else "not a git repository"
            lines.append(
                f"Project: {one_line(project.name, 80)} | {one_line(project.path, 200)} | {git}"
            )

        # 등록 해제와 일시적인 Git 오류를 구분한다. Git 오류에 원본 경로가 포함될 수 있다.
        try:
            workspaces = await projects.workspaces(scope.project_id)
        except NotFoundError:
            return [f"Project: no longer registered in {self._studio}."]
        except StudioError as exc:
            if scope.dev:
                return [f"Workspace: {root} (branch details temporarily unavailable)"]
            return [*lines, _unavailable("Workspace", scope.workspace_path, exc)]
        workspace = next((w for w in workspaces if w.id == scope.workspace_id), None)
        if workspace is None:
            lines.append(f"Workspace: {root} (no longer listed by {self._studio})")
        else:
            kind = "project root" if workspace.kind == "root" else "git worktree"
            branch = f"branch {one_line(workspace.branch, 80)}" if workspace.branch else "no branch"
            if not scope.dev:
                root = one_line(workspace.path, 200)
            lines.append(f"Workspace: {root} | {kind} | {branch} | id {workspace.id}")
        return lines

    def _environment_lines(self, default: Environment | None) -> list[str]:
        lines: list[str] = []
        if self._scope.dev:
            environments = [default] if default else []
        else:
            environments = self._scope.services.environments.list()
        for env in environments:
            env_id = one_line(env.id, 256 if self._scope.dev else 40)
            line = f"{env_id} | {one_line(env.label, 40)} | {env.location}"
            if env.location == "remote" and env.detail:
                line += f" | {one_line(env.detail, 40)}"
            lines.append(line if env.available else f"{line} | unavailable")
        if default and default.kind == "ssh":
            lines.append(
                "SSH shell starts in the remote login directory. Workspace files are local."
            )
        if default and default.kind == "wsl":
            lines.append(
                "WSL shell starts in the mapped workspace. Studio maps the path automatically."
            )
        return lines

    def _terminal_lines(
        self, active_id: object, group: TargetGroup | None, default: Environment | None
    ) -> list[str]:
        terminals = (
            self._scope.dev_terminals(default) if self._scope.dev else self._scope.terminals()
        )
        if group:
            active_id = None
            terminals = [t for t in terminals if group.includes(t)]
        # client_context는 신뢰하지 않는 입력이다. 실제로 있는 터미널을 가리킬 때만 쓴다.
        viewed = next((t for t in terminals if t.id == active_id), None)
        if viewed is not None:
            terminals = [viewed, *(t for t in terminals if t is not viewed)]
        lines: list[str] = []
        for terminal in terminals:
            env = terminal.environment
            status = terminal.status
            if terminal.status == "exited" and terminal.exit_code is not None:
                status = f"exited ({terminal.exit_code})"
            line = (
                f"{terminal.id} | {one_line(terminal.title, 40)} | {one_line(env.label, 40)} "
                f"| {env.location} | {status} | {terminal.controller}"
            )
            if terminal.sudo_prompt:
                line += " | sudo prompt: user input only"
            if not self._scope.dev and env.kind == "ssh" and not terminal.artifact_id:
                services = self._scope.services
                disk = services.disks.last_query(env.id)
                vm = services.vms.last_check(env.id)
                if disk == "failed" or vm.startswith("failed"):
                    line += f" | last disk inventory: {disk} | last VM status check: {vm}"
            note = self._scope.artifact_note(terminal)
            if note is not None:
                line += f" | {note}"
            lines.append(
                f"{line} | the user is viewing this terminal" if terminal is viewed else line
            )
        return lines

    def _artifacts(self) -> list[str]:
        scope = self._scope
        return [
            f"{one_line(a.name, 40)} | {one_line(a.environment_id, 40)} | {artifact_target(a, 120)}"
            for a in scope.services.artifacts.list(scope.project_id)
        ]


def _unavailable(what: str, path: str, exc: StudioError) -> str:
    """조회 실패를 알리는 줄. 없어졌다고 말하지 않는다."""
    return (
        f"{what}: {one_line(path, 200)} (details are temporarily unavailable: "
        f"{one_line(exc.message, 160)}; this does not mean it was removed)"
    )


def _section(title: str, produce: Callable[[], list[str]]) -> list[str]:
    """목록 한 구역. 한 구역을 읽지 못해도 나머지 Context는 내보낸다."""
    try:
        items = produce()
    except Exception:
        logger.warning("Runtime Context 구역을 만들지 못했다: %s", title, exc_info=True)
        return [f"{title}: (unavailable)"]
    if not items:
        return [f"{title}: none"]
    shown = [f"- {item}" for item in items[:MAX_LISTED]]
    if len(items) > MAX_LISTED:
        shown.append(f"- … and {len(items) - MAX_LISTED} more")
    return [f"{title}:", *shown]
