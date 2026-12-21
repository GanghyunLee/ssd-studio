"""공용 fixture. 테스트는 사용자의 실제 데이터 디렉터리를 건드리지 않는다(항상 임시 디렉터리)."""

from __future__ import annotations

import itertools
import os
import subprocess
import sys
from collections.abc import Callable, Iterator
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from ssd_studio.api.auth import StudioAuth
from ssd_studio.app import create_app
from ssd_studio.services import StudioServices, create_services
from ssd_studio.services import environments as environments_module
from ssd_studio.services.environments import EnvironmentService, _Detected, detect_local
from ssd_studio.services.events import EventBus
from ssd_studio.services.paths import HOME_ENV
from ssd_studio.services.projects import find_git
from ssd_studio.services.state import StateStore

IS_WINDOWS = sys.platform == "win32"


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch):
    # 실수로 기본 데이터 디렉터리를 쓰더라도 임시 위치로 가게 한다.
    monkeypatch.setenv(HOME_ENV, str(tmp_path_factory.mktemp("studio-home")))


@pytest.fixture(scope="session")
def detected() -> _Detected:
    """로컬 환경 탐지(wsl.exe -l 등)는 느려서 세션에 한 번만 한다."""
    return detect_local()


@pytest.fixture
def state(tmp_path: Path) -> StateStore:
    return StateStore(tmp_path / "data" / "studio.json")


@pytest.fixture
def events() -> EventBus:
    return EventBus()


@pytest.fixture
def environments(
    state: StateStore, events: EventBus, detected: _Detected, monkeypatch: pytest.MonkeyPatch
) -> EnvironmentService:
    monkeypatch.setattr(environments_module, "detect_local", lambda: detected)
    return EnvironmentService(state, events, ssh_config=Path(os.devnull))


@pytest.fixture(scope="session")
def git() -> str:
    path = find_git()
    if path is None:
        pytest.skip("git이 없다")
    return path


def _run_git(git: str, cwd: Path, *args: str) -> str:
    result = subprocess.run(
        [git, "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


GitRunner = Callable[..., str]


@pytest.fixture
def run_git(git: str) -> GitRunner:
    """`run_git(cwd, *args)` — 테스트 준비용 git 실행. 실패하면 단언 오류."""
    return lambda cwd, *args: _run_git(git, cwd, *args)


@pytest.fixture
def repo(tmp_path: Path, git: str) -> Iterator[Path]:
    """커밋 하나가 있는 저장소. worktree 기본 위치(`<repo>-worktrees`)도 tmp_path 안이다."""
    path = tmp_path / "repo"
    path.mkdir()
    _run_git(git, path, "init", "-q", "-b", "main")
    (path / "README.md").write_text("hello\n", encoding="utf-8")
    (path / "sub" / "dir").mkdir(parents=True)
    (path / "sub" / "dir" / "file.txt").write_text("x\n", encoding="utf-8")
    _run_git(git, path, "add", ".")
    _run_git(git, path, "-c", "commit.gpgsign=false", "commit", "-q", "-m", "init")
    yield path
    # worktree 메타데이터는 저장소 안에 있으므로 tmp_path 삭제로 함께 정리된다.


TEST_PORT = 8765  # TestClient는 실제로 바인드하지 않는다. Host/Origin 검사에만 쓰인다.


@dataclass
class Studio:
    client: TestClient
    auth: StudioAuth
    services: StudioServices

    def login(self) -> None:
        response = self.client.get(self.auth.bootstrap_path, follow_redirects=False)
        assert response.status_code == 303, response.text

    def ws_url(self, path: str) -> str:
        # TestClient 기본 호스트(testserver)는 Host 허용 목록에 없다.
        return f"ws://127.0.0.1:{TEST_PORT}{path}"


StudioFactory = Callable[..., Studio]


@pytest.fixture
def make_studio(
    tmp_path: Path, detected: _Detected, monkeypatch: pytest.MonkeyPatch
) -> Iterator[StudioFactory]:
    """`make_studio(dev=False, frontend_dist=None, login=True)` — lifespan까지 띄운 앱.

    앱마다 서비스를 새로 만든다(lifespan 종료 시 서비스가 닫힌다).
    테스트가 끝나면 lifespan 종료로 터미널 등을 정리한다.
    """
    monkeypatch.setattr(environments_module, "detect_local", lambda: detected)
    stack = ExitStack()
    counter = itertools.count()

    def make(
        *,
        dev: bool = False,
        frontend_dist: Path | None = None,
        login: bool = True,
        update_token: str | None = None,
    ) -> Studio:
        services = create_services(tmp_path / f"data-{next(counter)}")
        auth = StudioAuth(port=TEST_PORT, dev=dev)
        app = create_app(
            services, auth=auth, frontend_dist=frontend_dist, dev=dev, update_token=update_token
        )
        client = stack.enter_context(TestClient(app, base_url=f"http://127.0.0.1:{TEST_PORT}"))
        studio = Studio(client, auth, services)
        if login:
            studio.login()
        return studio

    with stack:
        yield make


@pytest.fixture
def need_env(environments: EnvironmentService) -> Callable[[str], None]:
    """`need_env("gitbash")` — 그 환경이 이 머신에 없으면 테스트를 건너뛴다."""

    def check(environment_id: str) -> None:
        if environment_id not in {env.id for env in environments.list()}:
            pytest.skip(f"{environment_id} 환경이 없다")

    return check
