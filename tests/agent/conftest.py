"""에이전트 연동 테스트용 가짜 서비스와 HTTP 도우미.

프로젝트·상태·산출물은 실제 서비스를 쓰고, 프로세스를 띄우는 터미널·명령 실행·환경 탐지만 가짜로
바꾼다. 실제 터미널을 쓰는 검증은 `test_integration.py`에 있다.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable, Iterable, MutableMapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import httpx
import pytest
from agent_core import AgentService, LoopAgentRuntime, ToolContext
from agent_core.llm import LLMResponse
from agent_core.testing import MockLLMProvider
from agent_server.composition import ComposedService, WebToolProfile
from agent_server.settings import ServerSettings
from fastapi import FastAPI

from ssd_studio.agent import hub as hub_module
from ssd_studio.agent.hub import AgentHub
from ssd_studio.agent.mount import STUDIO_PRINCIPAL, install_agent
from ssd_studio.agent.scope import WorkspaceScope
from ssd_studio.api.auth import StudioAuth
from ssd_studio.app import create_app
from ssd_studio.errors import NotFoundError
from ssd_studio.models import (
    CommandResult,
    Environment,
    ExecResult,
    Project,
    ShellFamily,
    Terminal,
)
from ssd_studio.services import StudioServices
from ssd_studio.services.artifacts import ArtifactService
from ssd_studio.services.events import EventBus
from ssd_studio.services.projects import ProjectService, workspace_id_for
from ssd_studio.services.state import StateStore

PORT = 8765
ENVIRONMENTS: dict[str, tuple[Environment, ShellFamily]] = {
    "powershell": (
        Environment(id="powershell", kind="powershell", label="PowerShell", location="local"),
        "powershell",
    ),
    "wsl:Ubuntu": (
        Environment(id="wsl:Ubuntu", kind="wsl", label="Ubuntu (WSL)", location="wsl"),
        "posix",
    ),
    "ssh:lab": (
        Environment(
            id="ssh:lab", kind="ssh", label="lab1", location="remote", detail="root@10.0.0.5"
        ),
        "posix",
    ),
}


class FakeEnvironments:
    def __init__(self) -> None:
        self.detected = 0
        self.protected: tuple[str, ...] = ()

    def set_protected_env(self, names: Iterable[str]) -> None:
        self.protected = tuple(names)

    def detect(self, *, force: bool = False) -> None:
        self.detected += 1

    def list(self) -> list[Environment]:
        return [environment for environment, _ in ENVIRONMENTS.values()]

    def get(self, environment_id: str) -> Environment:
        if environment_id not in ENVIRONMENTS:
            raise NotFoundError(f"실행 환경을 찾을 수 없다: {environment_id}")
        return ENVIRONMENTS[environment_id][0]

    def shell_family(self, environment_id: str) -> ShellFamily:
        self.get(environment_id)
        return ENVIRONMENTS[environment_id][1]


RunCommand = Callable[[str, str, float], CommandResult]


class FakeTerminals:
    """`TerminalService` 중 Tool과 Context가 쓰는 부분. 시그니처는 실제 서비스와 같게 둔다."""

    def __init__(self) -> None:
        self._terminals: dict[str, Terminal] = {}
        self.output: dict[str, str] = {}
        self.commands: list[tuple[str, str, float]] = []
        self.inputs: list[tuple[str, str]] = []
        self.created: list[dict[str, Any]] = []
        self.on_run: RunCommand = lambda terminal_id, command, timeout: CommandResult(
            output=f"ran: {command}", exit_code=0
        )
        self.error: Exception | None = None

    def add(
        self,
        terminal_id: str,
        environment_id: str = "powershell",
        *,
        workspace_id: str | None,
        title: str | None = None,
        **changes: Any,
    ) -> Terminal:
        terminal = Terminal(
            id=terminal_id,
            title=title or terminal_id,
            environment=ENVIRONMENTS[environment_id][0],
            workspace_id=workspace_id,
            created_at=datetime(2026, 1, 1, tzinfo=UTC),
            **changes,
        )
        self._terminals[terminal_id] = terminal
        return terminal

    def list(self, workspace_id: str | None = None) -> list[Terminal]:
        return [
            terminal
            for terminal in self._terminals.values()
            if workspace_id is None or terminal.workspace_id == workspace_id
        ]

    def get(self, terminal_id: str) -> Terminal:
        if terminal_id not in self._terminals:
            raise NotFoundError(f"터미널을 찾을 수 없다: {terminal_id}", code="terminal_not_found")
        return self._terminals[terminal_id]

    def shell_family(self, terminal_id: str) -> ShellFamily:
        return ENVIRONMENTS[self.get(terminal_id).environment.id][1]

    def read_output(self, terminal_id: str, *, lines: int = 200) -> str:
        self.get(terminal_id)
        return self.output.get(terminal_id, "")

    async def create(
        self,
        environment_id: str,
        *,
        workspace_id: str | None = None,
        cwd: str | None = None,
        title: str | None = None,
        cols: int = 120,
        rows: int = 30,
    ) -> Terminal:
        if self.error is not None:
            raise self.error
        self.created.append({"environment_id": environment_id, "cwd": cwd, "title": title})
        return self.add(
            f"new{len(self.created)}",
            environment_id,
            workspace_id=workspace_id,
            title=title or ENVIRONMENTS[environment_id][0].label,
            cwd=cwd,
        )

    async def run_command(
        self,
        terminal_id: str,
        command: str,
        *,
        timeout: float = 120.0,  # noqa: ASYNC109
    ) -> CommandResult:
        self.get(terminal_id)
        if self.error is not None:
            raise self.error
        self.commands.append((terminal_id, command, timeout))
        return self.on_run(terminal_id, command, timeout)

    async def send_agent_input(self, terminal_id: str, text: str) -> None:
        self.get(terminal_id)
        if self.error is not None:
            raise self.error
        self.inputs.append((terminal_id, text))

    async def aclose(self) -> None:
        return None


class FakeExec:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.result = ExecResult(exit_code=0, stdout="out\n", stderr="", duration_ms=12)

    async def run(
        self,
        environment_id: str,
        command: str,
        *,
        cwd: str | None = None,
        timeout: float = 120.0,  # noqa: ASYNC109
    ) -> ExecResult:
        self.calls.append(
            {"environment_id": environment_id, "command": command, "cwd": cwd, "timeout": timeout}
        )
        return self.result

    async def aclose(self) -> None:
        return None


@dataclass
class World:
    """Workspace 하나가 등록된 SSD Studio."""

    data_dir: Path
    services: StudioServices
    project: Project
    workspace_id: str
    workspace_path: str
    terminals: FakeTerminals
    exec: FakeExec
    environments: FakeEnvironments
    scope: WorkspaceScope


@pytest.fixture
def world(tmp_path: Path) -> World:
    data_dir = tmp_path / "data"
    workspace = tmp_path / "proj"
    workspace.mkdir()
    state = StateStore(data_dir / "studio.json")
    events = EventBus()
    # git 없이 만들어 Workspace가 루트 하나로 고정되게 한다(git 프로세스도 띄우지 않는다).
    projects = ProjectService(state, events, git=None)
    project = projects.register(str(workspace))
    environments, terminals, exec_service = FakeEnvironments(), FakeTerminals(), FakeExec()
    artifacts = ArtifactService(
        state,
        events,
        projects,
        cast(Any, environments),
        cast(Any, exec_service),
        cast(Any, terminals),
    )
    services = StudioServices(
        data_dir=data_dir,
        state=state,
        events=events,
        projects=projects,
        environments=cast(Any, environments),
        exec=cast(Any, exec_service),
        artifacts=artifacts,
        terminals=cast(Any, terminals),
    )
    workspace_id = workspace_id_for(project.path)
    return World(
        data_dir=data_dir,
        services=services,
        project=project,
        workspace_id=workspace_id,
        workspace_path=project.path,
        terminals=terminals,
        exec=exec_service,
        environments=environments,
        scope=WorkspaceScope(services, project.id, workspace_id, project.path),
    )


@pytest.fixture
def tool_ctx() -> ToolContext:
    return ToolContext(
        run_id="run", session_id="session", call_id="call", principal=STUDIO_PRINCIPAL
    )


class RecordingChannel:
    """승인 요청을 기록하고 정해 둔 답을 돌려주는 승인 채널."""

    def __init__(self, answer: bool) -> None:
        self.answer = answer
        self.requests: list[tuple[str, dict[str, Any]]] = []

    async def request(self, tool_name: str, details: str) -> bool:
        self.requests.append((tool_name, json.loads(details)))
        return self.answer


# --- LLM 없는 Runtime ---


@dataclass
class FakeBuilds:
    """`build_agent_service` 자리에 끼우는 조립 함수와 그 기록."""

    script: Callable[[], list[LLMResponse]] = lambda: []
    delay: float = 0.0
    llms: list[MockLLMProvider] = field(default_factory=list)
    settings: list[ServerSettings] = field(default_factory=list)
    closed: list[int] = field(default_factory=list)

    def __call__(
        self, settings: ServerSettings, *, profile: WebToolProfile, sessions: Any
    ) -> ComposedService:
        index = len(self.llms)
        llm = MockLLMProvider(self.script(), delay=self.delay)
        self.llms.append(llm)
        self.settings.append(settings)
        limits = settings.run_limits()
        runtime = LoopAgentRuntime(
            llm=llm,
            tools=profile.tools,
            tool_policy=profile.tool_policy,
            context_providers=profile.context_providers,
            system_prompt=settings.system_prompt or "",
            limits=limits,
        )

        async def aclose() -> None:
            self.closed.append(index)

        service = AgentService(runtime=runtime, sessions=sessions, limits=limits)
        return ComposedService(service=service, limits=limits, aclose=aclose)


@pytest.fixture
def builds(monkeypatch: pytest.MonkeyPatch) -> FakeBuilds:
    fake = FakeBuilds()
    monkeypatch.setattr(hub_module, "build_agent_service", fake)
    return fake


# --- 앱과 HTTP ---

PROVIDERS_YAML = """\
providers:
  - id: mock
    kind: openai
    label: Mock
    base_url: http://127.0.0.1:9/v1
    model: mock-model
    no_api_key: true
  - id: nokey
    kind: openai
    base_url: http://127.0.0.1:9/v1
    model: m
    api_key_env: SSD_STUDIO_TEST_MISSING_KEY
"""


@dataclass
class Studio:
    """실제 앱 팩토리와 인증으로 조립한 SSD Studio 앱."""

    app: FastAPI
    auth: StudioAuth
    hub: AgentHub
    world: World
    cookie: str = ""

    @property
    def base(self) -> str:
        return f"/agent/{self.world.workspace_id}/mock"

    def client(self, *, login: bool = True) -> httpx.AsyncClient:
        headers = {"cookie": self.cookie} if login else {}
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app),
            base_url=f"http://127.0.0.1:{PORT}",
            headers=headers,
        )

    def stream(self, path: str, body: dict[str, Any]) -> StreamingCall:
        return StreamingCall(self.app, path, body, self.cookie)


@asynccontextmanager
async def running_studio(
    world: World, providers_yaml: str = PROVIDERS_YAML
) -> AsyncIterator[Studio]:
    """앱을 조립해 lifespan을 열고 로그인까지 마친다. 블록을 나가면 서버 종료와 같다."""
    world.data_dir.mkdir(parents=True, exist_ok=True)
    (world.data_dir / "providers.yaml").write_text(providers_yaml, encoding="utf-8")
    auth = StudioAuth(port=PORT)
    # 앱 팩토리에 붙이는 방식 그대로다(`__main__`이 같은 줄을 쓴다).
    app = create_app(
        world.services,
        auth=auth,
        frontend_dist=None,
        extra_setup=lambda app: install_agent(app, world.services, auth=auth),
    )
    studio = Studio(app=app, auth=auth, hub=app.state.agent_hub, world=world)
    async with app.router.lifespan_context(app):
        async with studio.client(login=False) as client:
            response = await client.get(auth.bootstrap_path)
            assert response.status_code == 303
            studio.cookie = f"{auth.cookie_name}={response.cookies[auth.cookie_name]}"
        yield studio


@pytest.fixture
async def studio(world: World, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Studio]:
    monkeypatch.delenv("SSD_STUDIO_TEST_MISSING_KEY", raising=False)
    async with running_studio(world) as running:
        yield running


class StreamingCall:
    """ASGI 앱을 직접 호출해 응답 청크를 도착하는 대로 받고, 원할 때 연결을 끊는다.

    httpx의 ASGI transport는 응답 본문을 모두 모은 뒤 돌려주므로 SSE 검증에는 쓸 수 없다.
    """

    def __init__(self, app: FastAPI, path: str, body: dict[str, Any], cookie: str) -> None:
        self._app = app
        self._body = json.dumps(body).encode()
        self._body_sent = False
        self._disconnect = asyncio.Event()
        self._arrived = asyncio.Event()
        self.status: int | None = None
        self.chunks: list[bytes] = []
        self.scope: dict[str, Any] = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.3"},
            "http_version": "1.1",
            "method": "POST",
            "scheme": "http",
            "path": path,
            "raw_path": path.encode(),
            "query_string": b"",
            "root_path": "",
            "headers": [
                (b"host", f"127.0.0.1:{PORT}".encode()),
                (b"content-type", b"application/json"),
                (b"content-length", str(len(self._body)).encode()),
                (b"cookie", cookie.encode()),
            ],
            "client": ("127.0.0.1", 50000),
            "server": ("127.0.0.1", PORT),
        }

    @property
    def text(self) -> str:
        return b"".join(self.chunks).decode()

    @property
    def events(self) -> list[dict[str, Any]]:
        return parse_sse(self.text)

    def start(self) -> asyncio.Task[None]:
        return asyncio.create_task(self._app(self.scope, self._receive, self._send))

    def disconnect(self) -> None:
        self._disconnect.set()

    async def wait_for(self, needle: str, limit: float = 10.0) -> None:
        async with asyncio.timeout(limit):
            while needle not in self.text:
                self._arrived.clear()
                await self._arrived.wait()

    async def _receive(self) -> dict[str, Any]:
        if not self._body_sent:
            self._body_sent = True
            return {"type": "http.request", "body": self._body, "more_body": False}
        await self._disconnect.wait()
        return {"type": "http.disconnect"}

    async def _send(self, message: MutableMapping[str, Any]) -> None:
        if message["type"] == "http.response.start":
            self.status = message["status"]
        elif message["type"] == "http.response.body":
            self.chunks.append(message.get("body", b""))
            self._arrived.set()


def parse_sse(text: str) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for frame in text.split("\n\n"):
        data = [line[5:].strip() for line in frame.splitlines() if line.startswith("data:")]
        if data:
            events.append(json.loads("\n".join(data)))
    return events
