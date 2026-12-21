"""프로젝트별 CLI 산출물 등록, 명령 줄 생성, 사용자 실행 (docs/architecture.md 9).

산출물은 두 종류다(9.1).

- `program`: 실행 파일 경로와 기본 인수. 절대 경로는 그대로, 디렉터리 구분자가 있거나 `.`으로
  시작하는 상대 경로는 실행 Workspace(기본은 프로젝트 루트) 기준, 구분자 없는 이름은 셸이 PATH에서
  찾는 명령으로 본다. worktree에서 실행하면 그 worktree의 빌드 결과를 쓰게 하기 위해서다. SSH 환경의
  경로는 원격 경로이므로 손대지 않는다. WSL 환경에서는 Windows 경로를 `/mnt/<드라이브>/...`로
  바꾼다(wsl.conf의 automount root를 바꾼 배포판은 지원하지 않는다). 그 뒤 셸별로 인용한다.
- `command`: 실행 환경 셸 문법의 명령 줄. 저장한 문자열을 바꾸지 않고 그대로 쓴다.

사용자 실행(`run`)은 산출물마다 새 산출물 터미널을 연다(9.3). 셸이 명령 한 줄을 실행하고 끝나는
프로세스다. 에이전트 `artifact_run`은 `command_line`만 쓰고 실행은 Tool이 한다(6.1).
"""

from __future__ import annotations

import os
import re
import secrets
from typing import Annotated, Protocol, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

from ssd_studio.errors import InvalidRequestError, NotFoundError
from ssd_studio.models import Artifact, ArtifactKind, Environment, Terminal
from ssd_studio.services.environments import EnvironmentService
from ssd_studio.services.events import EventBus
from ssd_studio.services.projects import ProjectService, workspace_id_for
from ssd_studio.services.shell import (
    is_windows_path,
    join_command,
    join_windows_path,
    to_wsl_path,
)
from ssd_studio.services.state import StateStore, StudioState

_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
# `command`에는 줄바꿈만 허용한다(셸 문법의 여러 문장).
_COMMAND_CONTROL = re.compile(r"[\x00-\x09\x0b-\x1f\x7f]")
MAX_PATH_CHARS = 4096
MAX_COMMAND_CHARS = 8000
# TerminalService의 제목 길이 한도
MAX_TERMINAL_TITLE = 120


class TerminalPort(Protocol):
    """ArtifactService가 쓰는 TerminalService의 일부."""

    async def create(
        self,
        environment_id: str,
        *,
        workspace_id: str | None = None,
        cwd: str | None = None,
        title: str | None = None,
        cols: int = 120,
        rows: int = 30,
        command: str | None = None,
        artifact_id: str | None = None,
    ) -> Terminal: ...


class ArtifactSpec(BaseModel):
    """산출물 생성/수정 입력(docs 9.1). 종류에 맞지 않는 필드는 받지 않는다.

    이름·경로·작업 폴더·인수는 셸 명령 줄의 일부가 되므로 제어 문자를 받지 않는다. `command`는
    줄바꿈만 받는다(`\\r\\n`, `\\r`은 `\\n`으로 바꿔 저장한다).
    """

    model_config = ConfigDict(extra="forbid")

    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
    kind: ArtifactKind = "program"
    path: (
        Annotated[
            str,
            StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_PATH_CHARS),
        ]
        | None
    ) = None
    # 원본 길이 한도. 줄바꿈 정리·앞뒤 공백 제거 뒤에 MAX_COMMAND_CHARS를 다시 본다.
    command: str | None = Field(default=None, max_length=2 * MAX_COMMAND_CHARS)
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

    @field_validator("command")
    @classmethod
    def _command(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.replace("\r\n", "\n").replace("\r", "\n").strip()
        if not value:
            raise ValueError("명령 줄이 비어 있다")
        if len(value) > MAX_COMMAND_CHARS:
            raise ValueError(f"명령 줄은 {MAX_COMMAND_CHARS}자 이하여야 한다")
        if _COMMAND_CONTROL.search(value):
            raise ValueError("명령 줄에는 줄바꿈 외의 제어 문자를 쓸 수 없다")
        return value

    @model_validator(mode="after")
    def _fields_for_kind(self) -> Self:
        if self.kind == "program":
            if self.command is not None:
                raise ValueError('kind "program"에는 command를 쓸 수 없다(path와 args를 쓴다)')
            if self.path is None:
                raise ValueError('kind "program"에는 path가 필요하다')
        else:
            if self.path is not None or self.args:
                raise ValueError('kind "command"에는 path나 args를 쓸 수 없다')
            if self.command is None:
                raise ValueError('kind "command"에는 command가 필요하다')
        return self


class ArtifactService:
    def __init__(
        self,
        state: StateStore,
        events: EventBus,
        projects: ProjectService,
        environments: EnvironmentService,
        terminals: TerminalPort,
    ) -> None:
        self._state = state
        self._events = events
        self._projects = projects
        self._environments = environments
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
        self._check_environment(spec)
        artifact = Artifact(id=secrets.token_hex(6), project_id=project_id, **spec.model_dump())

        def add(state: StudioState) -> Artifact:
            state.artifacts.append(artifact)
            return artifact

        created = self._state.update(add)
        self._publish(project_id)
        return created

    def update(self, project_id: str, artifact_id: str, spec: ArtifactSpec) -> Artifact:
        self._projects.get(project_id)
        self._check_environment(spec)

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
        """산출물 환경의 셸이 그대로 실행할 명령 줄(docs 9.1).

        `program`: 경로를 해석해 기본 인수·추가 인수와 함께 셸별로 인용한 한 줄.
        `command`: 저장한 명령 줄 그대로. 추가 인수는 `InvalidRequestError`다.
        `base_dir`: 상대 경로 산출물의 기준 디렉터리(Workspace 경로). 기본값은 프로젝트 경로.
        """
        if artifact.kind == "command":
            if extra_args:
                raise InvalidRequestError(
                    "명령 줄(command) 산출물은 추가 인수를 받지 않는다. 다른 인수가 필요하면 "
                    "산출물을 따로 등록한다."
                )
            if not artifact.command:
                raise InvalidRequestError(f"산출물에 명령 줄이 없다: {artifact.name}")
            return artifact.command
        if not artifact.path:
            raise InvalidRequestError(f"산출물에 실행 파일 경로가 없다: {artifact.name}")
        environment = self._environments.get(artifact.environment_id)
        family = self._environments.shell_family(artifact.environment_id)
        program = self._program_path(artifact.path, artifact, environment, base_dir)
        return join_command(family, program, [*artifact.args, *(extra_args or [])])

    async def run(
        self,
        project_id: str,
        artifact_id: str,
        *,
        workspace_id: str | None = None,
        cols: int = 120,
        rows: int = 30,
    ) -> Terminal:
        """산출물을 새 산출물 터미널에서 실행한다(docs 9.3). 기존 터미널에는 입력하지 않는다.

        `workspace_id`: 이 프로젝트의 Workspace(예: worktree). 새 터미널을 그 Workspace에 두고,
        cwd 기본값과 상대 경로 산출물의 기준을 그 경로로 한다. 없으면 루트 Workspace.
        사용자 실행이므로 명령 분류와 승인을 거치지 않는다(사용자가 터미널에 직접 입력하는 명령과
        같다).
        """
        artifact = self.get(project_id, artifact_id)
        project = self._projects.get(project_id)
        base = project.path
        if workspace_id is not None:
            base = await self._workspace_path(project_id, workspace_id)
        else:
            workspace_id = workspace_id_for(project.path)
        line = self.command_line(artifact, base_dir=base)
        environment = self._environments.get(artifact.environment_id)
        cwd = artifact.cwd or (None if environment.kind == "ssh" else base)
        return await self._terminals.create(
            artifact.environment_id,
            workspace_id=workspace_id,
            cwd=cwd,
            title=artifact.name[:MAX_TERMINAL_TITLE],
            cols=cols,
            rows=rows,
            command=line,
            artifact_id=artifact.id,
        )

    async def deployment_source(
        self, project_id: str, artifact_id: str, workspace_id: str
    ) -> tuple[Artifact, str]:
        artifact = self.get(project_id, artifact_id)
        if artifact.kind != "program" or artifact.path is None:
            raise InvalidRequestError("등록된 파일형 산출물만 복사할 수 있다.")
        if self._environments.get(artifact.environment_id).location == "remote":
            raise InvalidRequestError("Studio 호스트에서 읽을 수 있는 로컬·WSL 파일이 필요하다.")
        return artifact, await self._workspace_path(project_id, workspace_id)

    # --- 내부 ---

    async def _workspace_path(self, project_id: str, workspace_id: str) -> str:
        for workspace in await self._projects.workspaces(project_id):
            if workspace.id == workspace_id:
                return workspace.path
        raise InvalidRequestError(f"이 프로젝트의 Workspace가 아니다: {workspace_id}")

    def _program_path(
        self, path: str, artifact: Artifact, environment: Environment, base_dir: str | None
    ) -> str:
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

    def _check_environment(self, spec: ArtifactSpec) -> None:
        environment_id = spec.environment_id
        try:
            self._environments.get(environment_id)
            family = self._environments.shell_family(environment_id)
        except NotFoundError as exc:
            raise InvalidRequestError(f"알 수 없는 실행 환경: {environment_id}") from exc
        if spec.command is not None and "\n" in spec.command and family == "cmd":
            # `cmd /c`(sshd의 원격 cmd 포함)는 첫 줄만 실행하고 나머지를 조용히 버린다.
            raise InvalidRequestError(
                "cmd 실행 환경의 명령 줄은 한 줄이어야 한다(여러 문장은 &로 잇는다)."
            )

    def _publish(self, project_id: str) -> None:
        self._events.publish({"type": "artifacts_changed", "project_id": project_id})


def _is_project_relative(path: str) -> bool:
    return path.startswith(".") or "/" in path or "\\" in path
