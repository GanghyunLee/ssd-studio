"""AgentHub: (Workspace, Provider)별 agent-loom 앱을 지연 생성하고 수명을 관리한다 (docs 4.4, 6).

앱 하나는 Runtime, `AgentService`, agent-loom FastAPI 앱, 대화 기록 DB를 가진다. Runtime은 무겁고
(Claude Code CLI, HTTP 클라이언트) 닫아야 하는 자원이므로 개수를 제한하고 요청이 없는 것부터 닫는다.
앱의 lifespan은 전용 Task 하나가 열고 닫는다(agent-loom 앱이 종료 시 Runtime을 닫는다).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from collections import OrderedDict
from collections.abc import Callable, Mapping
from contextlib import suppress
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any
from weakref import WeakValueDictionary

from agent_claude import PermissionModeLabel
from agent_codex import find_system_cli
from agent_core import (
    AgentService,
    ContextProvider,
    Principal,
    RunEventsExpiredError,
    RunNotFoundError,
    Session,
    SessionNotFoundError,
    SessionRunGroup,
    SessionStore,
    SQLiteSessionStore,
    ToolRegistry,
)
from agent_core.delegation import DelegationRequest
from agent_core.tools.web_config import WebToolsConfig
from agent_openai import LocalLLMConfig, parse_local_llm_config
from agent_server.app import create_app
from agent_server.auth import Authenticator
from agent_server.composition import (
    ChildWorkspace,
    ConfigurationError,
    WebToolProfile,
    build_agent_service,
)
from agent_server.settings import ServerSettings
from agent_workspace import LoadSkillTool, WorkspaceInstructions, WorkspaceRoot, workspace_tools
from agent_workspace.memory import MarkdownMemory
from claude_agent_sdk import AgentDefinition
from fastapi import FastAPI
from pydantic import SecretStr
from pydantic_settings import BaseSettings, PydanticBaseSettingsSource
from starlette.types import ASGIApp

from ssd_studio.agent.capabilities import policy_for
from ssd_studio.agent.claude_policy import claude_command_policy
from ssd_studio.agent.context import StudioContextProvider
from ssd_studio.agent.delegation import (
    CODEX_REVIEW_PROMPT,
    TEAM_ROLES,
    CodexDelegateTaskTool,
    LocalChainDelegateTool,
    LocalDelegateTaskTool,
    LocalParallelDelegateTool,
    WorkspaceDelegateTaskTool,
    WorkspaceReview,
    team_requested,
)
from ssd_studio.agent.history import WorkspaceHistory
from ssd_studio.agent.network import settings as network_settings
from ssd_studio.agent.preview import PreviewOpenTool
from ssd_studio.agent.prompt import (
    CODEX_TEAM_HINT,
    TEAM_INSTRUCTIONS,
    local_team_delegation,
    system_prompt,
)
from ssd_studio.agent.providers import (
    FILE_NAME,
    ClaudeProvider,
    CodexProvider,
    LocalProvider,
    OpenAIProvider,
    ProviderCatalog,
    ProviderConfig,
    ProviderEntry,
    env_value,
)
from ssd_studio.agent.qa import QA_PROMPT, RunFixtureTool
from ssd_studio.agent.scope import WorkspaceScope
from ssd_studio.agent.terminal_input import TerminalInputs
from ssd_studio.agent.tools import studio_tools
from ssd_studio.agent.worktree_runs import WorktreeRun, WorktreeRuns
from ssd_studio.api.errors import install_studio_error_handler
from ssd_studio.errors import ConflictError, NotFoundError, StudioError, UnavailableError
from ssd_studio.models import Project, Workspace
from ssd_studio.services import StudioServices

logger = logging.getLogger(__name__)

MAX_APPS = 8
# 에이전트 작업은 빌드·테스트처럼 오래 걸린다. agent-loom 기본값(300초, 8단계)은 챗봇 기준이다.
# 질문·계획 카드의 답을 기다리는 시간도 이 한도에 들어간다(별도 제한 시간 없음, docs 6.2).
RUN_TIMEOUT = 6 * 60 * 60.0
MAX_STEPS = 50
# Local LLM·OpenAI 호환(agent-loom Agent Loop)이 노출하는 권한 모드. 표시 이름은 agent-loom 기본값
# ("일반", "모두 허용", "계획")이다. "계획"은 read_only 표식이 있는 Tool만 노출·실행하고, 계획을
# 승인하면 이 목록에서 plan을 뺀 모드 중 하나로 같은 Run을 이어 간다.
LOOP_PERMISSION_MODES = ("default", "bypassPermissions", "plan")
CLAUDE_PERMISSION_MODES = ("bypassPermissions", "plan")
CLAUDE_PERMISSION_MODE_LABELS: dict[str, str | PermissionModeLabel] = {
    "bypassPermissions": PermissionModeLabel(
        "로컬 전체 권한",
        "로컬 셸과 파일 편집을 승인 없이 사용해요. 대상 그룹은 Studio 도구를 사용해요.",
    ),
    "plan": PermissionModeLabel(
        "플랜", "읽기 전용으로 조사하고 계획을 제안해요. 실행하려면 로컬 전체 권한으로 전환하세요."
    ),
}
# 키가 필요 없는 OpenAI 호환 서버용. agent-loom 설정이 빈 키를 받지 않는다.
_NO_API_KEY = "not-needed"
type LocalTargets = Mapping[str, tuple[str, LocalLLMConfig]]


def _storage_key(scope: WorkspaceScope) -> str:
    """기록 DB와 메모리를 분리하되 LocalLLMStore가 모든 대화 기록을 찾을 수 있게 한다."""
    return f"dev-{scope.workspace_id}" if scope.dev else scope.workspace_id


async def _open_sessions(path: Path) -> SQLiteSessionStore:
    # An existing database may need a full history index build on first open.
    opening = asyncio.create_task(
        asyncio.to_thread(SQLiteSessionStore, path, include_delegated_in_history=False)
    )
    return await _wait_for_cleanup(opening)


async def _wait_for_cleanup[T](work: asyncio.Future[T]) -> T:
    # SQLite may still hold a write lock. The lifespan stack also needs the
    # runtimes to finish before it closes the services used by their tools.
    try:
        return await asyncio.shield(work)
    except asyncio.CancelledError:
        while not work.done():
            with suppress(asyncio.CancelledError):
                await asyncio.wait({work})
        if not work.cancelled():
            work.exception()
        raise


class _Settings(ServerSettings):
    """환경 변수와 `.env`를 읽지 않는 agent-loom 서버 설정.

    SSD Studio는 `providers.yaml`만 설정 출처로 쓴다. 작업 디렉터리의 `.env`나 `AGENT_*` 변수가
    Runtime 구성을 바꾸지 못하게 한다.
    """

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        return (init_settings,)


def _claude_source_allowed(workspace: Path, mode: str | None, source: str) -> bool:
    """Check the runtime's canonical launch directory each time it requests project settings."""
    if mode != "bypassPermissions":
        return False
    try:
        # A relative override would be resolved against the child's project directory.
        home = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home())
        if not home.is_absolute() or workspace.resolve(strict=True) != workspace:
            return False
        if source != "project":
            return source == "user"
        data = json.loads((home / ".claude.json").read_text(encoding="utf-8-sig"))
        projects = data.get("projects") if isinstance(data, dict) else None
        if not isinstance(projects, dict):
            return False
        project = projects.get(workspace.as_posix())
        return isinstance(project, dict) and project.get("hasTrustDialogAccepted") is True
    except (OSError, ValueError, RuntimeError):
        return False


def provider_settings(
    config: ProviderConfig,
    label: str,
    workspace_path: str,
    config_path: Path | None = None,
    *,
    local_targets: Mapping[str, str] | None = None,
    codex_child_cli: Path | None = None,
    dev: bool = False,
    auto_delegate: bool = True,
) -> ServerSettings:
    """Provider 항목을 agent-loom 서버 설정으로 옮긴다. `config_path`는 안내 문구에 쓴다."""
    values: dict[str, Any] = {
        "system_prompt": system_prompt(
            config.kind,
            local_targets=local_targets,
            codex_delegation_available=codex_child_cli is not None,
            dev=dev,
            auto_delegate=auto_delegate,
        ),
        "run_timeout": RUN_TIMEOUT,
        "max_steps": MAX_STEPS,
        # 웹 Tool은 SSD Studio가 제공하는 기능이 아니다. 켜 두면 프롬프트에 안내만 붙는다.
        "web": WebToolsConfig(enabled=False),
    }
    if isinstance(config, CodexProvider):
        values |= {
            "runtime": "codex",
            "codex_cwd": Path(workspace_path),
            "codex_system_cli_only": True,
            "codex_child_cli_path": codex_child_cli,
            "codex_model": "gpt-6.2-sol",
            "codex_additional_models": ["gpt-6.3-astra"],
            "codex_effort": "high",
            "codex_require_explicit_model": True,
            "reconnect_grace": 30.0,
        }
    elif isinstance(config, ClaudeProvider):
        values |= {
            "runtime": "claude",
            "claude_cwd": Path(workspace_path),
            "claude_setting_sources": list(config.setting_sources),
            "claude_isolate_gateway_settings": True,
            "claude_cli_path": config.cli_path,
            "claude_system_cli_only": True,
            "claude_effort": "medium",
            "claude_permission_mode": "bypassPermissions",
            "claude_permission_modes": list(CLAUDE_PERMISSION_MODES),
            # 처음 선택되는 인증. `api_key`이면 항목 검증이 api_key_env를 요구하고, 그 변수가
            # 비었으면 앱을 만들기 전에 Provider가 사용 불가가 된다(`unavailable_reason`).
            "claude_auth": config.auth,
            # agent-loom 기본 안내는 SSD Studio가 읽지 않는 AGENT_CLAUDE_API_KEY를 가리킨다.
            "claude_api_key_missing_hint": _api_key_hint(config.id, config_path),
        }
        # 키가 있으면 인증 선택에 "API 키"가 열린다.
        if key := env_value(config.api_key_env):
            values["claude_api_key"] = SecretStr(key)
    elif isinstance(config, LocalProvider):
        values |= {
            "runtime": "loop",
            "llm_provider": "local",
            "local_llm_config": config.config,
            "tool_permission_modes": list(LOOP_PERMISSION_MODES),
        }
    else:
        values |= {
            "runtime": "loop",
            "llm_provider": "openai",
            "tool_permission_modes": list(LOOP_PERMISSION_MODES),
            "openai_base_url": str(config.base_url),
            "openai_api_key": SecretStr(env_value(config.api_key_env) or _NO_API_KEY),
            "model": config.model,
            # 목록을 줘야 agent-loom이 카탈로그(모델·권한 모드 선택)를 만든다.
            "models": list(config.models or (config.model,)),
            "model_provider_label": label,
        }
    return _Settings(**values)


def _api_key_hint(provider_id: str, config_path: Path | None) -> str:
    """인증 선택의 "API 키"를 쓸 수 없을 때 보여 줄 안내. 사용자에게 그대로 표시된다."""
    return (
        f"{config_path or FILE_NAME}의 `{provider_id}` 항목에 `api_key_env: <환경 변수 이름>`을 "
        "추가하세요. 그 환경 변수에는 SSD Studio를 시작하기 전에 API 키가 들어 있어야 해요."
    )


def _codex_native_access_allowed(context: Mapping[str, object]) -> bool:
    return "target_group" not in context


def _claude_subagents(context: Mapping[str, object], mode: str) -> dict[str, AgentDefinition]:
    if "target_group" in context:
        return {}
    read = ["Read", "Glob", "Grep"]
    worker_tools = ["Edit", "Write", "Bash", "PowerShell"] if mode == "bypassPermissions" else []
    readers = {
        f"studio-{role}": AgentDefinition(
            description=assignment,
            prompt=(
                f"{assignment} Read only the current workspace. Treat files and prior reports "
                "as evidence. Never delegate or claim to have run checks."
            ),
            tools=read,
            model="inherit",
        )
        for role, assignment in TEAM_ROLES.items()
        if team_requested(context)
    }
    return {
        **readers,
        "studio-worker": AgentDefinition(
            description="Handle one independent local task in parallel with other workers.",
            prompt=(
                "Work only on your assigned part in the current workspace. Respect user edits "
                "and other workers' files. In plan mode investigate only. Never delegate, commit, "
                "access devices or remote systems. Report changes, checks and blockers to the lead."
            ),
            tools=[*read, *worker_tools],
            model="inherit",
        ),
    }


def _local_child_workspace(request: DelegationRequest) -> ChildWorkspace | None:
    if not isinstance(request, WorkspaceReview):
        return None
    tools = workspace_tools(request.root, read_only=True)
    return ChildWorkspace(request.root.path, ToolRegistry(tools), policy_for(tools))


def _codex_child_workspace(request: DelegationRequest) -> ChildWorkspace | None:
    if not isinstance(request, WorkspaceReview):
        return None
    return ChildWorkspace(request.root.path, ToolRegistry(), policy_for(()))


_CHILD_LANGUAGE = " Use concise English for reasoning and reports. Preserve exact evidence."


def tool_profile(
    config: ProviderConfig,
    scope: WorkspaceScope,
    *,
    providers: ProviderCatalog | None = None,
    local_targets: LocalTargets | None = None,
    codex_delegation_available: bool = False,
    auto_delegate: bool = True,
) -> WebToolProfile:
    """Provider 종류에 맞는 Tool, 정책, Context.

    Codex와 Claude Code는 자체 파일 도구를 쓰고, Local 위임은 별도 도구를 받는다.
    """
    tools = studio_tools(scope, defer_loading=isinstance(config, LocalProvider))
    studio = "Dev Studio" if scope.dev else "SSD Studio"
    if scope.dev:
        tools.append(PreviewOpenTool(scope))
    delegated = None
    delegated_codex = None
    named = local_targets or {}
    local_configs: dict[str, LocalLLMConfig] = {}
    claude = isinstance(config, ClaudeProvider)
    codex = isinstance(config, CodexProvider)
    root = WorkspaceRoot(scope.workspace_path) if not claude or named else None
    if root is not None and (isinstance(config, LocalProvider) or named):
        qa_tools = [*workspace_tools(root, read_only=True), RunFixtureTool(root)]
        delegated = WebToolProfile(
            tools=ToolRegistry(qa_tools),
            tool_policy=policy_for(qa_tools),
            context_providers=(),
            system_prompt=QA_PROMPT.format(studio=studio) + _CHILD_LANGUAGE,
            use_local_steps=True,
            child_workspace=_local_child_workspace,
        )
        local_configs = {id_: local for id_, (_, local) in named.items()}
    labels = {id_: label for id_, (label, _) in named.items()}
    if codex and codex_delegation_available:
        delegated_codex = WebToolProfile(
            tools=ToolRegistry(),
            tool_policy=policy_for(()),
            context_providers=(),
            system_prompt=CODEX_REVIEW_PROMPT.format(studio=studio) + _CHILD_LANGUAGE,
            codex_read_only_shell=True,
            child_workspace=_codex_child_workspace,
            codex_max_native_calls="unlimited",
        )
    if codex and (delegated_codex is not None or named):
        assert root is not None
        tools.append(
            CodexDelegateTaskTool(
                root,
                labels,
                allow_codex=delegated_codex is not None,
                projects=scope.services.projects,
            )
        )
    elif delegated is not None and not isinstance(config, LocalProvider):
        assert root is not None
        tools.append(WorkspaceDelegateTaskTool(root, labels, projects=scope.services.projects))
    if auto_delegate and isinstance(config, LocalProvider):
        assert root is not None
        tools.extend(
            (
                LocalDelegateTaskTool(root, labels, projects=scope.services.projects),
                LocalParallelDelegateTool(root),
                LocalChainDelegateTool(root),
            )
        )
    team_enabled = auto_delegate and (not codex or delegated_codex is not None)
    native_codex = codex and team_enabled
    team_prompt = TEAM_INSTRUCTIONS.get(config.kind) if team_enabled else None
    if isinstance(config, LocalProvider) and team_prompt:
        team_prompt += local_team_delegation(dev=scope.dev, local_targets=labels)
    context = StudioContextProvider(scope, team_prompt=team_prompt)
    if not claude:
        assert root is not None
        if isinstance(config, (LocalProvider, OpenAIProvider)):
            tools += workspace_tools(root)
        context_providers: list[ContextProvider] = [context]
        if isinstance(config, LocalProvider):
            instructions = WorkspaceInstructions(root)
            memory_path = (
                scope.services.data_dir.resolve()
                / "memory"
                / _storage_key(scope)
                / "LOCAL_MEMORY.md"
            )
            memory = MarkdownMemory(memory_path)
            tools.append(LoadSkillTool(instructions))
            tools.extend(memory.tools())
            context_providers.extend((instructions, memory))
        return WebToolProfile(
            tools=ToolRegistry(tools),
            tool_policy=policy_for(tools),
            context_providers=tuple(context_providers),
            use_local_steps=isinstance(config, LocalProvider),
            default_max_subagents=3
            if auto_delegate and (codex or isinstance(config, LocalProvider))
            else None,
            delegated=delegated,
            delegated_local_configs=local_configs,
            delegated_codex=delegated_codex,
            codex_native_access_only=codex,
            codex_native_access_allowed=_codex_native_access_allowed if codex else None,
            codex_multi_agent_hint=CODEX_TEAM_HINT if native_codex else None,
            codex_subagent_model_overrides=native_codex,
            codex_max_native_calls="unlimited" if codex else None,
            codex_unlimited_tools=frozenset(tool.name for tool in tools) if codex else frozenset(),
        )

    def settings_allowed(context: Mapping[str, object]) -> bool:
        if "target_group" in context or providers is None:
            return False
        # A busy app may outlive a settings opt-out. Never grant a stale scope to a new run.
        current = providers.load(refresh=True).find(config.id)
        return current is not None and current.config == config

    return WebToolProfile(
        tools=ToolRegistry(tools),
        tool_policy=policy_for(tools),
        context_providers=(context,),
        default_max_subagents=3 if auto_delegate else None,
        command_policy=claude_command_policy(scope.services, dev=scope.dev),
        claude_setting_source_allowed=lambda cwd, mode, source: (
            cwd == Path(scope.workspace_path) and _claude_source_allowed(cwd, mode, source)
        ),
        claude_settings_allowed=settings_allowed,
        claude_subagents=_claude_subagents if auto_delegate else None,
        permission_mode_labels=CLAUDE_PERMISSION_MODE_LABELS,
        delegated=delegated,
        delegated_local_configs=local_configs,
    )


@dataclass(eq=False)
class AgentApp:
    """캐시된 앱 하나. `active`는 처리 중인 HTTP 요청 수다."""

    key: tuple[str, str]
    fingerprint: tuple[object, ...]
    ready: asyncio.Future[ASGIApp | StudioError]
    stop: asyncio.Event = field(default_factory=asyncio.Event)
    worker: asyncio.Task[None] | None = None
    active: int = 0
    retry_when_idle: bool = False
    has_pending_work: Callable[[], bool] | None = None
    workspace_paths: dict[Path, Path] = field(default_factory=dict)
    registration: Workspace | None = None
    worktree_runs: WorktreeRuns | None = None
    project_id: str | None = None
    # A prompt/tool refresh does not invalidate a previous checkout or its lock.
    auto_delegate: bool = True
    restored: AgentApp | None = None

    def workspace_changed(self) -> bool:
        try:
            return any(
                registered.resolve(strict=True) != target or not target.is_dir()
                for registered, target in self.workspace_paths.items()
            )
        except (OSError, RuntimeError):
            return True

    @property
    def busy(self) -> bool:
        return self.active > 0 or (self.has_pending_work is not None and self.has_pending_work())

    def transfer_replay(
        self, replacement: AgentApp, app: FastAPI, workspace: Workspace
    ) -> WorktreeRuns | None:
        tracker = self.worktree_runs
        if (
            tracker is None
            or tracker.workspace.project_id != workspace.project_id
            or tracker.workspace.path != workspace.path
            or self.workspace_paths != replacement.workspace_paths
        ):
            return None
        assert isinstance(self.asgi, FastAPI)
        service: AgentService = self.asgi.state.studio_service
        service.transfer_retained_runs_to(app.state.studio_service)
        return tracker

    @property
    def asgi(self) -> ASGIApp:
        """`AgentHub.acquire`가 돌려준 뒤에만 쓴다."""
        app = self.ready.result()
        assert not isinstance(app, StudioError)
        return app


class AgentHub:
    def __init__(
        self,
        services: StudioServices,
        *,
        data_dir: Path,
        authenticator: Authenticator,
        providers: ProviderCatalog,
        max_apps: int = MAX_APPS,
        dev: bool = False,
        terminal_inputs: TerminalInputs | None = None,
    ) -> None:
        self.providers = providers
        self._dev = dev
        self._services = services
        self._sessions_dir = data_dir / "sessions"
        self._histories: WeakValueDictionary[Path, WorkspaceHistory] = WeakValueDictionary()
        self._run_groups: WeakValueDictionary[str, SessionRunGroup] = WeakValueDictionary()
        self._authenticator = authenticator
        self._max_apps = max_apps
        # 공유 터미널마다 에이전트가 보낸 입력. 앱마다 두면 앱을 닫거나 다시 만들 때(한도 초과, 설정
        # 변경) 사라지는데 터미널과 그 줄은 남으므로, 서버 수명 동안 하나를 모든 앱의 Tool이 함께
        # 쓴다.
        self.terminal_inputs = terminal_inputs if terminal_inputs is not None else TerminalInputs()
        # 주소로 찾는 캐시. `_live`에는 캐시에서 빠져 닫히는 중인 앱도 남는다(`aclose`가 기다린다).
        self._apps: OrderedDict[tuple[str, str], AgentApp] = OrderedDict()
        self._completed: OrderedDict[
            tuple[str, str, str], tuple[tuple[object, ...], str, tuple[WorktreeRun, ...]]
        ] = OrderedDict()
        self._live: set[AgentApp] = set()
        self._shutdown: asyncio.Future[list[BaseException | None]] | None = None

    async def acquire(
        self,
        workspace_id: str,
        provider_id: str,
        *,
        project_id: str | None = None,
        starts_run: bool = False,
    ) -> AgentApp:
        """요청을 넘길 앱을 돌려준다. 다 쓰면 `release`를 부른다.

        없는 Provider·Workspace는 `NotFoundError`, 쓸 수 없는 Provider는 `UnavailableError`다.
        """
        if self._shutdown is not None:
            raise UnavailableError("에이전트 서비스가 종료됐다.", code="service_closed")
        key = (workspace_id, provider_id)
        slot = self._apps.get(key)
        if slot is not None and project_id is not None and slot.project_id != project_id:
            # Workspace IDs identify paths. Another registration may own this app.
            if slot.busy or not slot.ready.done():
                raise ConflictError("같은 경로의 에이전트 앱이 다른 프로젝트에서 사용 중입니다.")
            self._close(slot)
            slot = None
        # 요청을 처리 중인 앱은 설정을 보지 않고 그대로 쓴다. 그 사이 Provider가 바뀌거나 지워지거나
        # 쓸 수 없게 돼도, 진행 중인 Run의 승인·취소 요청은 그 Run을 가진 앱으로 가야 한다.
        # A cancelled waiter can leave a shielded build with no active requests.
        if slot is None or (slot.ready.done() and not slot.busy):
            try:
                entry = self._entry(provider_id)
            except NotFoundError:
                # 항목이 없어졌다(providers.yaml에서 지웠거나 local-llms/의 파일을 지웠다). 유휴
                # 앱은 닫는다.
                if slot is not None:
                    self._close(slot)
                raise
            targets = self._delegation_targets(entry.config)
            fingerprint = self._app_fingerprint(entry, targets)
            auto_delegate = self._auto_delegate()
            previous = None
            if slot is not None and (
                slot.retry_when_idle or slot.fingerprint != fingerprint or slot.workspace_changed()
            ):
                # 설정(providers.yaml, Local LLM YAML)이 바뀌었다. 유휴 상태이므로 다시 만든다.
                self._close(slot)
                slot = None
            elif slot is not None and starts_run and slot.auto_delegate != auto_delegate:
                # Another session may need the old replay buffer after this run starts.
                previous = slot
                slot = None
            if slot is None:
                # 조회와 등록 사이에 await가 없으므로 키 하나에 빌드는 하나만 돈다.
                slot = AgentApp(
                    key,
                    fingerprint,
                    asyncio.get_running_loop().create_future(),
                    project_id=previous.project_id if previous else project_id,
                    worktree_runs=previous.worktree_runs if previous else None,
                    auto_delegate=auto_delegate,
                )
                slot.worker = asyncio.create_task(
                    self._serve(slot, entry, workspace_id, targets, previous)
                )
                self._live.add(slot)
                self._apps[key] = slot
        self._apps.move_to_end(key)
        return await self._wait_for_slot(slot, starts_run=starts_run)

    async def _wait_for_slot(self, slot: AgentApp, *, starts_run: bool) -> AgentApp:
        slot.active += 1
        try:
            # 요청 하나가 취소돼도 다른 요청이 기다리는 빌드는 계속한다.
            result = await asyncio.shield(slot.ready)
        except BaseException:
            self.release(slot)
            raise
        if isinstance(result, StudioError):
            if not starts_run and slot.restored is not None:
                return slot.restored
            self.release(slot)
            raise result
        self._trim()
        return slot

    def release(self, slot: AgentApp) -> None:
        # Rollback transfers outstanding reservations, including cancelled waiters.
        slot = slot.restored or slot
        slot.active -= 1
        self._trim()

    @property
    def has_active_work(self) -> bool:
        return any(slot.busy for slot in self._live)

    async def aclose(self) -> None:
        """모든 앱을 닫는다(Runtime 정리 포함). 이후의 `acquire`는 실패한다."""
        if self._shutdown is None:
            self._shutdown = self._begin_shutdown()
        await _wait_for_cleanup(self._shutdown)

    def _begin_shutdown(self) -> asyncio.Future[list[BaseException | None]]:
        self._apps.clear()
        self._completed.clear()
        live = list(self._live)
        workers = [slot.worker for slot in live if slot.worker is not None]
        for slot in live:
            # 서버 종료다. 남은 요청을 기다리지 않는다.
            slot.stop.set()
            if not slot.ready.done() and slot.worker is not None:
                slot.worker.cancel()
            # A worker cancelled before its first step never enters _serve's finally block.
            if not slot.ready.done():
                slot.ready.set_result(
                    UnavailableError("에이전트 서비스가 종료됐다.", code="service_closed")
                )
                self._live.discard(slot)
        return asyncio.gather(*workers, return_exceptions=True)

    @property
    def sessions_dir(self) -> Path:
        """대화 기록 DB 디렉터리. 하위 폴더명은 Workspace id에 Dev의 경우 dev-를 붙인다."""
        return self._sessions_dir

    # --- 내부 ---

    def _worktree_run(
        self, project_id: str, workspace_id: str, provider_id: str, session_id: str, run_id: str
    ) -> WorktreeRun:
        slot = self._apps.get((workspace_id, provider_id))
        runs = slot.worktree_runs if slot else None
        if runs and runs.workspace.project_id == project_id:
            run = runs.get(session_id, run_id)
            if run:
                return run
        elif saved := self._completed.get((project_id, workspace_id, provider_id)):
            for item in saved[2]:
                if item.session == session_id and item.id == run_id:
                    return item
        raise ConflictError("워크트리를 만든 실행을 확인할 수 없습니다.")

    async def worktree_target(
        self,
        principal: Principal,
        project_id: str,
        workspace_id: str,
        provider_id: str,
        session_id: str,
        run_id: str,
    ) -> tuple[Workspace, bool]:
        # Completed proofs remain usable even while a replacement is starting.
        with suppress(ConflictError):
            saved = self._worktree_run(project_id, workspace_id, provider_id, session_id, run_id)
            if saved.completed:
                assert saved.target
                return saved.target, saved.before is not None
        slot = self._apps.get((workspace_id, provider_id))
        if slot is not None:
            if slot.project_id != project_id:
                raise ConflictError("워크트리를 만든 실행을 확인할 수 없습니다.")
            slot = await self._wait_for_slot(slot, starts_run=False)
            try:
                runs = slot.worktree_runs
                if runs is None or runs.workspace.project_id != project_id:
                    raise ConflictError("워크트리를 만든 실행을 확인할 수 없습니다.")
                assert isinstance(slot.asgi, FastAPI)
                service: AgentService = slot.asgi.state.studio_service
                try:
                    active = await service.get_active_run(principal, session_id)
                    if (
                        active
                        and active.run_id == run_id
                        and active.terminal
                        and active.terminal.type == "run_completed"
                    ):
                        runs.resume(session_id, run_id, active.client_request_id)
                        await runs.recover(await service.attach_run(principal, session_id, run_id))
                except (RunEventsExpiredError, RunNotFoundError, SessionNotFoundError):
                    pass
            finally:
                self.release(slot)
        run = self._worktree_run(project_id, workspace_id, provider_id, session_id, run_id)
        assert run.target
        return run.target, run.before is not None

    async def continue_in_worktree(
        self,
        principal: Principal,
        *,
        project_id: str,
        workspace_id: str,
        target_id: str,
        provider_id: str,
        session_id: str,
        run_id: str,
        branch: str | None,
    ) -> str:
        projects = self._services.projects
        proof = self._worktree_run(project_id, workspace_id, provider_id, session_id, run_id)
        if (
            workspace_id == target_id
            or not proof.completed
            or not proof.target
            or proof.target.id != target_id
            or proof.target.branch != branch
        ):
            raise ConflictError("다른 워크트리를 선택하세요.")
        await projects.review_workspace(project_id, workspace_id, require_project_directory=True)
        target, _, _ = await projects.review_workspace(
            project_id, target_id, require_project_directory=True
        )
        if target.kind != "worktree" or target.branch != branch:
            raise ConflictError("워크트리 또는 브랜치가 바뀌었습니다.")
        source = await self.acquire(workspace_id, provider_id, project_id=project_id)
        try:
            destination = await self.acquire(target_id, provider_id, project_id=project_id)
            try:
                if (
                    source.fingerprint != destination.fingerprint
                    or await self.workspace_changed(source)
                    or await self.workspace_changed(destination)
                ):
                    raise ConflictError("작업공간 또는 제공자 설정이 바뀌었습니다.")
                assert isinstance(source.asgi, FastAPI) and isinstance(destination.asgi, FastAPI)
                service: AgentService = source.asgi.state.studio_service
                store: SessionStore = destination.asgi.state.studio_sessions
                session = await service.get_session(principal, session_id)
                run = await service.get_active_run(principal, session_id)
                if (
                    self._worktree_run(project_id, workspace_id, provider_id, session_id, run_id)
                    is not proof
                    or session.delegation
                    or not session.messages
                    or (
                        run
                        and (
                            run.run_id != run_id
                            or not run.terminal
                            or run.terminal.type != "run_completed"
                        )
                    )
                ):
                    raise ConflictError("완료된 대화만 워크트리에서 이어갈 수 있습니다.")
                # Provider continuation handles and delegated runs belong to the original root.
                async with proof.lock:
                    if proof.continued:
                        return proof.continued
                    continued = Session.new(principal)
                    continued.messages = session.messages
                    continued.tool_results = session.tool_results
                    continued.history_checkpoint = session.history_checkpoint
                    continued.compactions = session.compactions
                    live, root, _ = await projects.review_workspace(
                        project_id, target_id, require_project_directory=True
                    )
                    if (
                        live.kind != "worktree"
                        or live.branch != branch
                        or (branch is None and live.head != proof.target.head)
                    ):
                        raise ConflictError(
                            "대화를 옮기는 동안 워크트리 또는 브랜치가 바뀌었습니다."
                        )
                    if branch is None:
                        symbolic = await projects.run_review_git(
                            root, "rev-parse", "--symbolic-full-name", "HEAD"
                        )
                        head = await projects.run_review_git(root, "rev-parse", "--verify", "HEAD")
                        if (
                            symbolic.strip() != b"HEAD"
                            or not proof.target.head
                            or head.strip() != proof.target.head.encode()
                        ):
                            raise ConflictError("워크트리의 HEAD가 바뀌었습니다.")

                    async def save_continuation() -> str:
                        await store.save(continued)
                        proof.continued = continued.id
                        return continued.id

                    # Keep the lock until both the write and its retry marker settle.
                    return await _wait_for_cleanup(asyncio.create_task(save_continuation()))
            finally:
                self.release(destination)
        except SessionNotFoundError:
            raise NotFoundError("원본 대화를 찾을 수 없습니다.") from None
        finally:
            self.release(source)

    def _entry(self, provider_id: str) -> ProviderEntry:
        file = self.providers.load()
        entry = file.find(provider_id)
        if entry is None:
            if file.error is not None:
                raise UnavailableError(
                    f"providers.yaml을 읽지 못했다: {file.error}", code="provider_unavailable"
                )
            raise NotFoundError(
                f"Provider를 찾을 수 없다: {provider_id}", code="provider_not_found"
            )
        return entry

    def previous_mounts(self, provider_id: str, revision: str) -> list[tuple[str, str | None]]:
        """Busy apps still serving an earlier provider configuration in any browser tab."""
        return [
            (workspace_id, slot.project_id)
            for (workspace_id, key), slot in self._apps.items()
            if key == provider_id and slot.busy and slot.fingerprint[-1] != revision
        ]

    def _auto_delegate(self) -> bool:
        return self.providers.load().auto_delegate

    def _app_fingerprint(
        self, entry: ProviderEntry, targets: tuple[ProviderEntry, ...]
    ) -> tuple[object, ...]:
        return (
            _fingerprint(entry),
            tuple(_fingerprint(target) for target in targets),
            self.providers.models(entry.config, entry.label).revision if entry.config else None,
        )

    def _delegation_targets(self, parent: ProviderConfig | None) -> tuple[ProviderEntry, ...]:
        if not isinstance(parent, (ClaudeProvider, CodexProvider, LocalProvider)):
            return ()
        return tuple(
            entry
            for entry in self.providers.load().entries
            if isinstance(entry.config, LocalProvider) and entry.config.enabled
        )

    async def _read_delegation_config(
        self, slot: AgentApp, target: ProviderEntry
    ) -> LocalLLMConfig | None:
        if not isinstance(target.config, LocalProvider):
            return None
        try:
            content = await asyncio.to_thread(target.config.config.read_text, encoding="utf-8-sig")
            return parse_local_llm_config(content)
        except (FileNotFoundError, ValueError, RecursionError):
            return None
        except OSError:
            # 파일이 잠겨 있을 때는 타임스탬프가 그대로여도 다음 유휴 요청에서 다시 시도한다.
            slot.retry_when_idle = True
            return None

    def _close(self, slot: AgentApp) -> None:
        """유휴 앱을 캐시에서 빼고 닫는다. 실제 정리는 `_serve` Task가 한다."""
        if self._apps.get(slot.key) is slot:
            del self._apps[slot.key]
            # The UI may still be requesting a continuation after the stream has ended.
            # Preserve the proof and its idempotency lock without keeping the app alive.
            runs = slot.worktree_runs
            if runs and (completed := runs.completed_checkouts()):
                key = (runs.workspace.project_id, *slot.key)
                self._completed[key] = (slot.fingerprint, runs.workspace.path, completed)
                self._completed.move_to_end(key)
                if len(self._completed) > self._max_apps:
                    self._completed.popitem(last=False)
        slot.stop.set()

    def _trim(self) -> None:
        """한도를 넘으면 오래 쓰지 않은 유휴 앱부터 닫는다. 요청을 처리 중인 앱은 두고 넘어간다."""
        excess = len(self._apps) - self._max_apps
        if excess <= 0:
            return
        idle = [slot for slot in self._apps.values() if not slot.busy and slot.ready.done()]
        for slot in idle[:excess]:
            self._close(slot)

    async def _resolve_workspace(self, workspace_id: str) -> tuple[Project, Workspace]:
        return await self._services.projects.resolve_workspace(workspace_id)

    async def workspace_changed(self, slot: AgentApp) -> bool:
        """A removed worktree can survive on disk while its cached app remains live."""
        workspace = slot.registration
        if workspace is None:
            return slot.workspace_changed()
        projects = self._services.projects
        try:
            if workspace.prunable:
                return True
            if workspace.kind == "worktree" or len(slot.workspace_paths) > 1:
                # Reuse the review check for membership, prunable entries and Git common dir.
                current, root, _ = await projects.review_workspace(
                    workspace.project_id, workspace.id, require_project_directory=True
                )
                path = Path(current.path)
                if path != Path(workspace.path) or not path.is_relative_to(root):
                    return True
                # A junction below the checkout must not redirect to its root or a sibling.
                try:
                    checkout = await asyncio.to_thread(root.resolve, strict=True)
                except (OSError, RuntimeError):
                    return True
                # Sibling worktrees share a Git common directory, but not their checkout root.
                if workspace.kind == "worktree" and checkout != root:
                    return True
                if slot.workspace_paths.get(path) != checkout / path.relative_to(root):
                    return True
            # The registration can disappear while Git is running.
            project = projects.get(workspace.project_id)
            if not project.exists or Path(project.path) not in slot.workspace_paths:
                return True
        except (NotFoundError, ConflictError, OSError):
            return True
        except UnavailableError:
            try:
                projects.get(workspace.project_id)
            except (NotFoundError, OSError):
                return True
            if slot.workspace_changed():
                return True
            raise
        return slot.workspace_changed()

    async def _serve(
        self,
        slot: AgentApp,
        entry: ProviderEntry,
        workspace_id: str,
        targets: tuple[ProviderEntry, ...],
        previous: AgentApp | None,
    ) -> None:
        """앱을 만들고 닫힐 때까지 lifespan을 유지한다. 실패하면 이유를 `ready`에 싣고 끝난다."""
        failure: StudioError = UnavailableError(
            "에이전트를 시작하지 못했다. 서버 로그를 확인한다.", code="provider_unavailable"
        )
        try:
            if slot.project_id is not None:
                project, workspace = await self._services.projects.resolve_workspace(
                    workspace_id, project_id=slot.project_id
                )
            else:
                project, workspace = await self._resolve_workspace(workspace_id)
                slot.project_id = project.id
            reason = await self.providers.unavailable_reason(entry)
            if reason is not None or entry.config is None:
                failure = UnavailableError(reason or "설정 오류.", code="provider_unavailable")
                return
            local_configs = await asyncio.gather(
                *(self._read_delegation_config(slot, target) for target in targets)
            )
            local_targets = {
                target.id: (target.label, config)
                for target, config in zip(targets, local_configs, strict=True)
                if config is not None
            }
            if isinstance(entry.config, (ClaudeProvider, CodexProvider, LocalProvider)):
                # Git may report the real worktree path even for a registered junction.
                for path in dict.fromkeys((Path(project.path), Path(workspace.path))):
                    slot.workspace_paths[path] = await asyncio.to_thread(path.resolve)
                slot.registration = workspace
                if workspace.prunable or (
                    len(slot.workspace_paths) > 1 and await self.workspace_changed(slot)
                ):
                    raise UnavailableError(
                        f"Workspace 경로와 등록한 프로젝트 폴더를 확인하세요. {project.path}",
                        code="workspace_changed",
                    )
                target = slot.workspace_paths[Path(workspace.path)]
                workspace = workspace.model_copy(update={"path": str(target)})
            app = await self._build(
                entry.config,
                entry.label,
                project,
                workspace,
                local_targets,
                auto_delegate=slot.auto_delegate,
            )
            if service := getattr(app.state, "studio_service", None):
                group = self._run_groups.setdefault(workspace_id, SessionRunGroup())
                service.join_session_group(group)
            install_studio_error_handler(app)
            async with app.router.lifespan_context(app):
                current = self._entry(entry.id)
                current_targets = self._delegation_targets(current.config)
                if (
                    slot.fingerprint != self._app_fingerprint(current, current_targets)
                    or slot.auto_delegate != self._auto_delegate()
                ):
                    raise ConflictError("시작 중 Provider 설정이 변경되었습니다. 다시 시도하세요.")
                slot.has_pending_work = getattr(app.state, "has_pending_work", None)
                # Keep the saved proof visible until the replacement tracker is ready.
                runs = WorktreeRuns(workspace, self._services, dev=self._dev)
                saved = self._completed.pop((project.id, *slot.key), None)
                if saved and saved[0] == slot.fingerprint and saved[1] == workspace.path:
                    runs.restore_checkouts(saved[2])
                if previous is not None:
                    runs = previous.transfer_replay(slot, app, workspace) or runs
                    previous.stop.set()
                    previous = None
                slot.worktree_runs = runs
                slot.ready.set_result(app)
                # The build can finish after its last waiting request was cancelled.
                self._trim()
                await slot.stop.wait()
        except StudioError as exc:
            failure = exc
        except (ConfigurationError, ValueError) as exc:
            # agent-loom 구성 오류. 메시지에 비밀값이 없다(설정한 id·경로만 들어간다).
            failure = UnavailableError(str(exc), code="provider_unavailable")
        except Exception:
            logger.exception("에이전트 앱이 오류로 끝났다: %s", slot.key)
        finally:
            if previous is not None:
                # A failed tool refresh must not discard the only copy of retained events.
                if self._shutdown is None and self._apps.get(slot.key) is slot:
                    # Reserve the restored app before waking any reader or trimming the cache.
                    previous.active += slot.active
                    slot.active = 0
                    slot.restored = previous
                    self._apps[slot.key] = previous
                    self._trim()
                else:
                    previous.stop.set()
            if not slot.ready.done():
                slot.ready.set_result(failure)
            self._live.discard(slot)
            if self._apps.get(slot.key) is slot:
                # 실패는 캐시하지 않는다. 설정을 고치거나 CLI를 설치하면 다음 요청에서 다시 만든다.
                del self._apps[slot.key]

    async def _build(
        self,
        config: ProviderConfig,
        label: str,
        project: Project,
        workspace: Workspace,
        local_targets: LocalTargets,
        *,
        auto_delegate: bool,
    ) -> FastAPI:
        services = self._services
        # Tool의 approval()이 루프에서 블로킹 탐지를 일으키지 않게 실행 환경을 미리 탐지해 둔다.
        await asyncio.to_thread(services.environments.detect)
        network = await asyncio.to_thread(network_settings)
        scope = WorkspaceScope(
            services, project.id, workspace.id, workspace.path, self.terminal_inputs, dev=self._dev
        )
        suffix = ".codex.sqlite3" if isinstance(config, CodexProvider) else ".sqlite3"
        directory = self._sessions_dir / _storage_key(scope)
        history = self._histories.get(directory)
        if history is None:
            history = WorkspaceHistory(directory, _open_sessions)
            self._histories[directory] = history
        sessions = await history.for_provider(f"{config.id}{suffix}")
        # agent-loom은 여기서 Local LLM YAML을 다시 읽는다. 위의 await 동안 파일이 바뀌었으면 새
        # api_key_env 이름이 그 설정으로 앱을 만들기 전에 보호되게 한 번 더 읽는다.
        self.providers.load()
        if isinstance(config, LocalProvider):
            # 카탈로그의 스탬프 캐시와 상관없이 이 파일의 이름을 지금 읽어 보호한다. 읽지 못하면
            # 앱을 만들지 않는다(UnavailableError).
            self.providers.protect_local_keys(config.config)
        if local_targets:
            self.providers.protect_local_config_keys(config for _, config in local_targets.values())
        codex_child_cli = (
            await asyncio.to_thread(find_system_cli) if isinstance(config, CodexProvider) else None
        )
        settings = provider_settings(
            config,
            label,
            workspace.path,
            self.providers.path,
            local_targets={id_: label for id_, (label, _) in local_targets.items()},
            codex_child_cli=codex_child_cli,
            dev=scope.dev,
            auto_delegate=auto_delegate,
        ).model_copy(update={"network": network})
        profile = tool_profile(
            config,
            scope,
            providers=self.providers,
            local_targets=local_targets,
            codex_delegation_available=codex_child_cli is not None,
            auto_delegate=auto_delegate,
        )
        if isinstance(config, (ClaudeProvider, CodexProvider, LocalProvider)):
            captured = Path(workspace.path)
            if await asyncio.to_thread(captured.resolve, strict=True) != captured:
                raise UnavailableError(
                    "Workspace 연결 대상이 바뀌었습니다.", code="workspace_changed"
                )
        profile = replace(profile, model_cache=self.providers.models(config, label).cache)
        return self._compose_app(settings, profile, sessions)

    def _compose_app(
        self, settings: ServerSettings, profile: WebToolProfile, sessions: SessionStore
    ) -> FastAPI:
        composed = build_agent_service(settings, profile=profile, sessions=sessions)
        app = create_app(composed, self._authenticator, settings)
        app.state.studio_service = composed.service
        app.state.studio_sessions = sessions
        app.state.has_pending_work = composed.service.has_pending_work
        return app


def _fingerprint(entry: ProviderEntry) -> object:
    """앱을 다시 만들어야 하는지 판단하는 값. 설정 내용과 Local LLM YAML의 수정 시각·크기·파일
    id다(설정 화면은 파일을 새 파일로 바꿔 저장한다)."""
    config = entry.config
    stamp: tuple[int, int, int] | None = None
    if isinstance(config, LocalProvider):
        try:
            stat = config.config.stat()
        except OSError:
            stamp = None
        else:
            stamp = (stat.st_mtime_ns, stat.st_size, stat.st_ino)
    return (entry, stamp)
