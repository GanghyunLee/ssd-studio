"""`/api/studio` REST/WS 라우터 (docs 4.2, 4.3). Service API를 호출하는 얇은 어댑터다.

터미널 라우터(`api/terminals.py`)와 `/agent/providers`는 여기 없다. 인증은 포함하는 쪽(app.py)이
`Depends(auth.require_session)`으로 건다.
"""

from __future__ import annotations

import asyncio
from contextlib import suppress
from typing import Annotated

from fastapi import APIRouter, Response, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, ConfigDict, Field

from ssd_studio import __version__
from ssd_studio.models import (
    Artifact,
    DiskInventory,
    Environment,
    EnvironmentRole,
    ExecResult,
    Project,
    SshHost,
    Terminal,
    Workspace,
)
from ssd_studio.services import StudioServices
from ssd_studio.services.artifacts import ArtifactSpec
from ssd_studio.services.environments import (
    DiscoveredSshHost,
    SshHostSpec,
    claude_shell_environment_id,
)
from ssd_studio.services.events import EventBus, Subscription
from ssd_studio.services.exec import DEFAULT_TIMEOUT, MAX_TIMEOUT
from ssd_studio.services.projects import WorktreeRemoval
from ssd_studio.services.system import host_name, host_os, user_name

Timeout = Annotated[float, Field(gt=0, le=MAX_TIMEOUT)]


class _Request(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ProjectCreate(_Request):
    path: str
    name: str | None = None


class ProjectRename(_Request):
    name: str


class WorktreeCreate(_Request):
    branch: str
    new_branch: bool
    base: str | None = None
    path: str | None = None


class EnvironmentRoleUpdate(_Request):
    role: EnvironmentRole


class ExecRequest(_Request):
    environment_id: str
    command: str
    cwd: str | None = None
    timeout: Timeout = DEFAULT_TIMEOUT


class ArtifactRunRequest(_Request):
    """사용자 실행: 새 산출물 터미널(docs 9.3). 옛 필드(`mode`, `args`, `terminal_id`, `timeout`)는
    422다. 출력 캡처와 기존 터미널 실행은 에이전트 `artifact_run`에만 있다."""

    workspace_id: str | None = None
    cols: int = 120
    rows: int = 30


class UserInfo(BaseModel):
    name: str


class HostInfo(BaseModel):
    os: str
    hostname: str


class Features(BaseModel):
    """미구현 기능은 false. UI와 프롬프트는 false인 기능을 동작하는 것처럼 보여 주지 않는다."""

    freeze_dry: bool = False
    vm: bool = False
    sds_cli: bool = False
    codex: bool = False


class ClaudeShellEnvironments(BaseModel):
    """Claude 자체 셸 Tool이 도는 로컬 실행 환경 id(docs 7.7, 9.4). 읽기 전용 값이다."""

    Bash: str
    PowerShell: str


class BootstrapInfo(BaseModel):
    user: UserInfo
    host: HostInfo
    version: str
    features: Features
    claude_shell_environments: ClaudeShellEnvironments


def create_studio_router(services: StudioServices) -> APIRouter:
    router = APIRouter()
    projects = services.projects
    environments = services.environments
    artifacts = services.artifacts

    @router.get("/bootstrap")
    async def bootstrap() -> BootstrapInfo:
        name = await asyncio.to_thread(user_name)
        return BootstrapInfo(
            user=UserInfo(name=name),
            host=HostInfo(os=host_os(), hostname=host_name()),
            version=__version__,
            features=Features(),
            claude_shell_environments=ClaudeShellEnvironments(
                Bash=claude_shell_environment_id("Bash"),
                PowerShell=claude_shell_environment_id("PowerShell"),
            ),
        )

    # --- 프로젝트 / Workspace ---

    @router.get("/projects")
    async def list_projects() -> list[Project]:
        return projects.list()

    @router.post("/projects")
    async def register_project(body: ProjectCreate) -> Project:
        return projects.register(body.path, body.name)

    @router.patch("/projects/{project_id}")
    async def rename_project(project_id: str, body: ProjectRename) -> Project:
        return projects.rename(project_id, body.name)

    @router.delete("/projects/{project_id}", status_code=204)
    async def unregister_project(project_id: str) -> Response:
        projects.unregister(project_id)
        return Response(status_code=204)

    @router.get("/projects/{project_id}/workspaces")
    async def list_workspaces(project_id: str) -> list[Workspace]:
        return await projects.workspaces(project_id)

    @router.post("/projects/{project_id}/worktrees")
    async def add_worktree(project_id: str, body: WorktreeCreate) -> Workspace:
        return await projects.add_worktree(
            project_id, body.branch, body.new_branch, base=body.base, path=body.path
        )

    @router.delete("/projects/{project_id}/worktrees/{workspace_id}")
    async def remove_worktree(
        project_id: str, workspace_id: str, force: bool = False, close_terminals: bool = False
    ) -> WorktreeRemoval:
        return await services.remove_worktree(
            project_id, workspace_id, force=force, close_terminals=close_terminals
        )

    # --- 실행 환경 / SSH 호스트 ---

    @router.get("/environments")
    async def list_environments(refresh: bool = False) -> list[Environment]:
        if refresh:
            return await environments.refresh()
        return environments.list()

    @router.put("/environments/{environment_id}/role")
    async def set_environment_role(environment_id: str, body: EnvironmentRoleUpdate) -> Environment:
        return environments.set_role(environment_id, body.role)

    @router.get("/environments/{environment_id}/disks")
    async def environment_disks(environment_id: str, refresh: bool = False) -> DiskInventory:
        # 조회 실패는 200에 `error`다(docs 5.4). 없는 실행 환경만 404.
        return await services.disks.inventory(environment_id, refresh=refresh)

    @router.get("/ssh-hosts")
    async def list_ssh_hosts() -> list[SshHost]:
        return environments.list_ssh_hosts()

    @router.post("/ssh-hosts")
    async def create_ssh_host(body: SshHostSpec) -> SshHost:
        return environments.create_ssh_host(body)

    @router.get("/ssh-hosts/discovered")
    async def discovered_ssh_hosts() -> list[DiscoveredSshHost]:
        return await asyncio.to_thread(environments.discovered)

    @router.put("/ssh-hosts/{host_id}")
    async def update_ssh_host(host_id: str, body: SshHostSpec) -> SshHost:
        return environments.update_ssh_host(host_id, body)

    @router.delete("/ssh-hosts/{host_id}", status_code=204)
    async def delete_ssh_host(host_id: str) -> Response:
        environments.delete_ssh_host(host_id)
        return Response(status_code=204)

    # --- 산출물 ---

    @router.get("/projects/{project_id}/artifacts")
    async def list_artifacts(project_id: str) -> list[Artifact]:
        return artifacts.list(project_id)

    @router.post("/projects/{project_id}/artifacts")
    async def create_artifact(project_id: str, body: ArtifactSpec) -> Artifact:
        return artifacts.create(project_id, body)

    @router.put("/projects/{project_id}/artifacts/{artifact_id}")
    async def update_artifact(project_id: str, artifact_id: str, body: ArtifactSpec) -> Artifact:
        return artifacts.update(project_id, artifact_id, body)

    @router.delete("/projects/{project_id}/artifacts/{artifact_id}", status_code=204)
    async def delete_artifact(project_id: str, artifact_id: str) -> Response:
        artifacts.delete(project_id, artifact_id)
        return Response(status_code=204)

    @router.post("/projects/{project_id}/artifacts/{artifact_id}/run")
    async def run_artifact(
        project_id: str, artifact_id: str, body: ArtifactRunRequest | None = None
    ) -> Terminal:
        body = body or ArtifactRunRequest()
        return await artifacts.run(
            project_id,
            artifact_id,
            workspace_id=body.workspace_id,
            cols=body.cols,
            rows=body.rows,
        )

    # --- 비대화형 실행 ---

    @router.post("/exec")
    async def exec_command(body: ExecRequest) -> ExecResult:
        return await services.exec.run(
            body.environment_id, body.command, cwd=body.cwd, timeout=body.timeout
        )

    # --- 이벤트 ---

    @router.websocket("/events")
    async def events_socket(websocket: WebSocket) -> None:
        await _stream_events(websocket, services.events)

    return router


async def _stream_events(websocket: WebSocket, events: EventBus) -> None:
    """S→C `{type: ...}` 이벤트. 클라이언트 메시지는 무시한다.

    종료 코드: 1013 = 클라이언트가 느려 구독이 끊김, 1001 = 서버 종료. 둘 다 다시 접속해 목록을
    새로 조회하면 된다.
    """
    # 수락 전에 구독해야 클라이언트가 연결을 확인한 뒤 일어난 변경을 놓치지 않는다.
    with events.subscribe() as subscription:
        await websocket.accept()
        sender = asyncio.create_task(_forward(websocket, subscription))
        receiver = asyncio.create_task(_drain(websocket))
        done, pending = await asyncio.wait({sender, receiver}, return_when=asyncio.FIRST_COMPLETED)
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
    if sender in done and not sender.cancelled() and sender.exception() is None:
        with suppress(RuntimeError, WebSocketDisconnect, OSError):
            await websocket.close(code=1013 if subscription.dropped else 1001)


async def _forward(websocket: WebSocket, subscription: Subscription) -> None:
    async for event in subscription:
        await websocket.send_json(event)


async def _drain(websocket: WebSocket) -> None:
    while True:
        message = await websocket.receive()
        if message["type"] == "websocket.disconnect":
            return
