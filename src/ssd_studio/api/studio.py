"""`/api/studio` REST/WS 라우터 (docs 4.2, 4.3). Service API를 호출하는 얇은 어댑터다.

터미널 라우터(`api/terminals.py`)와 `/agent/providers`는 여기 없다. 인증은 포함하는 쪽(app.py)이
`Depends(auth.require_session)`으로 건다.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from contextlib import suppress
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Query, Request, Response, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, Field

from ssd_studio import __version__
from ssd_studio.api.auth import DEV_SERVER_PORT, StudioAuth
from ssd_studio.api.common import StudioRequest, disconnected, first_finished
from ssd_studio.api.profiles import profile_router
from ssd_studio.api.vms import vm_router
from ssd_studio.errors import ConflictError, InvalidRequestError
from ssd_studio.models import (
    Artifact,
    DiskInventory,
    Environment,
    ExecResult,
    Features,
    Project,
    ReviewComment,
    ReviewCommentCreate,
    ReviewCommentEdit,
    SshHost,
    Terminal,
    Workspace,
    WorkspaceChanges,
    WorkspaceDirectory,
    WorkspaceFileChange,
    WorkspaceTextFile,
)
from ssd_studio.services import StudioServices, dialogs, preview
from ssd_studio.services.artifacts import ArtifactSpec
from ssd_studio.services.deployments import DeploymentResult
from ssd_studio.services.environments import (
    DiscoveredSshHost,
    SshHostSpec,
    claude_shell_environment_id,
)
from ssd_studio.services.events import EventBus, Subscription
from ssd_studio.services.exec import DEFAULT_TIMEOUT, MAX_TIMEOUT
from ssd_studio.services.git_studio import (
    GitAction,
    GitDiff,
    GitDiffQuery,
    GitQuery,
    GitRepository,
    GitStatus,
    GitStudioService,
)
from ssd_studio.services.path_open import PathApp
from ssd_studio.services.projects import ProjectService, WorktreeRemoval
from ssd_studio.services.reviews import WorktreeReviewService
from ssd_studio.services.system import host_name, host_os, user_name
from ssd_studio.services.workspace_files import MAX_FILE_BYTES, MAX_PATH_LENGTH

_LOG = logging.getLogger(__name__)
Timeout = Annotated[float, Field(gt=0, le=MAX_TIMEOUT)]
DirectoryPath = Annotated[str, Query(max_length=MAX_PATH_LENGTH)]
FilePath = Annotated[str, Query(min_length=1, max_length=MAX_PATH_LENGTH)]
FOLDER_DIALOG_TITLE = "폴더 선택 - SSD Studio"
FOLDER_DIALOG_POLL_SECONDS = 0.5  # 브라우저가 요청을 버렸는지 보는 간격
FOLDER_DIALOG_CLOSE_SECONDS = 5.0  # 요청이 끝날 때 열린 창이 닫히기를 기다리는 한도


class _SshHostView(SshHost):
    password_saved: bool


class ProjectCreate(StudioRequest):
    path: str
    name: str | None = None


class EdgePreview(StudioRequest):
    url: str = Field(min_length=1, max_length=8192)


class ProjectRename(StudioRequest):
    name: str


class WorktreeCreate(StudioRequest):
    branch: str
    new_branch: bool
    base: str | None = None
    path: str | None = None


class WorkspaceFileUpdate(StudioRequest):
    text: str = Field(max_length=MAX_FILE_BYTES)
    version: str = Field(min_length=1, max_length=128)


class ProjectPathOpen(StudioRequest):
    app: PathApp


class WorkspacePathOpen(ProjectPathOpen):
    path: str = Field(default="", max_length=MAX_PATH_LENGTH)


class ExecRequest(StudioRequest):
    environment_id: str
    command: str
    cwd: str | None = None
    timeout: Timeout = DEFAULT_TIMEOUT


class ArtifactRunRequest(StudioRequest):
    """사용자 실행: 새 산출물 터미널(docs 9.3). 옛 필드(`mode`, `args`, `terminal_id`, `timeout`)는
    422다. 출력 캡처와 기존 터미널 실행은 에이전트 `artifact_run`에만 있다."""

    workspace_id: str | None = None
    cols: int = 120
    rows: int = 30


class ArtifactDeployRequest(StudioRequest):
    workspace_id: str = Field(min_length=1, max_length=300)
    environment_id: str = Field(min_length=1, max_length=300)
    connection_version: str | None = None
    path: str = Field(min_length=1, max_length=4096)
    cols: int = Field(default=120, ge=2, le=1000)
    rows: int = Field(default=30, ge=1, le=500)


class FolderDialogRequest(StudioRequest):
    """`initial`: 처음 열 폴더. 있는 디렉터리의 절대 경로가 아니면 무시한다."""

    initial: str | None = Field(default=None, max_length=32_767)


class FolderDialogResult(BaseModel):
    """고른 폴더의 절대 경로. 취소하면 null."""

    path: str | None


class UserInfo(BaseModel):
    name: str


class HostInfo(BaseModel):
    os: str
    hostname: str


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


def _log_abandoned_dialog(task: asyncio.Future[Path | None], cancel: threading.Event) -> None:
    """대화 상자 작업의 예외를 꺼낸다("Task exception was never retrieved" 방지). 요청이 버린
    창(`cancel` 설정)의 예외는 응답으로 갈 곳이 없으니 로그에 남긴다."""
    if task.cancelled():
        return
    error = task.exception()
    if error is not None and cancel.is_set():
        _LOG.warning("닫힌 요청의 폴더 선택 창이 실패했다: %s", error)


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

    @router.post("/preview/edge", status_code=204)
    def open_edge(body: EdgePreview, request: Request) -> Response:
        auth: StudioAuth = request.app.state.auth
        ports = {auth.port, DEV_SERVER_PORT} if auth.dev else {auth.port}
        preview.open_edge(
            body.url,
            studio_host=request.headers["host"].partition(":")[0].lower(),
            studio_ports=ports,
            protected_env=environments.protected_env,
        )
        return Response(status_code=204)

    router.include_router(profile_router(services))
    router.include_router(vm_router(services))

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

    @router.post("/projects/{project_id}/open", status_code=204)
    async def open_project_path(project_id: str, body: ProjectPathOpen) -> Response:
        await services.workspace_files.open_project_path(project_id, body.app)
        return Response(status_code=204)

    @router.get("/projects/{project_id}/workspaces")
    async def list_workspaces(
        request: Request,
        project_id: str,
        verify_checkout: str | None = None,
        discovery: bool = False,
        discover_checkout: str | None = None,
    ) -> list[Workspace]:
        if verify_checkout or discover_checkout:
            return await _verify_workspaces(
                request, projects, project_id, verify_checkout, discover_checkout
            )
        return await projects.workspaces(project_id, discovery=discovery)

    @router.post("/projects/{project_id}/workspaces/{workspace_id}/open", status_code=204)
    async def open_workspace_path(
        project_id: str, workspace_id: str, body: WorkspacePathOpen
    ) -> Response:
        await services.workspace_files.open_workspace_path(
            project_id, workspace_id, body.path, body.app
        )
        return Response(status_code=204)

    @router.get("/projects/{project_id}/workspaces/{workspace_id}/files")
    async def list_workspace_directory(
        project_id: str, workspace_id: str, path: DirectoryPath = ""
    ) -> WorkspaceDirectory:
        return await services.workspace_files.list_directory(project_id, workspace_id, path)

    @router.get("/projects/{project_id}/workspaces/{workspace_id}/files/status")
    async def workspace_file_status(
        project_id: str, workspace_id: str
    ) -> list[WorkspaceFileChange]:
        return await services.workspace_files.git_status(project_id, workspace_id)

    @router.get("/projects/{project_id}/workspaces/{workspace_id}/file")
    async def read_workspace_file(
        project_id: str, workspace_id: str, path: FilePath
    ) -> WorkspaceTextFile:
        return await services.workspace_files.read_file(project_id, workspace_id, path)

    @router.get("/projects/{project_id}/workspaces/{workspace_id}/image")
    async def read_workspace_image(project_id: str, workspace_id: str, path: FilePath) -> Response:
        data, media_type = await services.workspace_files.read_image(project_id, workspace_id, path)
        return Response(content=data, media_type=media_type)

    @router.put("/projects/{project_id}/workspaces/{workspace_id}/file")
    async def save_workspace_file(
        project_id: str, workspace_id: str, path: FilePath, body: WorkspaceFileUpdate
    ) -> WorkspaceTextFile:
        return await services.workspace_files.save_file(
            project_id, workspace_id, path, body.text, body.version
        )

    def review_service() -> WorktreeReviewService:
        return WorktreeReviewService(projects, services.state)

    git_studio = GitStudioService(projects)

    @router.get("/projects/{project_id}/workspaces/{workspace_id}/git/repositories")
    async def git_repositories(project_id: str, workspace_id: str) -> list[GitRepository]:
        return await git_studio.repositories(project_id, workspace_id)

    @router.post("/projects/{project_id}/workspaces/{workspace_id}/git/status")
    async def git_status(project_id: str, workspace_id: str, body: GitQuery) -> GitStatus:
        return await git_studio.status(project_id, workspace_id, body)

    @router.post("/projects/{project_id}/workspaces/{workspace_id}/git/diff")
    async def git_diff(project_id: str, workspace_id: str, body: GitDiffQuery) -> GitDiff:
        return await git_studio.diff(project_id, workspace_id, body)

    @router.post("/projects/{project_id}/workspaces/{workspace_id}/git/action")
    async def git_action(project_id: str, workspace_id: str, body: GitAction) -> dict[str, str]:
        return await git_studio.action(project_id, workspace_id, body)

    @router.get("/projects/{project_id}/workspaces/{workspace_id}/changes")
    async def workspace_changes(project_id: str, workspace_id: str) -> WorkspaceChanges:
        return await review_service().changes(project_id, workspace_id)

    @router.post("/projects/{project_id}/workspaces/{workspace_id}/changes/comments")
    async def create_review_comment(
        project_id: str, workspace_id: str, body: ReviewCommentCreate
    ) -> ReviewComment:
        return await review_service().create(project_id, workspace_id, body)

    @router.patch("/projects/{project_id}/workspaces/{workspace_id}/changes/comments/{comment_id}")
    async def update_review_comment(
        project_id: str, workspace_id: str, comment_id: str, body: ReviewCommentEdit
    ) -> ReviewComment:
        return await review_service().update(project_id, workspace_id, comment_id, body)

    @router.delete(
        "/projects/{project_id}/workspaces/{workspace_id}/changes/comments/{comment_id}",
        status_code=204,
    )
    async def delete_review_comment(
        project_id: str, workspace_id: str, comment_id: str
    ) -> Response:
        await review_service().delete(project_id, workspace_id, comment_id)
        return Response(status_code=204)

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

    @router.get("/environments/{environment_id}/disks")
    async def environment_disks(
        environment_id: str, refresh: bool = False, compare: bool = False, cache_only: bool = False
    ) -> DiskInventory:
        return await services.disks.inventory(
            environment_id, refresh=refresh, compare=compare, cache_only=cache_only
        )

    @router.get("/ssh-hosts")
    async def list_ssh_hosts() -> list[_SshHostView]:
        return [
            _SshHostView(**host.model_dump(), password_saved=environments.has_ssh_password(host.id))
            for host in environments.list_ssh_hosts()
        ]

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

    @router.delete("/ssh-hosts/{host_id}/credential", status_code=204)
    async def forget_ssh_password(host_id: str) -> Response:
        environments.forget_ssh_password(host_id)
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

    @router.post("/projects/{project_id}/artifacts/{artifact_id}/deploy")
    async def deploy_artifact(
        project_id: str, artifact_id: str, body: ArtifactDeployRequest
    ) -> DeploymentResult:
        return await services.deployments.deploy(
            project_id,
            artifact_id,
            workspace_id=body.workspace_id,
            environment_id=body.environment_id,
            connection_version=body.connection_version,
            path=body.path,
            cols=body.cols,
            rows=body.rows,
        )

    # --- 비대화형 실행 ---

    @router.post("/exec")
    async def exec_command(body: ExecRequest) -> ExecResult:
        return await services.exec.run(
            body.environment_id, body.command, cwd=body.cwd, timeout=body.timeout
        )

    # --- 서버 기계의 대화 상자 (docs 3.2) ---

    folder_dialog = asyncio.Lock()  # 한 번에 하나만 연다

    @router.post("/dialogs/folder")
    async def pick_folder(
        request: Request, body: FolderDialogRequest | None = None
    ) -> FolderDialogResult:
        if folder_dialog.locked():
            raise ConflictError(
                "폴더 선택 창이 이미 열려 있다. 열린 창에서 폴더를 고르거나 닫은 뒤 다시 시도한다.",
                code="dialog_open",
            )
        initial = ((body.initial if body else None) or "").strip()
        cancel = threading.Event()
        async with folder_dialog:
            # 사용자가 폴더를 고르는 동안 걸리므로 이벤트 루프 밖에서 기다린다.
            picking = asyncio.ensure_future(
                asyncio.to_thread(
                    dialogs.pick_folder,
                    Path(initial) if initial else None,
                    FOLDER_DIALOG_TITLE,
                    cancel=cancel,
                )
            )
            picking.add_done_callback(lambda task: _log_abandoned_dialog(task, cancel))
            try:
                while not picking.done():
                    await asyncio.wait({picking}, timeout=FOLDER_DIALOG_POLL_SECONDS)
                    # 브라우저가 요청을 버렸으면(폼을 닫음, 새로 고침) 주인 없는 창을 닫는다.
                    # 창이 닫힐 때까지 잠금을 쥐고 기다린다.
                    if (
                        not picking.done()
                        and not cancel.is_set()
                        and await request.is_disconnected()
                    ):
                        cancel.set()
            finally:
                if not picking.done():
                    # 요청 작업이 취소됐거나(서버 종료) 기다리다 예외가 났다. 열린 창을 닫고, 닫힐
                    # 때까지 잠금을 쥔다. 창이 응답하지 않으면 오래 붙잡지 않는다.
                    cancel.set()
                    await asyncio.wait({picking}, timeout=FOLDER_DIALOG_CLOSE_SECONDS)
            path = picking.result()
        return FolderDialogResult(path=None if path is None else str(path))

    # --- 이벤트 ---

    @router.websocket("/events")
    async def events_socket(websocket: WebSocket) -> None:
        await _stream_events(websocket, services.events)

    return router


async def _verify_workspaces(
    request: Request,
    projects: ProjectService,
    project_id: str,
    workspace_id: str | None,
    discover_checkout: str | None = None,
) -> list[Workspace]:
    check = asyncio.create_task(
        projects.workspaces(
            project_id, verify_checkout=workspace_id, discover_checkout=discover_checkout
        )
    )
    monitor = asyncio.create_task(disconnected(request))
    if not await first_finished(check, monitor):
        raise InvalidRequestError("워크트리 확인이 취소되었습니다.")
    return check.result()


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
        sent = await first_finished(sender, receiver)
    if sent and not sender.cancelled() and sender.exception() is None:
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
