"""프로젝트별 CLI 산출물 등록과 실행.

산출물 경로 규칙: 절대 경로는 그대로, 디렉터리 구분자가 있거나 `.`으로 시작하는 상대 경로는
실행 Workspace(기본은 프로젝트 루트) 기준, 구분자 없는 이름은 셸이 PATH에서 찾는 명령으로 본다.
worktree에서 실행하면 그 worktree의 빌드 결과를 쓰게 하기 위해서다. SSH 환경의 경로는
원격 경로이므로 손대지 않는다. WSL 환경에서는 Windows 경로를 `/mnt/<드라이브>/...`로 바꾼다
(wsl.conf의 automount root를 바꾼 배포판은 지원하지 않는다).
"""

from __future__ import annotations

import os
import re
import secrets
from typing import Annotated, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

from ssd_studio.errors import ConflictError, InvalidRequestError, NotFoundError
from ssd_studio.models import Artifact, Environment, ExecResult, Terminal
from ssd_studio.services.environments import EnvironmentService
from ssd_studio.services.events import EventBus
from ssd_studio.services.exec import DEFAULT_TIMEOUT, ExecService
from ssd_studio.services.projects import ProjectService, workspace_id_for
from ssd_studio.services.shell import (
    is_windows_path,
    join_command,
    join_windows_path,
    reject_control_chars,
    to_wsl_path,
)
from ssd_studio.services.state import StateStore, StudioState

_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
# TerminalService의 제목 길이 한도
MAX_TERMINAL_TITLE = 120


class TerminalPort(Protocol):
    """ArtifactService가 쓰는 TerminalService의 일부."""

    def get(self, terminal_id: str) -> Terminal: ...

    async def create(
        self,
        environment_id: str,
        *,
        workspace_id: str | None = None,
        cwd: str | None = None,
        title: str | None = None,
        cols: int = 120,
        rows: int = 30,
    ) -> Terminal: ...

    async def write_user_input(self, terminal_id: str, data: str) -> None: ...


class ArtifactSpec(BaseModel):
    """산출물 생성/수정 입력. 터미널에 그대로 입력되므로 제어 문자를 받지 않는다."""

    model_config = ConfigDict(extra="forbid")

    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
    path: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4096)]
    environment_id: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)
    ]
    args: list[str] = []
    cwd: Annotated[str, StringConstraints(strip_whitespace=True, max_length=4096)] | None = None
    description: str | None = Field(default=None, max_length=4000)

    @field_validator("name", "path", "cwd")
    @classmethod
    def _no_control(cls, value: str | None) -> str | None:
        if value is not None and _CONTROL.search(value):
            raise ValueError("제어 문자(줄바꿈 등)를 쓸 수 없다")
        return value

    @field_validator("cwd")
    @classmethod
    def _empty_cwd(cls, value: str | None) -> str | None:
        return value or None

    @field_validator("args")
    @classmethod
    def _args(cls, value: list[str]) -> list[str]:
        if any(_CONTROL.search(arg) for arg in value):
            raise ValueError("인수에 제어 문자(줄바꿈 등)를 쓸 수 없다")
        return value


class TerminalRunResult(BaseModel):
    terminal_id: str


RunMode = Literal["terminal", "capture"]


class ArtifactService:
    def __init__(
        self,
        state: StateStore,
        events: EventBus,
        projects: ProjectService,
        environments: EnvironmentService,
        exec_service: ExecService,
        terminals: TerminalPort,
    ) -> None:
        self._state = state
        self._events = events
        self._projects = projects
        self._environments = environments
        self._exec = exec_service
        self._terminals = terminals

    # --- CRUD ---

    def list(self, project_id: str) -> list[Artifact]:
        self._projects.get(project_id)
        return [a for a in self._state.snapshot().artifacts if a.project_id == project_id]

    def get(self, project_id: str, artifact_id: str) -> Artifact:
        for artifact in self.list(project_id):
            if artifact.id == artifact_id:
                return artifact
        raise NotFoundError(f"산출물을 찾을 수 없다: {artifact_id}")

    def create(self, project_id: str, spec: ArtifactSpec) -> Artifact:
        self._projects.get(project_id)
        self._check_environment(spec.environment_id)
        artifact = Artifact(id=secrets.token_hex(6), project_id=project_id, **spec.model_dump())

        def add(state: StudioState) -> Artifact:
            state.artifacts.append(artifact)
            return artifact

        created = self._state.update(add)
        self._publish(project_id)
        return created

    def update(self, project_id: str, artifact_id: str, spec: ArtifactSpec) -> Artifact:
        self._projects.get(project_id)
        self._check_environment(spec.environment_id)

        def replace(state: StudioState) -> Artifact:
            for index, existing in enumerate(state.artifacts):
                if existing.id == artifact_id and existing.project_id == project_id:
                    updated = Artifact(id=artifact_id, project_id=project_id, **spec.model_dump())
                    state.artifacts[index] = updated
                    return updated
            raise NotFoundError(f"산출물을 찾을 수 없다: {artifact_id}")

        updated = self._state.update(replace)
        self._publish(project_id)
        return updated

    def delete(self, project_id: str, artifact_id: str) -> None:
        def remove(state: StudioState) -> None:
            before = len(state.artifacts)
            state.artifacts = [
                a
                for a in state.artifacts
                if not (a.id == artifact_id and a.project_id == project_id)
            ]
            if len(state.artifacts) == before:
                raise NotFoundError(f"산출물을 찾을 수 없다: {artifact_id}")

        self._state.update(remove)
        self._publish(project_id)

    # --- 실행 ---

    def command_line(
        self,
        artifact: Artifact,
        extra_args: list[str] | None = None,
        *,
        base_dir: str | None = None,
    ) -> str:
        """산출물 환경의 셸에 그대로 입력할 수 있게 인용한 명령 한 줄.

        `base_dir`: 상대 경로 산출물의 기준 디렉터리(Workspace 경로). 기본값은 프로젝트 경로.
        """
        environment = self._environments.get(artifact.environment_id)
        family = self._environments.shell_family(artifact.environment_id)
        program = self._program_path(artifact, environment, base_dir)
        return join_command(family, program, [*artifact.args, *(extra_args or [])])

    async def run(
        self,
        project_id: str,
        artifact_id: str,
        *,
        mode: RunMode,
        args: list[str] | None = None,
        terminal_id: str | None = None,
        workspace_id: str | None = None,
        timeout: float = DEFAULT_TIMEOUT,  # noqa: ASYNC109 - 하위 프로세스 수명 한도로 넘긴다
    ) -> ExecResult | TerminalRunResult:
        """`capture`: ExecService로 실행해 결과를 돌려준다.
        `terminal`: 터미널에 사용자 입력으로 명령을 입력한다. `terminal_id`가 없으면 새로 연다.

        `workspace_id`: 이 프로젝트의 Workspace(예: worktree). 새 터미널을 그 Workspace에 두고,
        cwd 기본값과 상대 경로 산출물의 기준을 그 경로로 한다. 없으면 루트 Workspace.
        """
        artifact = self.get(project_id, artifact_id)
        project = self._projects.get(project_id)
        for arg in args or []:
            reject_control_chars(arg, "인수")
        base = project.path
        if workspace_id is not None:
            base = await self._workspace_path(project_id, workspace_id)
        else:
            workspace_id = workspace_id_for(project.path)
        line = self.command_line(artifact, args, base_dir=base)
        environment = self._environments.get(artifact.environment_id)
        remote = environment.kind == "ssh"
        cwd = artifact.cwd or (None if remote else base)
        if mode == "capture":
            return await self._exec.run(artifact.environment_id, line, cwd=cwd, timeout=timeout)
        if terminal_id is None:
            if remote:
                # 새 SSH 터미널은 로그인 프롬프트가 먼저 나와 명령이 비밀번호로 입력될 수 있다.
                raise InvalidRequestError(
                    "SSH 산출물은 로그인된 터미널(terminal_id)을 지정해야 한다."
                )
            terminal = await self._terminals.create(
                artifact.environment_id,
                workspace_id=workspace_id,
                cwd=cwd,
                title=artifact.name[:MAX_TERMINAL_TITLE],
            )
        else:
            terminal = self._terminals.get(terminal_id)
            if terminal.environment.id != artifact.environment_id:
                raise ConflictError(
                    f"터미널 환경({terminal.environment.id})이 산출물 환경"
                    f"({artifact.environment_id})과 다르다.",
                    code="environment_mismatch",
                )
            if terminal.status != "running":
                raise ConflictError("종료된 터미널이다.", code="terminal_exited")
        await self._terminals.write_user_input(terminal.id, line + "\r")
        return TerminalRunResult(terminal_id=terminal.id)

    # --- 내부 ---

    async def _workspace_path(self, project_id: str, workspace_id: str) -> str:
        for workspace in await self._projects.workspaces(project_id):
            if workspace.id == workspace_id:
                return workspace.path
        raise InvalidRequestError(f"이 프로젝트의 Workspace가 아니다: {workspace_id}")

    def _program_path(
        self, artifact: Artifact, environment: Environment, base_dir: str | None
    ) -> str:
        path = artifact.path
        if environment.kind == "ssh":
            return path
        base = base_dir or self._projects.get(artifact.project_id).path
        if environment.kind == "wsl":
            if path.startswith(("/", "~")):
                return path
            if not is_windows_path(path) and _is_project_relative(path):
                path = join_windows_path(base, path)
            return to_wsl_path(path)
        if os.path.isabs(path) or not _is_project_relative(path):
            return path
        return os.path.normpath(os.path.join(base, path))

    def _check_environment(self, environment_id: str) -> None:
        try:
            self._environments.get(environment_id)
        except NotFoundError as exc:
            raise InvalidRequestError(f"알 수 없는 실행 환경: {environment_id}") from exc

    def _publish(self, project_id: str) -> None:
        self._events.publish({"type": "artifacts_changed", "project_id": project_id})


def _is_project_relative(path: str) -> bool:
    return path.startswith(".") or "/" in path or "\\" in path
