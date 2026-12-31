"""UI와 무관한 Service API. REST 라우터와 Agent Tool은 이 계층만 호출한다 (docs 3.1).

이 패키지는 FastAPI/Starlette와 `agent_*` 패키지를 import하지 않는다(테스트로 강제).
"""

from __future__ import annotations

from contextlib import ExitStack, suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from ssd_studio.errors import ConflictError, NotFoundError
from ssd_studio.services._proc import ProtectedEnv
from ssd_studio.services.artifacts import ArtifactService
from ssd_studio.services.deployments import DeploymentService
from ssd_studio.services.disks import DiskService
from ssd_studio.services.environments import EnvironmentService
from ssd_studio.services.events import EventBus
from ssd_studio.services.exec import ExecService
from ssd_studio.services.freeze_dry import ProfileService
from ssd_studio.services.paths import make_private_dir, resolve_data_dir, state_file
from ssd_studio.services.projects import ProjectService, WorktreeRemoval, find_git
from ssd_studio.services.state import StateStore
from ssd_studio.services.vms import VmService
from ssd_studio.services.workspace_files import WorkspaceFilesService

if TYPE_CHECKING:
    from ssd_studio.terminal.service import TerminalService


@dataclass
class StudioServices:
    data_dir: Path
    state: StateStore
    events: EventBus
    projects: ProjectService
    environments: EnvironmentService
    exec: ExecService
    artifacts: ArtifactService
    terminals: TerminalService
    disks: DiskService
    workspace_files: WorkspaceFilesService = field(init=False)
    deployments: DeploymentService = field(init=False)
    vms: VmService = field(init=False)
    profiles: ProfileService = field(init=False)

    def __post_init__(self) -> None:
        self.profiles = ProfileService(self.data_dir)
        self.vms = VmService(
            self.environments,
            self.terminals,
            self.exec,
            profiles=self.profiles,
            disks=self.disks,
            state=self.state,
        )
        self.workspace_files = WorkspaceFilesService(self.projects)
        self.deployments = DeploymentService(
            self.artifacts, self.environments, self.exec, self.terminals
        )

    async def remove_worktree(
        self,
        project_id: str,
        workspace_id: str,
        *,
        force: bool = False,
        close_terminals: bool = False,
    ) -> WorktreeRemoval:
        """Worktree 제거. ProjectService가 터미널에 의존하지 않도록 조합 계층에서 처리한다.

        그 Worktree에서 실행 중인 터미널이 있으면 거부한다(`worktree_in_use`). Windows에서는
        셸이 폴더를 잡아 폴더가 남고, 셸은 사라진 경로에 남기 때문이다. `close_terminals`면
        그 Workspace의 터미널을 모두 닫고 진행한다.
        """

        # 터미널을 닫기 전에 소속·존재·main·잠김·변경 사항을 확인한다. 실패할 요청이 터미널만
        # 닫아 버리거나 다른 프로젝트의 터미널을 닫지 않게 하기 위해서다.
        # None: 이 프로젝트에서 이미 제거한 worktree(남은 터미널은 요청하면 닫는다).
        async def prepare_terminals(target: Path | None) -> None:
            # Resolving the target first also registers subdirectory aliases.
            reservations.enter_context(
                self.terminals.reserve_removal(workspace_id, self.projects.checkout_key, target)
            )
            sessions = self.terminals.list(workspace_id)
            if close_terminals:
                for terminal in sessions:
                    with suppress(NotFoundError):  # 그 사이에 닫힌 터미널
                        await self.terminals.close(terminal.id)
            elif target is not None:
                running = sum(terminal.status == "running" for terminal in sessions)
                if running:
                    raise ConflictError(
                        f"이 Worktree에서 실행 중인 터미널이 {running}개 있다. 터미널을 닫거나 "
                        "close_terminals=true로 다시 요청한다.",
                        code="worktree_in_use",
                    )

            await self.terminals.wait_for_closing(workspace_id)

        with ExitStack() as reservations:
            return await self.projects.remove_worktree(
                project_id, workspace_id, force=force, before_remove=prepare_terminals
            )

    async def aclose(self) -> None:
        """디스크 조회, 터미널, 실행 중인 명령을 정리하고 이벤트 구독을 끝낸다."""
        try:
            await self.disks.aclose()
            await self.terminals.aclose()
        finally:
            try:
                await self.exec.aclose()
            finally:
                self.events.close()


def create_services(data_dir: Path | None = None) -> StudioServices:
    # terminal 패키지는 pywinpty 등 무거운 의존이 있어 실제로 조립할 때만 불러온다.
    from ssd_studio.terminal.service import TerminalService

    root = resolve_data_dir(data_dir)
    make_private_dir(root)
    state = StateStore(state_file(root))
    events = EventBus()
    # 보호 변수(Provider 키)는 셸·exec뿐 아니라 git 자식(hook)에서도 뺀다.
    protected = ProtectedEnv()
    projects = ProjectService(state, events, git=find_git(), protected_env=protected)
    environments = EnvironmentService(state, events, protected_env=protected)
    exec_service = ExecService(environments)
    terminals = TerminalService(
        resolve_launch=environments.terminal_launch,
        resolve_user_launch=environments.user_terminal_launch,
        resolve_command_launch=environments.command_terminal_launch,
        resolve_integration=environments.integrated_terminal_launch,
        resolve_wsl_cwd=exec_service.resolve_wsl_cwd,
        notify=lambda: events.publish({"type": "terminals_changed"}),
        on_test_devices_cleared=lambda terminal_id, reason: events.publish(
            {"type": "test_devices_cleared", "terminal_id": terminal_id, "reason": reason}
        ),
    )
    artifacts = ArtifactService(state, events, projects, environments, terminals)
    disks = DiskService(environments, exec_service, terminals, events)
    # 지정을 먼저 지우고(그 터미널은 다시 지정할 수 없다) 그 machine의 목록을 버린다.
    environments.add_host_listener(terminals.host_changed)
    environments.add_host_listener(disks.forget)
    environments.on_ssh_connected = disks.ssh_connected
    return StudioServices(
        data_dir=root,
        state=state,
        events=events,
        projects=projects,
        environments=environments,
        exec=exec_service,
        artifacts=artifacts,
        terminals=terminals,
        disks=disks,
    )


__all__ = ["StudioServices", "create_services"]
