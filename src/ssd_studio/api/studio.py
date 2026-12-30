"""`/api/studio` REST/WS 라우터 (docs 4.2, 4.3). Service API를 호출하는 얇은 어댑터다.

터미널 라우터(`api/terminals.py`)와 `/agent/providers`는 여기 없다. 인증은 포함하는 쪽(app.py)이
`Depends(auth.require_session)`으로 건다.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import AsyncIterator
from contextlib import suppress
from pathlib import Path
from typing import Annotated, Literal, Self

from fastapi import APIRouter, Query, Request, Response, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, model_validator
from starlette.requests import ClientDisconnect

from ssd_studio import __version__
from ssd_studio.api.auth import DEV_SERVER_PORT, StudioAuth
from ssd_studio.errors import ConflictError, InvalidRequestError
from ssd_studio.models import (
    Artifact,
    DiskInventory,
    Environment,
    ExecResult,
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
from ssd_studio.services import StudioServices, dialogs, nvme_capture, preview
from ssd_studio.services.artifacts import ArtifactSpec
from ssd_studio.services.deployments import DeploymentResult
from ssd_studio.services.environments import (
    DiscoveredSshHost,
    SshHostSpec,
    claude_shell_environment_id,
)
from ssd_studio.services.events import EventBus, Subscription
from ssd_studio.services.exec import DEFAULT_TIMEOUT, MAX_TIMEOUT, ExecPipe
from ssd_studio.services.freeze_dry import (
    Command,
    Profile,
    ProfileDraft,
    ProfileId,
    ProfileList,
    ProfileName,
    ProfileUpdate,
    Replay,
    Revision,
)
from ssd_studio.services.git_studio import (
    GitAction,
    GitDiff,
    GitDiffQuery,
    GitQuery,
    GitRepository,
    GitStatus,
    GitStudioService,
)
from ssd_studio.services.nvme_ssh import (
    CollectorPreview,
    CollectorRequest,
    CollectorStatus,
    SshCapture,
)
from ssd_studio.services.nvme_trace import TraceRequest, TraceRules
from ssd_studio.services.path_open import PathApp
from ssd_studio.services.projects import ProjectService, WorktreeRemoval
from ssd_studio.services.reviews import WorktreeReviewService
from ssd_studio.services.system import host_name, host_os, user_name
from ssd_studio.services.vms import (
    DiskGb,
    IsoName,
    MachineId,
    PhysicalDiskId,
    VmGuest,
    VmIsoUpload,
    VmMachineParameters,
    VmMachineSettings,
    VmNvmeControllers,
    VmPayload,
    VmPhysicalDisks,
    VmService,
    VmStatus,
    VmTarget,
)
from ssd_studio.services.workspace_files import MAX_FILE_BYTES, MAX_PATH_LENGTH

_LOG = logging.getLogger(__name__)
Timeout = Annotated[float, Field(gt=0, le=MAX_TIMEOUT)]
DirectoryPath = Annotated[str, Query(max_length=MAX_PATH_LENGTH)]
FilePath = Annotated[str, Query(min_length=1, max_length=MAX_PATH_LENGTH)]
FOLDER_DIALOG_TITLE = "폴더 선택 - SSD Studio"
FOLDER_DIALOG_POLL_SECONDS = 0.5  # 브라우저가 요청을 버렸는지 보는 간격
FOLDER_DIALOG_CLOSE_SECONDS = 5.0  # 요청이 끝날 때 열린 창이 닫히기를 기다리는 한도
GRAPHICS_IO_TIMEOUT = 30.0


class _SshHostView(SshHost):
    password_saved: bool


class _Request(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ProjectCreate(_Request):
    path: str
    name: str | None = None


class EdgePreview(_Request):
    url: str = Field(min_length=1, max_length=8192)


class VmStart(_Request):
    environment_id: str
    image: str = Field(min_length=1, max_length=255)
    target_version: str | None = Field(default=None, max_length=64)


class VmInstance(_Request):
    target_version: str | None = Field(default=None, max_length=64)
    environment_id: str
    vm_id: str = Field(min_length=1, max_length=64)


class VmConsole(VmInstance):
    workspace_id: str | None = None


class VmDestination(_Request):
    environment_id: str = Field(min_length=1, max_length=300)
    target_version: str | None = Field(default=None, min_length=1, max_length=64)


class VmMutation(VmDestination):
    def payload(self) -> VmPayload:
        return self.model_dump(exclude={"environment_id", "target_version"}, exclude_unset=True)


class VmMachineCreate(VmMachineParameters, VmMutation):
    iso: IsoName
    disk_gb: DiskGb
    guest: VmGuest = "linux"

    @model_validator(mode="after")
    def _validate_guest(self) -> Self:
        if self.guest == "windows-11" and (
            self.cpus < 2 or self.disk_gb < 64 or self.force_tcg or self.memory_mb < 4096
        ):
            raise ValueError(
                "Windows 11에는 KVM, 2 vCPU, 4096 MiB RAM과 64 GiB 디스크가 필요합니다."
            )
        if self.guest != "linux" and (self.memory_mb < 4096 or self.disk_gb < 32):
            raise ValueError("Windows에는 4096 MiB RAM과 32 GiB 디스크가 필요합니다.")
        return self


class VmMachineUpdate(VmMachineSettings, VmMutation):
    machine_id: MachineId


class VmMachineStart(VmMutation):
    machine_id: MachineId
    ssd_profile_id: ProfileId | None = None
    ssd_profile_revision: Revision | None = None
    nvme_controller_id: PhysicalDiskId | None = None
    nvme_controller_ids: list[PhysicalDiskId] | None = Field(
        default=None, min_length=1, max_length=16
    )
    physical_disk_ids: list[PhysicalDiskId] | None = Field(
        default=None, min_length=1, max_length=64
    )
    win11_acceptance: PhysicalDiskId | None = None
    physical_disk_id: PhysicalDiskId | None = None
    confirmed: bool = Field(default=False, strict=True)

    @model_validator(mode="after")
    def _validate_disk_confirmation(self) -> Self:
        for ids in (self.physical_disk_ids, self.nvme_controller_ids):
            if ids and len(ids) != len(set(ids)):
                raise ValueError("같은 장치를 두 번 선택할 수 없습니다.")
        if (self.physical_disk_id and self.physical_disk_ids) or (
            self.nvme_controller_id and self.nvme_controller_ids
        ):
            raise ValueError("단일 장치와 장치 목록을 함께 지정할 수 없습니다.")
        physical = self.physical_disk_ids or self.physical_disk_id
        direct = self.nvme_controller_ids or self.nvme_controller_id
        if self.ssd_profile_id or self.ssd_profile_revision:
            if (
                not self.ssd_profile_id
                or not self.ssd_profile_revision
                or not self.confirmed
                or physical
                or direct
                or self.win11_acceptance
            ):
                raise ValueError("SSD 프로파일 한 개만 선택하고 응답 전송을 확인하세요.")
            return self
        if self.win11_acceptance is not None and not direct:
            raise ValueError("Windows 11 인수 확인은 NVMe 직접 연결에만 사용합니다.")
        if direct and physical:
            raise ValueError("실제 디스크와 NVMe 직접 연결을 함께 사용할 수 없습니다.")
        if bool(direct or physical) != self.confirmed:
            raise ValueError("실제 디스크를 선택하고 원본에 쓰는 작업을 확인하세요.")
        return self


def _confirmed(value: object) -> Literal[True]:
    if value is not True:
        raise ValueError("삭제를 확인해야 합니다.")
    return value


VmConfirmed = Annotated[Literal[True], BeforeValidator(_confirmed)]


class ProfileCapture(_Request):
    device_id: PhysicalDiskId
    name: ProfileName
    confirmed: bool = Field(strict=True)
    environment_id: str | None = None
    connection_version: str | None = None

    @model_validator(mode="after")
    def _check_confirmation(self) -> Self:
        if not self.confirmed:
            raise ValueError("SSD 응답 수집을 확인하세요.")
        return self


class VmMachineDelete(VmMutation):
    machine_id: MachineId
    confirmed: VmConfirmed


class VmPower(VmMutation):
    vm_id: str = Field(min_length=1, max_length=64)
    action: Literal["shutdown", "reset", "force", "eject"]
    confirmed: bool = Field(default=False, strict=True)


class VmIsoDelete(VmMutation):
    name: IsoName
    confirmed: VmConfirmed


class VmIsoUploadQuery(VmDestination):
    name: IsoName
    size: str = Field(pattern=r"^[0-9]{1,11}$")


class VmGraphicsQuery(VmDestination):
    vm_id: str = Field(min_length=1, max_length=64)


class ProjectRename(_Request):
    name: str


class WorktreeCreate(_Request):
    branch: str
    new_branch: bool
    base: str | None = None
    path: str | None = None


class WorkspaceFileUpdate(_Request):
    text: str = Field(max_length=MAX_FILE_BYTES)
    version: str = Field(min_length=1, max_length=128)


class ProjectPathOpen(_Request):
    app: PathApp


class WorkspacePathOpen(ProjectPathOpen):
    path: str = Field(default="", max_length=MAX_PATH_LENGTH)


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


class ArtifactDeployRequest(_Request):
    workspace_id: str = Field(min_length=1, max_length=300)
    environment_id: str = Field(min_length=1, max_length=300)
    connection_version: str | None = None
    path: str = Field(min_length=1, max_length=4096)
    cols: int = Field(default=120, ge=2, le=1000)
    rows: int = Field(default=30, ge=1, le=500)


class FolderDialogRequest(_Request):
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


class Features(BaseModel):
    """미구현 기능은 false. UI와 프롬프트는 false인 기능을 동작하는 것처럼 보여 주지 않는다."""

    freeze_dry: bool = True
    vm: bool = True
    sds_cli: bool = True
    codex: bool = True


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

    @router.get("/ssd-profiles")
    def ssd_profiles() -> ProfileList:
        return services.profiles.summaries()

    @router.get("/ssd-profiles/devices")
    async def capture_devices(
        environment_id: str | None = None, connection_version: str | None = None
    ) -> nvme_capture.CaptureDevices:
        if environment_id is None and connection_version is None:
            return await asyncio.to_thread(nvme_capture.list_devices)
        remote = SshCapture(environments, services.exec, environment_id, connection_version)
        return await remote.list_devices()

    @router.post("/ssd-profiles/capture")
    async def capture_profile(body: ProfileCapture) -> Profile:
        if body.environment_id is None and body.connection_version is None:
            rules = await asyncio.to_thread(nvme_capture.capture, body.device_id)
        else:
            remote = SshCapture(
                environments, services.exec, body.environment_id, body.connection_version
            )
            rules = await remote.capture(body.device_id)
        draft = ProfileDraft(name=body.name, rules=rules)
        return await asyncio.to_thread(services.profiles.create, draft, captured=True)

    @router.get("/ssd-profiles/collector")
    async def collector_session(environment_id: str, connection_version: str) -> CollectorStatus:
        remote = SshCapture(environments, services.exec, environment_id, connection_version)
        return await remote.session()

    @router.post("/ssd-profiles/collector")
    async def import_collector(body: CollectorRequest) -> CollectorPreview:
        remote = SshCapture(
            environments, services.exec, body.environment_id, body.connection_version
        )
        return await remote.collector(body)

    @router.post("/ssd-profiles/trace")
    def convert_trace(body: TraceRequest) -> TraceRules:
        return body.convert()

    @router.post("/ssd-profiles")
    def create_profile(body: ProfileDraft) -> Profile:
        return services.profiles.create(body)

    @router.get("/ssd-profiles/{profile_id}")
    def ssd_profile(profile_id: ProfileId) -> Profile:
        return services.profiles.get(profile_id)

    @router.put("/ssd-profiles/{profile_id}")
    def update_profile(profile_id: ProfileId, body: ProfileUpdate) -> Profile:
        return services.profiles.update(profile_id, body)

    @router.delete("/ssd-profiles/{profile_id}", status_code=204)
    def delete_profile(profile_id: ProfileId, revision: Revision) -> None:
        services.profiles.delete(profile_id, revision)

    @router.post("/ssd-profiles/{profile_id}/replay")
    def replay_profile(
        profile_id: ProfileId, body: Command, revision: Revision | None = None
    ) -> Replay:
        return services.profiles.get(profile_id, revision).replay(body)

    @router.get("/vms/targets")
    async def vm_targets() -> list[VmTarget]:
        return services.vms.targets()

    @router.get("/vms/status")
    async def vm_status(environment_id: str, target_version: str | None = None) -> VmStatus:
        return await services.vms.status(environment_id, target_version)

    @router.get("/vms/nvme-controllers")
    async def vm_nvme_controllers(target: Annotated[VmDestination, Query()]) -> VmNvmeControllers:
        return await services.vms.nvme_controllers(target.environment_id, target.target_version)

    @router.get("/vms/physical-disks")
    async def vm_physical_disks(
        target: Annotated[VmDestination, Query()],
    ) -> VmPhysicalDisks:
        return await services.vms.physical_disks(target.environment_id, target.target_version)

    @router.post("/vms/start")
    async def start_vm(body: VmStart) -> VmStatus:
        return await services.vms.start(body.environment_id, body.image, body.target_version)

    @router.post("/vms/stop")
    async def stop_vm(body: VmInstance) -> VmStatus:
        return await services.vms.stop(body.environment_id, body.vm_id, body.target_version)

    @router.post("/vms/console")
    async def vm_console(body: VmConsole) -> Terminal:
        if body.workspace_id is not None:
            await projects.resolve_workspace(body.workspace_id)
        return await services.vms.console(
            body.environment_id, body.vm_id, body.workspace_id, body.target_version
        )

    @router.post("/vms/machines/create")
    async def vm_machine_create(body: VmMachineCreate) -> VmStatus:
        return await services.vms.create_machine(
            body.environment_id, body.payload(), body.target_version
        )

    @router.post("/vms/machines/update")
    async def vm_machine_update(body: VmMachineUpdate) -> VmStatus:
        return await services.vms.update_machine(
            body.environment_id, body.payload(), body.target_version
        )

    @router.post("/vms/machines/delete")
    async def vm_machine_delete(body: VmMachineDelete) -> VmStatus:
        return await services.vms.delete_machine(
            body.environment_id, body.payload(), body.target_version
        )

    @router.post("/vms/machines/start")
    async def vm_machine_start(body: VmMachineStart) -> VmStatus:
        return await services.vms.start_machine(
            body.environment_id, body.payload(), body.target_version
        )

    @router.post("/vms/power")
    async def vm_power(body: VmPower) -> VmStatus:
        if body.action in {"reset", "force"} and not body.confirmed:
            raise InvalidRequestError("강제 종료 또는 재시작에는 확인이 필요합니다.")
        return await services.vms.power(body.environment_id, body.payload(), body.target_version)

    @router.post("/vms/isos/delete")
    async def vm_iso_delete(body: VmIsoDelete) -> VmStatus:
        return await services.vms.delete_iso(
            body.environment_id, body.payload(), body.target_version
        )

    @router.post("/vms/isos/upload")
    async def vm_iso_upload(
        request: Request, query: Annotated[VmIsoUploadQuery, Query()]
    ) -> VmIsoUpload:
        media_type = request.headers.get("content-type", "").partition(";")[0].strip().lower()
        if media_type != "application/octet-stream":
            raise InvalidRequestError("ISO 요청은 application/octet-stream 본문을 사용합니다.")
        return await _upload_iso(services.vms, request, query)

    @router.websocket("/vms/graphics")
    async def vm_graphics(websocket: WebSocket, query: Annotated[VmGraphicsQuery, Query()]) -> None:
        if "binary" not in websocket.scope.get("subprotocols", ()):
            await websocket.close(code=1002)
            return
        async with services.vms.open_graphics(
            query.environment_id, query.vm_id, query.target_version
        ) as pipe:
            await websocket.accept(subprotocol="binary")
            code = await _relay_graphics(websocket, pipe)
        # Finish closing the relay before the client can reconnect or cancel the request.
        if code is not None:
            with suppress(RuntimeError, WebSocketDisconnect, OSError):
                await websocket.close(code=code)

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
        environment_id: str, refresh: bool = False, compare: bool = False
    ) -> DiskInventory:
        # 조회 실패는 200에 `error`다(docs 5.4). 없는 실행 환경만 404.
        return await services.disks.inventory(environment_id, refresh=refresh, compare=compare)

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
    async def disconnected() -> None:
        while (await request.receive())["type"] != "http.disconnect":
            pass

    check = asyncio.create_task(
        projects.workspaces(
            project_id, verify_checkout=workspace_id, discover_checkout=discover_checkout
        )
    )
    monitor = asyncio.create_task(disconnected())
    try:
        done, _ = await asyncio.wait({check, monitor}, return_when=asyncio.FIRST_COMPLETED)
        if check in done:
            return check.result()
        raise InvalidRequestError("워크트리 확인이 취소되었습니다.")
    finally:
        check.cancel()
        monitor.cancel()
        await asyncio.gather(check, monitor, return_exceptions=True)


async def _upload_iso(service: VmService, request: Request, query: VmIsoUploadQuery) -> VmIsoUpload:
    body_finished = asyncio.Event()

    async def chunks() -> AsyncIterator[bytes]:
        async for chunk in request.stream():
            yield chunk
        body_finished.set()

    async def disconnected() -> None:
        # 본문을 다 읽은 이후에는 응답을 기다리던 브라우저의 취소도 감지한다.
        await body_finished.wait()
        while (await request.receive())["type"] != "http.disconnect":
            pass

    transfer = asyncio.create_task(
        service.upload_iso(
            query.environment_id, query.name, int(query.size), chunks(), query.target_version
        )
    )
    monitor = asyncio.create_task(disconnected())
    try:
        done, _ = await asyncio.wait({transfer, monitor}, return_when=asyncio.FIRST_COMPLETED)
        if transfer in done:
            return transfer.result()
        raise ClientDisconnect
    except ClientDisconnect as exc:
        raise InvalidRequestError("ISO 전송이 취소되었습니다.") from exc
    finally:
        transfer.cancel()
        monitor.cancel()
        await asyncio.gather(transfer, monitor, return_exceptions=True)


async def _graphics_from_client(websocket: WebSocket, pipe: ExecPipe) -> int | None:
    while True:
        message = await websocket.receive()
        if message["type"] == "websocket.disconnect":
            return None
        data = message.get("bytes")
        if data is None:
            return 1003
        async with asyncio.timeout(GRAPHICS_IO_TIMEOUT):
            await pipe.write(data)


async def _graphics_to_client(websocket: WebSocket, pipe: ExecPipe) -> int:
    while data := await pipe.read():
        async with asyncio.timeout(GRAPHICS_IO_TIMEOUT):
            await websocket.send_bytes(data)
    async with asyncio.timeout(GRAPHICS_IO_TIMEOUT):
        return 1000 if await pipe.wait() == 0 else 1011


async def _relay_graphics(websocket: WebSocket, pipe: ExecPipe) -> int | None:
    incoming = asyncio.create_task(_graphics_from_client(websocket, pipe))
    outgoing = asyncio.create_task(_graphics_to_client(websocket, pipe))
    try:
        done, _ = await asyncio.wait({incoming, outgoing}, return_when=asyncio.FIRST_COMPLETED)
        return incoming.result() if incoming in done else outgoing.result()
    except (RuntimeError, WebSocketDisconnect):
        return None
    except OSError:
        return 1011
    finally:
        incoming.cancel()
        outgoing.cancel()
        await asyncio.gather(incoming, outgoing, return_exceptions=True)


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
