"""터미널 REST/WebSocket 라우터를 Starlette TestClient와 실제 셸로 확인한다."""

from __future__ import annotations

import json
import time
from collections.abc import AsyncIterator, Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeoutError
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass
from functools import partial
from typing import TYPE_CHECKING, Any, cast
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient, WebSocketTestSession
from starlette.websockets import WebSocketDisconnect

from ssd_studio.api.errors import install_error_handlers
from ssd_studio.api.terminals import MAX_WS_MESSAGE_CHARS, create_terminal_router
from ssd_studio.errors import NotFoundError
from ssd_studio.models import CommandResult, Environment, LaunchSpec
from ssd_studio.services.disks import DiskService
from ssd_studio.services.events import EventBus
from ssd_studio.terminal import TerminalService
from ssd_studio.terminal.pty import PtyBackend
from ssd_studio.terminal.screen import strip_ansi

if TYPE_CHECKING:
    from conftest import ShellCase

PREFIX = "/api/studio"


@dataclass
class Api:
    client: TestClient
    service: TerminalService
    shell: ShellCase

    def create(self, **body: Any) -> dict[str, Any]:
        payload = {"environment_id": self.shell.environment.id, **body}
        response = self.client.post(f"{PREFIX}/terminals", json=payload)
        assert response.status_code == 200, response.text
        return response.json()

    def listed(self) -> list[dict[str, Any]]:
        return self.client.get(f"{PREFIX}/terminals").json()

    def run_command(self, terminal_id: str, command: str) -> Future[CommandResult]:
        """앱의 이벤트 루프에서 에이전트 명령을 실행한다."""
        portal = self.client.portal
        assert portal is not None
        return portal.start_task_soon(
            partial(self.service.run_command, terminal_id, command, timeout=100)
        )


@pytest.fixture
def api(any_shell: ShellCase, tracking_backend: PtyBackend) -> Iterator[Api]:
    def resolve(environment_id: str, cwd: str | None) -> tuple[Environment, LaunchSpec]:
        if environment_id != any_shell.environment.id:
            raise NotFoundError("환경을 찾을 수 없다", code="environment_not_found")
        return any_shell.environment, any_shell.spec

    service = TerminalService(resolve, backend=tracking_backend)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        try:
            yield
        finally:
            await service.aclose()

    app = FastAPI(lifespan=lifespan)
    install_error_handlers(app)
    # 디스크 목록은 쓰지 않는다(지정 API의 목록 버전 검사는 tests/test_disks.py).
    disks = DiskService(cast(Any, None), cast(Any, None), service, EventBus())
    app.include_router(create_terminal_router(service, disks), prefix=PREFIX)
    # with로 써야 요청과 웹소켓이 같은 이벤트 루프를 쓴다(세션은 만든 루프에 묶인다).
    with TestClient(app) as client:
        yield Api(client, service, any_shell)


class Reader:
    """WebSocket 수신에 시한을 두고 받은 메시지를 종류별로 모은다.

    TestClient의 receive에는 시한이 없어, 기대한 메시지가 오지 않으면 테스트가 멈춘다.
    """

    def __init__(self, socket: WebSocketTestSession) -> None:
        self.socket = socket
        self.kinds: list[str] = []
        self.output = ""
        self.states: list[dict[str, Any]] = []
        self.others: list[dict[str, Any]] = []
        self.close_code: int | None = None
        self._pool = ThreadPoolExecutor(max_workers=1)
        self._pending: Future[Any] | None = None

    @property
    def text(self) -> str:
        return strip_ansi(self.output)

    def send(self, **message: Any) -> None:
        self.socket.send_json(message)

    def pump(self, timeout: float) -> bool:
        """메시지 하나를 받는다. 서버가 연결을 닫았으면 False."""
        if self._pending is None:
            self._pending = self._pool.submit(self.socket.receive_json)
        try:
            message = self._pending.result(timeout)
        except FutureTimeoutError:
            raise AssertionError(
                f"기다리던 메시지가 오지 않았다. 상태: {self.states[-1:]}, "
                f"출력 끝: {self.text[-400:]!r}"
            ) from None
        except WebSocketDisconnect as closed:
            self._pending = None
            self.close_code = closed.code
            return False
        self._pending = None
        self.kinds.append(message["type"])
        if message["type"] == "output":
            self.output += message["data"]
        elif message["type"] == "state":
            self.states.append(message["terminal"])
        else:
            self.others.append(message)
        return True

    def until(self, done: Callable[[], bool], timeout: float = 60.0) -> None:
        deadline = time.monotonic() + timeout
        while not done():
            alive = self.pump(max(0.01, deadline - time.monotonic()))
            assert alive, f"서버가 연결을 닫았다(코드 {self.close_code})"

    def until_closed(self, timeout: float = 30.0) -> int | None:
        deadline = time.monotonic() + timeout
        while self.pump(max(0.01, deadline - time.monotonic())):
            pass
        return self.close_code

    def shutdown(self) -> None:
        self._pool.shutdown(wait=False)


@contextmanager
def connect(api: Api, terminal_id: str) -> Iterator[Reader]:
    with api.client.websocket_connect(f"{PREFIX}/terminals/{terminal_id}/ws") as socket:
        reader = Reader(socket)
        try:
            yield reader
        finally:
            reader.shutdown()


def error_code(response: Any) -> tuple[int, str]:
    return response.status_code, response.json()["error"]["code"]


# ---- REST ----


def test_rest_lifecycle(api: Api) -> None:
    client, shell = api.client, api.shell
    assert api.listed() == []

    created = api.create(workspace_id="ws1", title=" Build ", cols=100, rows=25)
    terminal_id = created["id"]
    assert created["title"] == "Build" and created["workspace_id"] == "ws1"
    assert (created["status"], created["controller"]) == ("running", "none")
    assert created["environment"]["id"] == shell.environment.id
    assert [t["id"] for t in api.listed()] == [terminal_id]
    assert client.get(f"{PREFIX}/terminals", params={"workspace_id": "ws1"}).json() == api.listed()
    assert client.get(f"{PREFIX}/terminals", params={"workspace_id": "other"}).json() == []

    result = api.run_command(terminal_id, shell.say("rest_", "out")).result(120)
    assert (result.output, result.exit_code) == ("rest_out", 0)
    output = client.get(f"{PREFIX}/terminals/{terminal_id}/output", params={"lines": 50})
    assert output.status_code == 200 and "rest_out" in output.json()["text"]
    assert "\x1b" not in output.json()["text"]
    last = client.get(f"{PREFIX}/terminals/{terminal_id}/output", params={"lines": 1})
    assert "\n" not in last.json()["text"]

    renamed = client.patch(f"{PREFIX}/terminals/{terminal_id}", json={"title": "Logs"})
    assert renamed.status_code == 200 and renamed.json()["title"] == "Logs"
    # 본문 없이 호출하면 interrupt=true다.
    taken = client.post(f"{PREFIX}/terminals/{terminal_id}/takeover")
    assert taken.status_code == 200 and taken.json()["controller"] == "user"
    quiet = client.post(f"{PREFIX}/terminals/{terminal_id}/takeover", json={"interrupt": False})
    assert quiet.status_code == 200

    closed = client.delete(f"{PREFIX}/terminals/{terminal_id}")
    assert closed.status_code == 204 and closed.content == b""
    assert api.listed() == []
    for response in (
        client.delete(f"{PREFIX}/terminals/{terminal_id}"),
        client.patch(f"{PREFIX}/terminals/{terminal_id}", json={"title": "x"}),
        client.post(f"{PREFIX}/terminals/{terminal_id}/takeover"),
        client.get(f"{PREFIX}/terminals/{terminal_id}/output"),
    ):
        assert error_code(response) == (404, "terminal_not_found")


def test_rest_checks_connection_version_before_spawn(
    api: Api, tracking_backend: PtyBackend, monkeypatch: pytest.MonkeyPatch
) -> None:
    host = Environment(
        id="ssh:lab", kind="ssh", label="Lab", location="remote", connection_version="current"
    )

    async def resolve_user(
        environment_id: str, cwd: str | None, openssh: bool
    ) -> tuple[Environment, LaunchSpec]:
        assert environment_id == host.id
        return host, api.shell.spec

    monkeypatch.setattr(api.service, "_resolve_user_launch", resolve_user)
    spawn = Mock(wraps=tracking_backend.spawn)
    monkeypatch.setattr(tracking_backend, "spawn", spawn)
    response = api.client.post(
        f"{PREFIX}/terminals",
        json={"environment_id": host.id, "connection_version": "previous"},
    )
    assert error_code(response) == (409, "environment_changed")
    spawn.assert_not_called()
    assert api.listed() == []

    created = api.create(environment_id=host.id, connection_version=host.connection_version)
    assert created["environment"]["connection_version"] == host.connection_version
    spawn.assert_called_once()


def test_disk_query_socket_rejects_stale_host_before_spawn(
    api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    host = Environment(
        id="ssh:lab", kind="ssh", label="Lab", location="remote", connection_version="current"
    )
    environments = Mock()
    environments.shell_family.return_value = "posix"
    environments.ssh_disk_query_launch.return_value = (host, api.shell.spec)
    backend = Mock()
    monkeypatch.setattr("ssd_studio.services.disks.default_backend", backend)
    disks = DiskService(environments, Mock(), api.service, EventBus())
    app = FastAPI()
    app.include_router(create_terminal_router(api.service, disks), prefix=PREFIX)
    url = f"{PREFIX}/environments/ssh%3Alab/disks/ssh/ws?connection_version=previous"
    with TestClient(app) as client, client.websocket_connect(url) as socket:
        with pytest.raises(WebSocketDisconnect) as closed:
            socket.receive_json()
        assert closed.value.code == 1000
    environments.ssh_disk_query_launch.assert_called_once()
    backend.assert_not_called()


def test_rest_rejects_invalid_requests(api: Api) -> None:
    client = api.client
    environment_id = api.shell.environment.id
    terminal_id = api.create()["id"]
    one = f"{PREFIX}/terminals/{terminal_id}"

    for body in (
        {},
        {"environment_id": environment_id, "shell": "bash"},  # 모르는 필드
        {"environment_id": environment_id, "cols": 1},
        {"environment_id": environment_id, "rows": 0},
        {"environment_id": environment_id, "cols": 100_000},
        {"environment_id": environment_id, "title": ""},
    ):
        assert error_code(client.post(f"{PREFIX}/terminals", json=body)) == (422, "invalid_request")
    missing = client.post(f"{PREFIX}/terminals", json={"environment_id": "missing"})
    assert error_code(missing) == (404, "environment_not_found")

    assert error_code(client.patch(one, json={"title": ""})) == (422, "invalid_request")
    assert error_code(client.patch(one, json={"title": "x", "extra": 1})) == (
        422,
        "invalid_request",
    )
    assert error_code(client.patch(one, json={"title": "   "})) == (422, "empty_title")
    assert error_code(client.get(f"{one}/output", params={"lines": 0})) == (422, "invalid_request")
    assert error_code(client.get(f"{one}/output", params={"lines": 5001})) == (
        422,
        "invalid_request",
    )
    bad_takeover = client.post(f"{one}/takeover", json={"interrupt": True, "force": True})
    assert error_code(bad_takeover) == (422, "invalid_request")

    # 거부된 요청은 아무것도 만들거나 바꾸지 않는다.
    assert [(t["id"], t["title"]) for t in api.listed()] == [
        (terminal_id, api.shell.environment.label)
    ]


# ---- WebSocket ----


def test_ws_unknown_terminal_closes_with_4404(api: Api) -> None:
    with (
        api.client.websocket_connect(f"{PREFIX}/terminals/nope/ws") as socket,
        pytest.raises(WebSocketDisconnect) as closed,
    ):
        socket.receive_json()
    assert closed.value.code == 4404


def test_ws_never_writes_stale_ssh_password_to_shell(api: Api) -> None:
    with connect(api, api.create()["id"]) as reader:
        reader.send(type="ssh_password", attempt=1, data="stale secret")
        reader.until(lambda: bool(reader.others))
        assert reader.others == [{"type": "input_rejected", "reason": "ssh_password_expired"}]
        assert "stale secret" not in reader.text


def test_ws_input_output_round_trip_and_replay(api: Api) -> None:
    shell = api.shell
    terminal_id = api.create()["id"]
    with connect(api, terminal_id) as reader:
        reader.until(lambda: bool(reader.states))
        assert reader.kinds[0] == "state"  # 첫 메시지는 현재 상태
        assert reader.states[0]["id"] == terminal_id and reader.states[0]["controller"] == "none"

        reader.send(type="input", data=shell.say("ws_", "echo") + "\r")
        reader.until(lambda: "ws_echo" in reader.text)
        reader.send(type="input", data=shell.say("한글_", "웹소켓") + "\r")
        reader.until(lambda: "한글_웹소켓" in reader.text)
        reader.until(lambda: reader.states[-1]["controller"] == "user")
        assert reader.others == []

        # 두 번째 접속: 상태, 스크롤백 재생, 이후 실시간 출력. 두 접속 모두 같은 출력을 받는다.
        with connect(api, terminal_id) as late:
            late.until(lambda: "한글_웹소켓" in late.text)
            assert late.kinds[:2] == ["state", "output"]
            assert late.states[0]["controller"] == "user"
            late.send(type="input", data=shell.say("second_", "client") + "\r")
            late.until(lambda: "second_client" in late.text)
            reader.until(lambda: "second_client" in reader.text)

    # 접속이 끊겨도 터미널은 남는다.
    output = api.client.get(f"{PREFIX}/terminals/{terminal_id}/output").json()["text"]
    assert "ws_echo" in output and "second_client" in output
    assert api.listed()[0]["status"] == "running"


def test_ws_resize_reaches_the_shell(api: Api) -> None:
    terminal_id = api.create()["id"]
    with connect(api, terminal_id) as reader:
        reader.until(lambda: bool(reader.states))
        reader.send(type="resize", cols=97, rows=33)
        seen = ""
        for _ in range(5):  # 크기 변경이 자식에게 전달되는 데 시간이 걸릴 수 있다
            seen = api.run_command(terminal_id, api.shell.columns).result(120).output.strip()
            if seen == "97":
                break
        assert seen == "97"


def test_ws_input_is_rejected_while_agent_controls_and_takeover_restores_it(api: Api) -> None:
    shell = api.shell
    terminal_id = api.create()["id"]
    with connect(api, terminal_id) as reader:
        reader.until(lambda: bool(reader.states))
        running = api.run_command(terminal_id, shell.sleep)
        reader.until(lambda: reader.states[-1]["controller"] == "agent")
        assert reader.states[-1]["agent_command"] == shell.sleep
        reader.until(lambda: "__SDS_S_" in reader.text)
        time.sleep(1.0)  # 오래 도는 프로그램이 떠서 Ctrl-C를 받을 수 있을 때까지

        reader.send(type="input", data="x")
        reader.until(lambda: bool(reader.others))
        assert reader.others == [{"type": "input_rejected", "reason": "agent_in_control"}]
        reader.send(type="resize", cols=100, rows=30)  # 크기 변경은 거부하지 않는다

        taken = api.client.post(f"{PREFIX}/terminals/{terminal_id}/takeover")
        assert taken.status_code == 200 and taken.json()["controller"] == "user"
        result = running.result(30)
        assert result.interrupted and result.exit_code is None
        reader.until(lambda: reader.states[-1]["controller"] == "user")
        assert reader.states[-1]["agent_command"] is None

        time.sleep(1.0)  # Ctrl-C 직후의 입력은 셸이 버린다
        reader.send(type="input", data=shell.say("user_", "back") + "\r")
        reader.until(lambda: "user_back" in reader.text)
        assert len(reader.others) == 1


def test_ws_reports_exit_and_rejects_input_afterwards(api: Api) -> None:
    terminal_id = api.create()["id"]
    with connect(api, terminal_id) as reader:
        reader.until(lambda: bool(reader.states))
        reader.send(type="input", data="exit 3\r")
        reader.until(lambda: reader.states[-1]["status"] == "exited")
        assert reader.states[-1]["exit_code"] == 3

        reader.send(type="input", data="x")
        reader.until(lambda: bool(reader.others))
        assert reader.others == [{"type": "input_rejected", "reason": "terminal_exited"}]
        reader.send(type="resize", cols=90, rows=20)  # 끝난 터미널의 크기 변경은 조용히 무시

    # 끝난 터미널도 닫기 전까지 남아 있고 다시 접속해 출력을 볼 수 있다.
    assert [(t["status"], t["exit_code"]) for t in api.listed()] == [("exited", 3)]
    with connect(api, terminal_id) as late:
        late.until(lambda: "output" in late.kinds)
        assert late.states[0]["status"] == "exited"
    assert api.client.delete(f"{PREFIX}/terminals/{terminal_id}").status_code == 204


def test_ws_closes_when_the_terminal_is_deleted(api: Api) -> None:
    terminal_id = api.create()["id"]
    with connect(api, terminal_id) as reader:
        reader.until(lambda: bool(reader.states))
        assert api.client.delete(f"{PREFIX}/terminals/{terminal_id}").status_code == 204
        assert reader.until_closed() == 1000


@pytest.mark.parametrize(
    ("frame", "code"),
    [
        pytest.param({"text": "not json"}, 4400, id="not-json"),
        pytest.param({"text": '{"type":"bogus"}'}, 4400, id="unknown-type"),
        pytest.param({"text": '{"type":"input"}'}, 4400, id="missing-field"),
        pytest.param({"text": '{"type":"input","data":"x","extra":1}'}, 4400, id="extra-field"),
        pytest.param({"text": '{"type":"resize","cols":0,"rows":10}'}, 4400, id="bad-size"),
        pytest.param({"bytes": b"\x00\x01"}, 4400, id="binary"),
        pytest.param(
            {"text": json.dumps({"type": "input", "data": "x" * (MAX_WS_MESSAGE_CHARS + 1)})},
            1009,
            id="too-big",
        ),
    ],
)
def test_ws_bad_frames_close_only_the_connection(
    api: Api, frame: dict[str, Any], code: int
) -> None:
    terminal_id = api.create()["id"]
    with connect(api, terminal_id) as reader:
        reader.socket.send({"type": "websocket.receive", **frame})
        assert reader.until_closed() == code
    assert [(t["id"], t["status"]) for t in api.listed()] == [(terminal_id, "running")]
