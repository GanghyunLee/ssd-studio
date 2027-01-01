"""에이전트 연동을 SSD Studio 앱에 붙이는 진입점 (docs/architecture.md 4.4).

앱 팩토리는 `install_agent`만 호출한다. Studio별 요청을 해당 agent-loom 앱으로 넘기는 ASGI
디스패처, `GET /api/studio/agent/providers`, 설정 화면의 Local LLM 관리
(`/api/studio/agent/local-llms`)를 붙이고, 서버 종료 시 Hub를 닫는다.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Iterable
from contextlib import AsyncExitStack, asynccontextmanager, suppress
from pathlib import Path
from typing import Any, Protocol

from agent_core import AgentService, InvalidInputError, Principal, SessionNotFoundError
from agent_network import NetworkConfigurationError, NetworkSettings, default_settings_path
from agent_server.auth import AccessDeniedError, AuthenticationError
from agent_server.network import network_settings_router
from fastapi import APIRouter, Depends, FastAPI, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from starlette.requests import HTTPConnection
from starlette.types import ASGIApp, Receive, Scope, Send

from ssd_studio.agent.db import DbHub
from ssd_studio.agent.excel import ExcelHub
from ssd_studio.agent.gateway_budget import GatewayBudget, GatewayBudgetReader
from ssd_studio.agent.history import transcript_parent
from ssd_studio.agent.hub import AgentHub
from ssd_studio.agent.local_llms import MAX_TEXT, LocalLLMFile, LocalLLMSpec, LocalLLMStore
from ssd_studio.agent.models import model_router
from ssd_studio.agent.network import db_network
from ssd_studio.agent.network import settings as network_settings
from ssd_studio.agent.providers import FILE_NAME, ProviderCatalog
from ssd_studio.api.db import db_router
from ssd_studio.api.errors import error_response
from ssd_studio.api.excel import excel_router
from ssd_studio.errors import ConflictError, InvalidRequestError, StudioError
from ssd_studio.services import StudioServices
from ssd_studio.services.db import DbService
from ssd_studio.services.environments import EnvironmentService
from ssd_studio.services.excel import ExcelService

logger = logging.getLogger(__name__)

MOUNT_PATH = "/agent"
PROVIDERS_PATH = "/api/studio/agent/providers"
GATEWAY_BUDGET_PATH = "/api/studio/agent/gateway-budget"
LOCAL_LLMS_PATH = "/api/studio/agent/local-llms"

# Claude Code 인증에 쓰는 비밀 변수. `providers.yaml`에 이름이 없어도 터미널과 exec 자식
# 프로세스에는 넘기지 않는다. 모델이 `env`를 실행해 Tool 결과로 새는 것을 막는다.
# `AWS_SECRET_ACCESS_KEY`·`AWS_SESSION_TOKEN`은 터미널의 `aws` 명령이 쓸 수 있다.
CREDENTIAL_ENV = (
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "ANTHROPIC_CUSTOM_HEADERS",
    "CLAUDE_CODE_CLIENT_KEY_PASSPHRASE",
    "CLAUDE_CODE_OAUTH_TOKEN",
    "AWS_BEARER_TOKEN_BEDROCK",
)

# 로컬 사용자 한 명이 같은 Studio와 Workspace에서 Provider별 런타임을 함께 쓴다.
STUDIO_PRINCIPAL = Principal(user_id="local", tenant_id="ssd-studio")


class SessionGuard(Protocol):
    """`ssd_studio.api.auth.StudioAuth` 중 에이전트 연동이 쓰는 부분."""

    def verify(self, conn: HTTPConnection) -> str | None:
        """통과하면 None, 아니면 `"unauthenticated"` 또는 `"forbidden"`."""
        ...

    async def require_session(self, conn: HTTPConnection) -> None: ...

    def protect(self, app: ASGIApp) -> ASGIApp: ...


class WorktreeTarget(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    dev: bool
    project_id: str
    workspace_id: str
    provider_id: str
    session_id: str
    run_id: str


class WorktreeSession(WorktreeTarget):
    target_id: str
    branch: str | None


class StudioAuthenticator:
    """agent-loom API의 인증을 SSD Studio 세션 검사(쿠키, Host, Origin)에 맡긴다."""

    def __init__(self, guard: SessionGuard) -> None:
        self._guard = guard

    async def authenticate(self, request: Request) -> Principal:
        # FastAPI resolves this dependency after reading the message or compaction body.
        if check := request.scope.get("studio.check_workspace"):
            await check()
        failure = self._guard.verify(request)
        if failure is None:
            if remember := request.scope.get("studio.worktree_request"):
                with suppress(ValueError):
                    body = await request.json()
                    if isinstance(body, dict) and isinstance(body.get("client_request_id"), str):
                        remember(body["client_request_id"])
            return STUDIO_PRINCIPAL
        if failure == "unauthenticated":
            raise AuthenticationError()
        raise AccessDeniedError()


class AgentDispatcher:
    """`/{workspace_id}/{provider_id}/...` 요청을 Hub의 앱으로 넘긴다.

    `receive`/`send`를 그대로 넘겨 하위 앱이 SSE 연결 종료와 Run 재연결 유예를 처리하게 한다.
    하위 앱이 `/api/...`로 보도록 `root_path`만 늘린다.
    """

    def __init__(self, hub: AgentHub, *, follow: bool = False) -> None:
        self._hub = hub
        self._follow = follow

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "websocket":
            # agent-loom API에는 WebSocket이 없다. 수락하지 않고 닫는다.
            await send({"type": "websocket.close", "code": 1008})
            return
        if scope["type"] != "http":
            return
        root_path: str = scope.get("root_path", "")
        path: str = scope["path"]
        route = path[len(root_path) :] if root_path and path.startswith(root_path) else path
        parts = route.lstrip("/").split("/", 2)
        if len(parts) < 2 or not parts[0] or not parts[1]:
            response = error_response(404, "not_found", "에이전트 경로가 올바르지 않다.")
            await response(scope, receive, send)
            return
        workspace_id, provider_id = parts[0], parts[1]
        project_id = HTTPConnection(scope).headers.get("x-studio-project") if self._follow else None
        starts_run = scope["method"] == "POST" and route.rstrip("/").endswith(
            ("/messages", "/compact")
        )
        try:
            slot = await self._hub.acquire(
                workspace_id, provider_id, project_id=project_id, starts_run=starts_run
            )
        except StudioError as exc:
            response = error_response(exc.status, exc.code, exc.message)
            await response(scope, receive, send)
            return
        try:

            async def check_workspace() -> None:
                if await self._hub.workspace_changed(slot):
                    slot.retry_when_idle = True
                    raise ConflictError(
                        "Workspace 경로나 등록이 바뀌었습니다. 프로젝트 목록을 확인하세요.",
                        code="workspace_changed",
                    )

            child = dict(scope)
            # An in-use app still owns approvals and cancellation for the previous target.
            if starts_run:
                child["studio.check_workspace"] = check_workspace
            child["root_path"] = f"{root_path}/{workspace_id}/{provider_id}"
            if self._follow and slot.worktree_runs and len(parts) == 3:
                runs = slot.worktree_runs
                match scope["method"], parts[2].strip("/").split("/"):
                    case "POST", ["api", "sessions", session, "messages"]:
                        before = await runs.snapshot()
                        if before is not None:

                            def remember(request_id: str) -> None:
                                if 0 < len(request_id) <= 256:
                                    runs.remember(session, request_id, before)

                            child["studio.worktree_request"] = remember
                        send = runs.observe(send, starting=True, before=before)
                    case "GET", ["api", "sessions", session, "runs", run_id, "events"]:
                        assert isinstance(slot.asgi, FastAPI)
                        service: AgentService = slot.asgi.state.studio_service
                        try:
                            active = await service.get_active_run(STUDIO_PRINCIPAL, session)
                        except SessionNotFoundError:
                            active = None
                        if active and active.run_id == run_id:
                            runs.resume(session, run_id, active.client_request_id)
                            send = runs.observe(
                                send, starting=False, replay_through=active.last_seq, run_id=run_id
                            )
            parent = HTTPConnection(scope).headers.get("x-studio-parent-session")
            if parent and scope["method"] == "GET":
                token = transcript_parent.set(parent)
                try:
                    await slot.asgi(child, receive, send)
                finally:
                    transcript_parent.reset(token)
            else:
                await slot.asgi(child, receive, send)
        finally:
            self._hub.release(slot)


class KeyProtection:
    """Provider 키가 든 환경 변수를 터미널·exec 자식 프로세스의 환경에서 빼게 한다 (docs 7).

    키는 서버 프로세스 환경에서 읽으므로(Hub, Claude Code CLI) 여기서 빼도 Provider는 그대로
    동작한다.
    목록은 줄이지 않는다. 파일에서 지운 이름도 그 키로 만든 앱이 떠 있을 수 있고, 설정 파일을
    잠깐 읽지 못했다고 보호가 풀려서도 안 된다.
    """

    def __init__(self, environments: EnvironmentService) -> None:
        self._environments = environments
        self._names: set[str] = set(CREDENTIAL_ENV)
        environments.set_protected_env(sorted(self._names))

    def update(self, names: Iterable[str]) -> None:
        for name in sorted(set(names) - self._names):
            try:
                self._environments.set_protected_env(sorted(self._names | {name}))
            except InvalidRequestError:
                # 서비스가 받지 않는 이름. 나머지 이름의 보호는 그대로 둔다.
                logger.warning("환경 변수 %r를 터미널 환경에서 뺄 수 없다.", name)
                continue
            self._names.add(name)


class LocalLLMText(BaseModel):
    """`PUT /agent/local-llms/{id}` 본문: 파일 전체."""

    model_config = ConfigDict(extra="forbid")

    text: str = Field(max_length=MAX_TEXT)
    expected_text: str | None = Field(default=None, max_length=MAX_TEXT)


def local_llm_router(store: LocalLLMStore, guard: SessionGuard) -> APIRouter:
    """설정 화면의 Local LLM 관리(docs 4.2). 파일 처리와 검증은 `LocalLLMStore`가 한다.

    파일 작업(64KB 이하의 로컬 파일)은 스레드로 넘기지 않고 이벤트 루프에서 한다. 저장 뒤
    `ProviderCatalog.load()`가 키 보호(`on_reload` → `EnvironmentService`)를 응답 전에 고치는데,
    카탈로그는 Hub의 요청 처리와 같은 루프 스레드에서만 다뤄야 상태가 섞이지 않기 때문이다. 잠긴
    파일을 다시 시도하며 기다리는 동안만 루프를 놓는다(`asyncio.sleep`).
    """
    router = APIRouter(prefix=LOCAL_LLMS_PATH, dependencies=[Depends(guard.require_session)])

    @router.post("")
    async def create_local_llm(body: LocalLLMSpec) -> LocalLLMFile:
        return store.create(body)

    @router.get("/{local_llm_id}")
    async def read_local_llm(local_llm_id: str) -> LocalLLMFile:
        return store.read(local_llm_id)

    @router.put("/{local_llm_id}")
    async def update_local_llm(local_llm_id: str, body: LocalLLMText) -> LocalLLMFile:
        return await store.update(local_llm_id, body.text, expected_text=body.expected_text)

    @router.delete("/{local_llm_id}", status_code=204)
    async def delete_local_llm(local_llm_id: str) -> Response:
        await store.delete(local_llm_id)
        return Response(status_code=204)

    return router


def install_agent(
    app: FastAPI,
    services: StudioServices,
    *,
    auth: SessionGuard,
    data_dir: Path | None = None,
) -> None:
    """에이전트 연동을 앱에 붙인다. 정적 파일(`/`) 마운트보다 먼저 호출한다.

    `create_app(..., extra_setup=lambda app: install_agent(app, services, auth=auth))`로 쓴다.
    Hub는 `app.state.agent_hub`에 두고 앱 lifespan이 끝날 때 닫는다. 기존 lifespan을 감싸므로
    `services.aclose()`보다 먼저 닫혀, 실행 중인 Run이 터미널이 사라지기 전에 정리된다.
    """
    data_dir = data_dir if data_dir is not None else services.data_dir
    providers = ProviderCatalog(
        data_dir / FILE_NAME,
        on_reload=KeyProtection(services.environments).update,
        state=services.state,
    )
    providers.ensure_default()
    # 첫 에이전트 요청 전에 사용자가 여는 터미널에도 키가 넘어가지 않게 지금 읽는다.
    providers.load()
    hub = AgentHub(
        services,
        data_dir=data_dir,
        authenticator=StudioAuthenticator(auth),
        providers=providers,
    )

    async def agent_providers() -> dict[str, Any]:
        return await providers.describe()

    app.add_api_route(
        PROVIDERS_PATH,
        agent_providers,
        methods=["GET"],
        dependencies=[Depends(auth.require_session)],
    )
    budget_reader = GatewayBudgetReader()

    @app.get(GATEWAY_BUDGET_PATH, dependencies=[Depends(auth.require_session)])
    async def agent_gateway_budget(response: Response) -> GatewayBudget | None:
        response.headers["Cache-Control"] = "no-store"
        return await budget_reader.get()

    store = LocalLLMStore(providers, sessions_dir=hub.sessions_dir)
    app.include_router(local_llm_router(store, auth))
    # 하위 앱도 요청마다 같은 검사를 하지만, 인증되지 않은 요청이 Runtime 생성을 일으키지 않게
    # 디스패처 앞에서 먼저 막는다.
    app.mount(MOUNT_PATH, auth.protect(AgentDispatcher(hub, follow=True)), name="agent")
    dev_hub = AgentHub(
        services,
        data_dir=data_dir,
        authenticator=StudioAuthenticator(auth),
        providers=providers,
        dev=True,
        terminal_inputs=hub.terminal_inputs,
    )
    app.mount("/dev-agent", auth.protect(AgentDispatcher(dev_hub, follow=True)), name="dev-agent")
    app.state.dev_hub = dev_hub

    @app.post("/api/studio/agent/worktree-target", dependencies=[Depends(auth.require_session)])
    async def worktree_target(body: WorktreeTarget) -> dict[str, str | bool | None]:
        selected = dev_hub if body.dev else hub
        target, fresh = await selected.worktree_target(
            STUDIO_PRINCIPAL, **body.model_dump(exclude={"dev"})
        )
        return {"target_id": target.id, "branch": target.branch, "fresh": fresh}

    @app.post("/api/studio/agent/worktree-session", dependencies=[Depends(auth.require_session)])
    async def worktree_session(body: WorktreeSession) -> dict[str, str]:
        selected = dev_hub if body.dev else hub
        session_id = await selected.continue_in_worktree(
            STUDIO_PRINCIPAL, **body.model_dump(exclude={"dev"})
        )
        return {"session_id": session_id}

    excel = ExcelService()
    excel_hub = ExcelHub(
        services,
        data_dir=data_dir,
        authenticator=StudioAuthenticator(auth),
        providers=providers,
        excel=excel,
    )
    app.include_router(excel_router(excel), dependencies=[Depends(auth.require_session)])
    app.mount("/excel-agent", auth.protect(AgentDispatcher(excel_hub)), name="excel-agent")
    app.state.excel_hub = excel_hub

    db = DbService(db_network, services.state)
    db_hub = DbHub(
        services,
        data_dir=data_dir,
        authenticator=StudioAuthenticator(auth),
        providers=providers,
        db=db,
    )
    app.include_router(db_router(db), dependencies=[Depends(auth.require_session)])
    app.mount("/db-agent", auth.protect(AgentDispatcher(db_hub)), name="db-agent")
    app.state.db_hub = db_hub
    mounts = {
        MOUNT_PATH: hub,
        "/dev-agent": dev_hub,
        "/excel-agent": excel_hub,
        "/db-agent": db_hub,
    }
    app.include_router(
        model_router(providers, services.state, mounts),
        dependencies=[Depends(auth.require_session)],
    )

    # Settings remain accessible before any provider or database is selected.
    try:
        active_network = network_settings()
    except NetworkConfigurationError:
        active_network = NetworkSettings()
    app.include_router(
        network_settings_router(
            default_settings_path(), NetworkSettings(), active_network, StudioAuthenticator(auth)
        ),
        dependencies=[Depends(auth.require_session)],
    )

    @app.exception_handler(InvalidInputError)
    @app.exception_handler(NetworkConfigurationError)
    async def invalid_network(request: Request, exc: Exception) -> Response:
        return error_response(422, "invalid_network", "프록시 주소와 인증서 경로를 확인하세요.")

    outer = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(current: FastAPI) -> AsyncIterator[None]:
        async with outer(current), AsyncExitStack() as cleanup:
            cleanup.push_async_callback(hub.aclose)
            cleanup.push_async_callback(dev_hub.aclose)
            cleanup.push_async_callback(excel.aclose)
            cleanup.push_async_callback(excel_hub.aclose)
            cleanup.push_async_callback(db.aclose)
            cleanup.push_async_callback(db_hub.aclose)
            yield

    app.router.lifespan_context = lifespan
    app.state.agent_hub = hub
