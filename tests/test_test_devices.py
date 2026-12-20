"""실행 환경 역할과 터미널별 테스트 SSD 지정 (docs 7): 저장, REST, 수명, 권한 검사.

터미널은 가짜 PTY로 띄운다(셸을 실행하지 않는다). 장치 이름은 문자열로만 다룬다.
"""

from __future__ import annotations

import json
import queue
import threading
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from ssd_studio.errors import StudioError
from ssd_studio.models import LaunchSpec
from ssd_studio.services import StudioServices
from ssd_studio.services.state import StateStore
from ssd_studio.terminal import service as terminal_service_module
from ssd_studio.terminal.pty import PtyProcess, WriteGate

from .conftest import TEST_PORT, Studio

API = "/api/studio"
ORIGIN = f"http://127.0.0.1:{TEST_PORT}"


class FakeProc:
    """아무것도 실행하지 않는 PTY. `exit()`하면 read가 끝나 세션이 `exited`가 된다."""

    def __init__(self) -> None:
        self._chunks: queue.Queue[bytes] = queue.Queue()
        self.closed = threading.Event()

    @property
    def pid(self) -> int | None:
        return None

    def read(self) -> bytes:
        return self._chunks.get()

    def write(self, data: bytes, gate: WriteGate | None = None) -> int:
        return len(data)

    def resize(self, cols: int, rows: int) -> None:
        pass

    def wait(self, timeout: float | None = None) -> int | None:
        return 0

    def close(self) -> None:
        if not self.closed.is_set():
            self.closed.set()
            self._chunks.put(b"")

    def exit(self) -> None:
        self._chunks.put(b"")


class FakeBackend:
    def __init__(self) -> None:
        self.procs: list[FakeProc] = []

    def spawn(self, spec: LaunchSpec, cols: int, rows: int) -> PtyProcess:
        proc = FakeProc()
        self.procs.append(proc)
        return proc


@pytest.fixture
def backend(monkeypatch: pytest.MonkeyPatch) -> FakeBackend:
    fake = FakeBackend()
    monkeypatch.setattr(terminal_service_module, "default_backend", lambda: fake)
    return fake


@pytest.fixture
def studio(make_studio: Callable[..., Studio], backend: FakeBackend) -> Studio:
    return make_studio()


@pytest.fixture
def local_env(studio: Studio) -> str:
    local = [e.id for e in studio.services.environments.list() if e.kind != "ssh"]
    if not local:
        pytest.skip("로컬 실행 환경이 없다")
    return local[0]


@pytest.fixture
def published(studio: Studio) -> Iterator[list[dict[str, Any]]]:
    """이벤트 버스에 올라온 이벤트(구독하지 않고 publish를 가로챈다)."""
    events: list[dict[str, Any]] = []
    bus = studio.services.events
    original = bus.publish

    def record(event: dict[str, Any]) -> None:
        events.append(event)
        original(event)

    bus.publish = record  # type: ignore[method-assign]
    yield events
    bus.publish = original  # type: ignore[method-assign]


def _put(studio: Studio, path: str, body: object, **headers: str) -> Any:
    return studio.client.put(f"{API}{path}", json=body, headers={"origin": ORIGIN, **headers})


def _role(studio: Studio, env_id: str, role: str) -> Any:
    return _put(studio, f"/environments/{env_id}/role", {"role": role})


def _open(studio: Studio, env_id: str) -> dict[str, Any]:
    response = studio.client.post(
        f"{API}/terminals", json={"environment_id": env_id}, headers={"origin": ORIGIN}
    )
    assert response.status_code == 200, response.text
    return response.json()


def _devices(
    studio: Studio,
    terminal_id: str,
    devices: list[str],
    *,
    version: int | None = None,
    headers: dict[str, str] | None = None,
) -> Any:
    """지정 PUT. `version`을 주지 않으면 서비스의 지금 버전을 보낸다(화면이 최신일 때)."""
    if version is None:
        try:
            version = studio.services.terminals.test_devices(terminal_id)[1]
        except StudioError:
            version = 0
    body = {"devices": devices, "version": version}
    return _put(studio, f"/terminals/{terminal_id}/test-devices", body, **(headers or {}))


def _env(studio: Studio, env_id: str) -> dict[str, Any]:
    listed = studio.client.get(f"{API}/environments").json()
    return next(e for e in listed if e["id"] == env_id)


# --- 역할 저장 ---


def test_local_environment_role_defaults_to_dev_and_persists(studio: Studio, local_env: str):
    assert _env(studio, local_env)["role"] == "dev"
    response = _role(studio, local_env, "test")
    assert response.status_code == 200, response.text
    assert response.json()["role"] == "test"
    assert _env(studio, local_env)["role"] == "test"

    path = studio.services.state.path
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["environment_roles"] == {local_env: "test"}
    assert StateStore(path).snapshot().environment_roles == {local_env: "test"}

    # dev는 기본값이라 저장 항목을 지운다.
    assert _role(studio, local_env, "dev").json()["role"] == "dev"
    assert json.loads(path.read_text(encoding="utf-8"))["environment_roles"] == {}


def test_role_request_is_validated(studio: Studio, local_env: str) -> None:
    assert _role(studio, "nope", "test").status_code == 404
    assert _role(studio, local_env, "qemu").status_code == 422
    response = _put(studio, f"/environments/{local_env}/role", {"role": "test", "x": 1})
    assert response.status_code == 422
    assert _env(studio, local_env)["role"] == "dev"


def test_ssh_host_role_is_saved_with_the_host(studio: Studio) -> None:
    body = {"name": "bench", "host": "10.0.0.9", "role": "test"}
    created = studio.client.post(f"{API}/ssh-hosts", json=body, headers={"origin": ORIGIN})
    assert created.status_code == 200, created.text
    host = created.json()
    assert host["role"] == "test"
    assert _env(studio, f"ssh:{host['id']}")["role"] == "test"

    # 수정 폼이 role을 빼고 보내면 기본값 dev다.
    updated = _put(studio, f"/ssh-hosts/{host['id']}", {"name": "bench", "host": "10.0.0.9"})
    assert updated.json()["role"] == "dev"
    # 환경 역할 API로 SSH 호스트의 역할도 바꿀 수 있다.
    assert _role(studio, f"ssh:{host['id']}", "test").json()["role"] == "test"
    hosts = studio.client.get(f"{API}/ssh-hosts").json()
    assert hosts[0]["role"] == "test"
    assert _role(studio, "ssh:missing", "test").status_code == 404


def test_stored_hosts_without_role_read_as_dev_and_bad_roles_are_dropped(tmp_path: Path):
    path = tmp_path / "studio.json"
    path.write_text(
        json.dumps(
            {
                "ssh_hosts": [{"id": "a", "name": "old", "host": "h"}],
                "environment_roles": {
                    "powershell": "test",
                    "wsl:Ubuntu": "qemu",
                    "ssh:a": "test",
                    "cmd": "dev",
                },
            }
        ),
        encoding="utf-8",
    )
    state = StateStore(path).snapshot()
    assert state.ssh_hosts[0].role == "dev"
    # 잘못된 값과 SSH 키는 버린다(SSH 역할은 호스트 항목에만 둔다).
    assert state.environment_roles == {"powershell": "test", "cmd": "dev"}
    assert list(tmp_path.glob("studio.json.invalid-*"))


# --- 테스트 SSD 지정 ---


def test_designation_requires_a_test_environment(studio: Studio, local_env: str) -> None:
    terminal = _open(studio, local_env)
    assert terminal["environment"]["role"] == "dev"
    assert terminal["test_devices"] == []
    response = _devices(studio, terminal["id"], ["/dev/sdb"])
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "environment_not_test"


def test_designation_is_cleaned_and_versioned(studio: Studio, local_env: str) -> None:
    _role(studio, local_env, "test")
    terminal = _open(studio, local_env)
    assert terminal["environment"]["role"] == "test"
    terminals = studio.services.terminals
    assert terminals.test_devices(terminal["id"]) == ((), 0)

    response = _devices(studio, terminal["id"], [" /dev/nvme1n1 ", "disk:2", "/dev/nvme1n1"])
    assert response.status_code == 200, response.text
    assert response.json()["test_devices"] == ["/dev/nvme1n1", "disk:2"]
    assert terminals.test_devices(terminal["id"]) == (("/dev/nvme1n1", "disk:2"), 1)
    listed = studio.client.get(f"{API}/terminals").json()
    assert listed[0]["test_devices"] == ["/dev/nvme1n1", "disk:2"]

    assert _devices(studio, terminal["id"], []).json()["test_devices"] == []
    assert terminals.test_devices(terminal["id"]) == ((), 2)


@pytest.mark.parametrize(
    ("devices", "code"),
    [
        ([""], "invalid_test_device"),
        (["  "], "invalid_test_device"),
        (["/dev/s\ndb"], "invalid_test_device"),
        (["/dev/sd\x1bb"], "invalid_test_device"),
        (["x" * 257], "invalid_test_device"),
        ([f"/dev/sd{i}" for i in range(33)], "too_many_test_devices"),
    ],
)
def test_bad_designations_are_rejected(
    studio: Studio, local_env: str, devices: list[str], code: str
) -> None:
    _role(studio, local_env, "test")
    terminal = _open(studio, local_env)
    _devices(studio, terminal["id"], ["/dev/sdb"])
    response = _devices(studio, terminal["id"], devices)
    assert response.status_code == 422
    assert response.json()["error"]["code"] == code
    assert studio.services.terminals.test_devices(terminal["id"]) == (("/dev/sdb",), 1)


def test_designation_body_and_terminal_are_validated(studio: Studio, local_env: str) -> None:
    _role(studio, local_env, "test")
    terminal = _open(studio, local_env)
    assert _devices(studio, "missing", ["/dev/sdb"]).status_code == 404
    path = f"/terminals/{terminal['id']}/test-devices"
    assert _put(studio, path, {"devices": "/dev/sdb", "version": 0}).status_code == 422
    assert _put(studio, path, {"devices": [], "version": 0, "by": "agent"}).status_code == 422
    # 기대 버전은 반드시 보낸다(오래된 화면이 서버가 지운 지정을 되살리지 않게).
    assert _put(studio, path, {"devices": ["/dev/sdb"]}).status_code == 422
    assert studio.services.terminals.test_devices(terminal["id"]) == ((), 0)


def test_designation_with_a_stale_version_is_refused(studio: Studio, local_env: str) -> None:
    """화면이 본 뒤 서버가 지정을 지웠으면(컨테이너 진입 등) 그 화면의 PUT은 409다."""
    _role(studio, local_env, "test")
    terminal = _open(studio, local_env)
    assert terminal["test_devices_version"] == 0
    seen = _devices(studio, terminal["id"], ["/dev/sdb"]).json()
    assert seen["test_devices_version"] == 1
    assert studio.services.terminals.clear_test_devices(terminal["id"], "container_hop")

    stale = seen["test_devices_version"]
    response = _devices(studio, terminal["id"], ["/dev/sdb", "/dev/sdc"], version=stale)
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "test_devices_changed"
    assert studio.services.terminals.test_devices(terminal["id"]) == ((), 2)

    listed = studio.client.get(f"{API}/terminals").json()
    assert listed[0]["test_devices_version"] == 2
    response = _devices(studio, terminal["id"], ["/dev/sdc"], version=2)
    assert response.status_code == 200
    assert response.json()["test_devices_version"] == 3


def test_designation_needs_the_session_cookie_and_a_trusted_origin(
    make_studio: Callable[..., Studio], backend: FakeBackend
) -> None:
    studio = make_studio()
    local = [e.id for e in studio.services.environments.list() if e.kind != "ssh"]
    if not local:
        pytest.skip("로컬 실행 환경이 없다")
    _role(studio, local[0], "test")
    terminal_id = _open(studio, local[0])["id"]

    assert _devices(
        studio, terminal_id, ["/dev/sdb"], headers={"origin": "http://evil.example"}
    ).status_code == (403)
    assert (
        _devices(studio, terminal_id, ["/dev/sdb"], headers={"origin": "null"}).status_code == 403
    )
    response = _devices(studio, terminal_id, ["/dev/sdb"], headers={"sec-fetch-site": "cross-site"})
    assert response.status_code == 403
    assert studio.services.terminals.test_devices(terminal_id) == ((), 0)

    studio.client.cookies.clear()
    assert _devices(studio, terminal_id, ["/dev/sdb"]).status_code == 401
    assert studio.services.terminals.test_devices(terminal_id) == ((), 0)


# --- 지정이 지워지는 때 ---


def test_role_change_to_dev_clears_designation_and_updates_terminals(
    studio: Studio, local_env: str, published: list[dict[str, Any]]
) -> None:
    _role(studio, local_env, "test")
    terminal = _open(studio, local_env)
    _devices(studio, terminal["id"], ["/dev/sdb"])
    published.clear()

    _role(studio, local_env, "dev")
    listed = studio.client.get(f"{API}/terminals").json()[0]
    assert listed["environment"]["role"] == "dev"
    assert listed["test_devices"] == []
    devices, version = studio.services.terminals.test_devices(terminal["id"])
    assert devices == ()
    assert version > 1
    assert {
        "type": "test_devices_cleared",
        "terminal_id": terminal["id"],
        "reason": "role_changed",
    } in published
    assert _devices(studio, terminal["id"], ["/dev/sdb"]).status_code == 409


def test_deleting_a_test_ssh_host_turns_its_terminals_to_dev(studio: Studio) -> None:
    body = {"name": "bench", "host": "10.0.0.9", "role": "test"}
    host = studio.client.post(f"{API}/ssh-hosts", json=body, headers={"origin": ORIGIN}).json()
    env_id = f"ssh:{host['id']}"
    if not _env(studio, env_id)["available"]:
        pytest.skip("ssh 클라이언트가 없다")
    terminal = _open(studio, env_id)  # 가짜 PTY라 ssh를 실행하지 않는다
    assert _devices(studio, terminal["id"], ["/dev/sdb"]).status_code == 200
    studio.client.delete(f"{API}/ssh-hosts/{host['id']}", headers={"origin": ORIGIN})
    listed = studio.client.get(f"{API}/terminals").json()[0]
    assert listed["environment"]["role"] == "dev"
    assert listed["test_devices"] == []


def test_ssh_host_connection_change_retires_open_terminals(
    studio: Studio, published: list[dict[str, Any]]
) -> None:
    body = {"name": "bench", "host": "10.0.0.9", "role": "test"}
    host = studio.client.post(f"{API}/ssh-hosts", json=body, headers={"origin": ORIGIN}).json()
    env_id, path = f"ssh:{host['id']}", f"/ssh-hosts/{host['id']}"
    if not _env(studio, env_id)["available"]:
        pytest.skip("ssh 클라이언트가 없다")
    old = _open(studio, env_id)  # 가짜 PTY라 ssh를 실행하지 않는다
    assert _devices(studio, old["id"], ["/dev/sdb"]).status_code == 200

    # 이름만 바꾸면 접속 대상이 그대로라 지정을 남긴다.
    published.clear()
    assert _put(studio, path, {**body, "name": "renamed"}).status_code == 200
    assert studio.services.terminals.test_devices(old["id"])[0] == ("/dev/sdb",)
    assert not [e for e in published if e["type"] in ("test_devices_cleared", "disks_changed")]

    # 접속 설정을 바꾸면 그 전에 연 터미널은 다른 기계에 붙어 있을 수 있다.
    assert _put(studio, path, {**body, "host": "10.0.0.10"}).status_code == 200
    assert studio.services.terminals.test_devices(old["id"])[0] == ()
    cleared = {"type": "test_devices_cleared", "terminal_id": old["id"], "reason": "host_changed"}
    assert cleared in published
    refused = _devices(studio, old["id"], ["/dev/sdb"])
    assert refused.status_code == 409
    assert refused.json()["error"]["code"] == "environment_changed"
    assert refused.json()["error"]["message"] == (
        "SSH 호스트 설정을 바꾸기 전에 연 터미널이다. 새 터미널을 열어 지정하라"
    )
    # 새로 연 터미널은 지정할 수 있다. 역할만 바꾸는 것은 터미널을 묶지 않는다.
    new = _open(studio, env_id)
    assert _devices(studio, new["id"], ["/dev/sdb"]).status_code == 200
    assert _put(studio, path, {**body, "host": "10.0.0.10", "role": "dev"}).status_code == 200
    assert _role(studio, env_id, "test").status_code == 200
    assert _devices(studio, new["id"], ["/dev/sdc"]).status_code == 200
    # 지운 호스트의 터미널도 묶는다(역할이 dev가 되므로 먼저 environment_not_test다).
    published.clear()
    studio.client.delete(f"{API}{path}", headers={"origin": ORIGIN})
    assert {**cleared, "terminal_id": new["id"]} in published
    assert _devices(studio, new["id"], ["/dev/sdb"]).json()["error"]["code"] == (
        "environment_not_test"
    )


def test_terminal_opened_while_its_ssh_host_changes_is_retired(
    studio: Studio, backend: FakeBackend, monkeypatch: pytest.MonkeyPatch
) -> None:
    body = {"name": "bench", "host": "10.0.0.9", "role": "test"}
    host = studio.client.post(f"{API}/ssh-hosts", json=body, headers={"origin": ORIGIN}).json()
    env_id = f"ssh:{host['id']}"
    if not _env(studio, env_id)["available"]:
        pytest.skip("ssh 클라이언트가 없다")
    spawn = backend.spawn

    def spawn_during_edit(spec: LaunchSpec, cols: int, rows: int) -> PtyProcess:
        # 예전 설정으로 실행 명세를 만든 뒤, 세션을 등록하기 전에 접속 설정이 바뀐다.
        studio.services.terminals.host_changed(env_id)
        return spawn(spec, cols, rows)

    monkeypatch.setattr(backend, "spawn", spawn_during_edit)
    terminal = _open(studio, env_id)
    refused = _devices(studio, terminal["id"], ["/dev/sdb"])
    assert refused.status_code == 409
    assert refused.json()["error"]["code"] == "environment_changed"
    # 설정이 그대로인 동안 연 터미널은 지정할 수 있다.
    monkeypatch.setattr(backend, "spawn", spawn)
    fresh = _open(studio, env_id)
    assert _devices(studio, fresh["id"], ["/dev/sdb"]).status_code == 200


def test_designation_is_cleared_when_the_shell_exits(
    studio: Studio, local_env: str, backend: FakeBackend, published: list[dict[str, Any]]
) -> None:
    _role(studio, local_env, "test")
    terminal = _open(studio, local_env)
    _devices(studio, terminal["id"], ["/dev/sdb"])
    backend.procs[-1].exit()

    listed: dict[str, Any] = {}
    for _ in range(500):
        listed = studio.client.get(f"{API}/terminals").json()[0]
        if listed["status"] == "exited":
            break
        threading.Event().wait(0.01)
    assert listed["status"] == "exited"
    assert listed["test_devices"] == []
    assert studio.services.terminals.test_devices(terminal["id"])[0] == ()
    assert {
        "type": "test_devices_cleared",
        "terminal_id": terminal["id"],
        "reason": "exited",
    } in published
    response = _devices(studio, terminal["id"], ["/dev/sdb"])
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "terminal_exited"


def test_closed_terminal_forgets_its_designation(studio: Studio, local_env: str) -> None:
    _role(studio, local_env, "test")
    terminal = _open(studio, local_env)
    _devices(studio, terminal["id"], ["/dev/sdb"])
    studio.client.delete(f"{API}/terminals/{terminal['id']}", headers={"origin": ORIGIN})
    assert _devices(studio, terminal["id"], ["/dev/sdb"]).status_code == 404
    # 새 터미널은 지정 없이 시작한다.
    assert _open(studio, local_env)["test_devices"] == []


def test_clear_from_the_agent_side_publishes_an_event(
    studio: Studio, local_env: str, published: list[dict[str, Any]]
) -> None:
    services: StudioServices = studio.services
    portal = studio.client.portal
    assert portal is not None

    def clear(terminal_id: str) -> bool:
        # 세션 상태는 루프 스레드에서만 바꾼다.
        return portal.call(services.terminals.clear_test_devices, terminal_id, "container_hop")

    _role(studio, local_env, "test")
    terminal = _open(studio, local_env)
    assert not clear(terminal["id"])
    _devices(studio, terminal["id"], ["/dev/sdb"])
    published.clear()
    assert clear(terminal["id"])
    assert services.terminals.test_devices(terminal["id"]) == ((), 2)
    assert published == [
        {"type": "terminals_changed"},
        {"type": "test_devices_cleared", "terminal_id": terminal["id"], "reason": "container_hop"},
    ]
    assert not clear("missing")
