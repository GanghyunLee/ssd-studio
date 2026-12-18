from __future__ import annotations

import json
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import ValidationError

from ssd_studio.errors import ConflictError, InvalidRequestError, NotFoundError
from ssd_studio.models import Environment, ExecResult, Terminal
from ssd_studio.services.artifacts import ArtifactService, ArtifactSpec, TerminalRunResult
from ssd_studio.services.environments import EnvironmentService, SshHostSpec
from ssd_studio.services.events import EventBus
from ssd_studio.services.exec import ExecService
from ssd_studio.services.projects import ProjectService, normalize_path, workspace_id_for
from ssd_studio.services.shell import (
    join_command,
    powershell_arg,
    quote_cmd,
    quote_posix_path,
    quote_powershell,
    to_wsl_path,
)
from ssd_studio.services.state import StateStore

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="Windows 전용")

# 인용이 까다로운 인수. PowerShell 5.1이 네이티브 명령에 넘길 때 깨뜨리는 경우(큰따옴표 포함,
# 빈 문자열, 공백 + 끝 역슬래시)와 cmd가 거부하는 큰따옴표는 넣지 않는다.
TRICKY = [
    "a b",
    "it's",
    "한글 인수",
    "x&y|z",
    "(paren)",
    "semi;colon",
    "back\\slash\\",
    "-flag",
    "--opt=val",
    "$HOME",
    "`tick`",
    "50%",
]
ARGV_ECHO = "import json,sys; print(json.dumps(sys.argv[1:]))"


class FakeTerminals:
    """ArtifactService가 쓰는 TerminalService 일부를 기록한다."""

    def __init__(self, environments: EnvironmentService) -> None:
        self._environments = environments
        self.terminals: dict[str, Terminal] = {}
        self.created: list[dict[str, object]] = []
        self.inputs: list[tuple[str, str]] = []

    def add(self, environment: Environment, status: str = "running") -> Terminal:
        terminal = Terminal.model_validate(
            {
                "id": f"t{len(self.terminals)}",
                "title": "t",
                "environment": environment,
                "created_at": datetime.now(UTC),
                "status": status,
            }
        )
        self.terminals[terminal.id] = terminal
        return terminal

    def get(self, terminal_id: str) -> Terminal:
        if terminal_id not in self.terminals:
            raise NotFoundError("없음")
        return self.terminals[terminal_id]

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
        self.created.append(
            {
                "environment_id": environment_id,
                "workspace_id": workspace_id,
                "cwd": cwd,
                "title": title,
            }
        )
        return self.add(self._environments.get(environment_id))

    async def write_user_input(self, terminal_id: str, data: str) -> None:
        self.inputs.append((terminal_id, data))


@pytest.fixture
def projects(state: StateStore, events: EventBus) -> ProjectService:
    return ProjectService(state, events, git=None)


@pytest.fixture
def terminals(environments: EnvironmentService) -> FakeTerminals:
    return FakeTerminals(environments)


@pytest.fixture
def artifacts(
    state: StateStore,
    events: EventBus,
    projects: ProjectService,
    environments: EnvironmentService,
    terminals: FakeTerminals,
) -> ArtifactService:
    return ArtifactService(
        state, events, projects, environments, ExecService(environments), terminals
    )


@pytest.fixture
def project_dir(tmp_path: Path) -> Path:
    path = tmp_path / "프로젝트 dir"
    path.mkdir()
    return path


# --- 인용 단위 테스트 ---


def test_quote_powershell_doubles_all_single_quote_kinds() -> None:
    assert quote_powershell("it's") == "'it''s'"
    assert quote_powershell("a\u2019b") == "'a\u2019\u2019b'"
    assert powershell_arg("-Name") == "-Name"
    assert powershell_arg("-a.b") == "'-a.b'"
    assert powershell_arg("plain") == "plain"
    assert powershell_arg("@splat") == "'@splat'"
    assert powershell_arg("") == "''"


def test_quote_cmd() -> None:
    assert quote_cmd("plain-value") == "plain-value"
    assert quote_cmd("a b") == '"a b"'
    assert quote_cmd("dir with space\\") == '"dir with space\\\\"'
    assert quote_cmd("x&y") == '"x&y"'
    with pytest.raises(InvalidRequestError):
        quote_cmd('say "hi"')


def test_join_command_per_family() -> None:
    assert join_command("posix", "/opt/t ool", ["a b", "it's"]) == "'/opt/t ool' 'a b' 'it'\"'\"'s'"
    assert (
        join_command("powershell", r"C:\x y\t.exe", ["-v", "a b"]) == r"& 'C:\x y\t.exe' -v 'a b'"
    )
    assert join_command("cmd", r"C:\x y\t.exe", ["-v", "a b"]) == r'"C:\x y\t.exe" -v "a b"'
    with pytest.raises(InvalidRequestError):
        join_command("posix", "tool", ["line\nbreak"])


def test_posix_paths_leave_a_leading_tilde_unquoted() -> None:
    assert quote_posix_path("~") == "~"
    assert quote_posix_path("~/") == "~/"
    assert quote_posix_path("~/bin/tool") == "~/bin/tool"
    assert quote_posix_path("~/my tools/x") == "~/'my tools/x'"
    assert quote_posix_path("~/it's") == "~/'it'\"'\"'s'"
    assert quote_posix_path("/opt/~/x") == "'/opt/~/x'"
    # `~user`는 확장하지 않는다. 사용자 이름 자리에 셸 문법이 들어갈 수 없게 전부 인용한다.
    assert quote_posix_path("~root/x") == "'~root/x'"
    assert quote_posix_path("~$(id)/x") == "'~$(id)/x'"
    # 실행 경로만 확장한다. 인수의 `~`는 지금처럼 글자 그대로 넘긴다.
    assert join_command("posix", "~/tools/x", ["~", "~/a b"]) == "~/tools/x '~' '~/a b'"


def test_to_wsl_path() -> None:
    assert to_wsl_path(r"D:\work\tool.sh") == "/mnt/d/work/tool.sh"
    assert to_wsl_path("C:/x/y") == "/mnt/c/x/y"
    assert to_wsl_path("E:\\") == "/mnt/e"
    assert to_wsl_path(r"\\wsl$\Ubuntu\home\me\a") == "/home/me/a"
    assert to_wsl_path(r"\\wsl.localhost\Ubuntu") == "/"
    assert to_wsl_path("/usr/bin/x") == "/usr/bin/x"


# --- CRUD ---


def test_crud_and_validation(
    artifacts: ArtifactService, projects: ProjectService, events: EventBus, project_dir: Path
) -> None:
    project = projects.register(str(project_dir))
    env_id = "cmd" if sys.platform == "win32" else "bash"
    spec = ArtifactSpec(name="tool", path="bin/tool", environment_id=env_id, args=["-v"])
    created = artifacts.create(project.id, spec)
    assert artifacts.list(project.id) == [created]
    assert artifacts.get(project.id, created.id).args == ["-v"]

    updated = artifacts.update(project.id, created.id, spec.model_copy(update={"name": "renamed"}))
    assert updated.name == "renamed" and updated.id == created.id

    with pytest.raises(InvalidRequestError):
        artifacts.create(project.id, spec.model_copy(update={"environment_id": "nope"}))
    with pytest.raises(NotFoundError):
        artifacts.create("missing-project", spec)
    with pytest.raises(ValidationError):
        ArtifactSpec(name="x", path="a\nb", environment_id=env_id)
    with pytest.raises(ValidationError):
        ArtifactSpec(name="x", path="p", environment_id=env_id, args=["ok", "bad\r"])
    with pytest.raises(ValidationError):
        ArtifactSpec.model_validate({"name": "x", "path": "p", "environment_id": env_id, "z": 1})

    artifacts.delete(project.id, created.id)
    assert artifacts.list(project.id) == []
    with pytest.raises(NotFoundError):
        artifacts.delete(project.id, created.id)


def test_command_line_resolves_project_relative_paths(
    artifacts: ArtifactService, projects: ProjectService, project_dir: Path
) -> None:
    project = projects.register(str(project_dir))
    env_id = "cmd" if sys.platform == "win32" else "bash"
    relative = artifacts.create(
        project.id, ArtifactSpec(name="r", path="build/tool", environment_id=env_id)
    )
    line = artifacts.command_line(relative)
    assert str(project_dir / "build" / "tool") in line
    on_path = artifacts.create(
        project.id, ArtifactSpec(name="p", path="python", environment_id=env_id)
    )
    assert artifacts.command_line(on_path, ["-V"]).split()[0].strip("\"'") == "python"


@windows_only
def test_command_line_translates_paths_for_wsl(
    artifacts: ArtifactService, projects: ProjectService, project_dir: Path, need_env
) -> None:
    need_env("wsl:Ubuntu")
    project = projects.register(str(project_dir))
    artifact = artifacts.create(
        project.id,
        ArtifactSpec(name="w", path="scripts/run.sh", environment_id="wsl:Ubuntu", args=["a b"]),
    )
    expected = to_wsl_path(str(project_dir / "scripts" / "run.sh"))
    assert artifacts.command_line(artifact) == f"'{expected}' 'a b'"


# --- 실제 실행 (capture) ---


async def _run_capture(
    artifacts: ArtifactService, project_id: str, spec: ArtifactSpec, extra: list[str] | None = None
) -> ExecResult:
    artifact = artifacts.create(project_id, spec)
    result = await artifacts.run(project_id, artifact.id, mode="capture", args=extra)
    assert isinstance(result, ExecResult)
    assert result.exit_code == 0, result.stderr
    return result


@windows_only
@pytest.mark.parametrize("env_id", ["cmd", "powershell", "gitbash"])
async def test_native_argv_round_trip(
    artifacts: ArtifactService,
    projects: ProjectService,
    project_dir: Path,
    need_env,
    env_id: str,
) -> None:
    need_env(env_id)
    project = projects.register(str(project_dir))
    args = list(TRICKY)
    if env_id == "gitbash":
        args.append('say "hi"')
    spec = ArtifactSpec(
        name="py", path=sys.executable, environment_id=env_id, args=["-c", ARGV_ECHO]
    )
    result = await _run_capture(artifacts, project.id, spec, args)
    assert json.loads(result.stdout) == args


@windows_only
async def test_powershell_script_artifact(
    artifacts: ArtifactService, projects: ProjectService, project_dir: Path
) -> None:
    project = projects.register(str(project_dir))
    script = project_dir / "scripts" / "show args.ps1"
    script.parent.mkdir()
    script.write_text(
        "param([string]$Name)\n"
        'Write-Output "name=$Name"\n'
        'foreach ($a in $args) { Write-Output "[$a]" }\n',
        encoding="utf-8-sig",
    )
    spec = ArtifactSpec(
        name="ps", path="scripts/show args.ps1", environment_id="powershell", args=["-Name"]
    )
    result = await _run_capture(artifacts, project.id, spec, ["이름 값", "a b", "it's", "$x"])
    assert result.stdout.splitlines() == ["name=이름 값", "[a b]", "[it's]", "[$x]"]


@windows_only
async def test_cmd_script_artifact(
    artifacts: ArtifactService, projects: ProjectService, project_dir: Path
) -> None:
    project = projects.register(str(project_dir))
    script = project_dir / "show args.cmd"
    script.write_text("@echo off\r\nfor %%a in (%*) do echo [%%~a]\r\nexit /b 0\r\n")
    spec = ArtifactSpec(name="cmd", path="./show args.cmd", environment_id="cmd")
    result = await _run_capture(artifacts, project.id, spec, ["a b", "x&y", "plain"])
    assert result.stdout.splitlines() == ["[a b]", "[x&y]", "[plain]"]


@pytest.mark.parametrize("env_id", ["gitbash", "wsl:Ubuntu", "bash"])
async def test_posix_script_artifact(
    artifacts: ArtifactService, projects: ProjectService, project_dir: Path, need_env, env_id: str
) -> None:
    need_env(env_id)
    project = projects.register(str(project_dir))
    script = project_dir / "show args.sh"
    script.write_bytes(b"#!/bin/sh\nprintf '[%s]\\n' \"$@\"\n")
    script.chmod(0o755)
    spec = ArtifactSpec(name="sh", path="./show args.sh", environment_id=env_id)
    args = ["a b", "it's", 'say "hi"', "$HOME", "한글", "back\\slash"]
    result = await _run_capture(artifacts, project.id, spec, args)
    assert result.stdout.splitlines() == [f"[{a}]" for a in args]


# --- 터미널 모드 ---


async def test_terminal_mode_creates_terminal_and_types_command(
    artifacts: ArtifactService,
    projects: ProjectService,
    terminals: FakeTerminals,
    project_dir: Path,
) -> None:
    project = projects.register(str(project_dir))
    env_id = "cmd" if sys.platform == "win32" else "bash"
    artifact = artifacts.create(
        project.id, ArtifactSpec(name="tool " * 40, path="tool", environment_id=env_id)
    )
    result = await artifacts.run(project.id, artifact.id, mode="terminal", args=["a b"])
    assert isinstance(result, TerminalRunResult)
    [created] = terminals.created
    assert created["environment_id"] == env_id and created["cwd"] == project.path
    assert created["workspace_id"] == workspace_id_for(project.path)
    assert len(str(created["title"])) <= 120
    assert terminals.inputs == [
        (result.terminal_id, artifacts.command_line(artifact, ["a b"]) + "\r")
    ]


async def test_terminal_mode_checks_existing_terminal(
    artifacts: ArtifactService,
    projects: ProjectService,
    environments: EnvironmentService,
    terminals: FakeTerminals,
    project_dir: Path,
) -> None:
    project = projects.register(str(project_dir))
    local = environments.list()[0]
    other = next((e for e in environments.list() if e.id != local.id), None)
    artifact = artifacts.create(
        project.id, ArtifactSpec(name="a", path="tool", environment_id=local.id)
    )
    good = terminals.add(local)
    result = await artifacts.run(project.id, artifact.id, mode="terminal", terminal_id=good.id)
    assert result == TerminalRunResult(terminal_id=good.id)
    exited = terminals.add(local, status="exited")
    with pytest.raises(ConflictError):
        await artifacts.run(project.id, artifact.id, mode="terminal", terminal_id=exited.id)
    if other is not None:
        mismatch = terminals.add(other)
        with pytest.raises(ConflictError):
            await artifacts.run(project.id, artifact.id, mode="terminal", terminal_id=mismatch.id)
    with pytest.raises(NotFoundError):
        await artifacts.run(project.id, artifact.id, mode="terminal", terminal_id="missing")


async def test_runs_in_the_requested_workspace(
    state: StateStore,
    events: EventBus,
    environments: EnvironmentService,
    terminals: FakeTerminals,
    repo: Path,
    tmp_path: Path,
    git: str,
) -> None:
    projects = ProjectService(state, events, git=git)
    service = ArtifactService(
        state, events, projects, environments, ExecService(environments), terminals
    )
    project = projects.register(str(repo))
    worktree = await projects.add_worktree(project.id, "wt", True)
    env_id = "cmd" if sys.platform == "win32" else "bash"
    tool = service.create(
        project.id, ArtifactSpec(name="tool", path="build/tool", environment_id=env_id)
    )

    result = await service.run(project.id, tool.id, mode="terminal", workspace_id=worktree.id)
    assert isinstance(result, TerminalRunResult)
    created = terminals.created[-1]
    assert created["workspace_id"] == worktree.id and created["cwd"] == worktree.path
    # 상대 경로 산출물은 그 worktree의 빌드 결과를 가리킨다.
    assert str(Path(worktree.path, "build", "tool")) in terminals.inputs[-1][1]

    await service.run(project.id, tool.id, mode="terminal")  # 기본은 루트 Workspace
    created = terminals.created[-1]
    assert created["workspace_id"] == workspace_id_for(project.path)
    assert created["cwd"] == project.path
    assert str(Path(project.path, "build", "tool")) in terminals.inputs[-1][1]

    fixed = service.create(
        project.id,
        ArtifactSpec(name="c", path="tool", environment_id=env_id, cwd=str(repo / "sub")),
    )
    await service.run(project.id, fixed.id, mode="terminal", workspace_id=worktree.id)
    assert terminals.created[-1]["cwd"] == str(repo / "sub")  # artifact.cwd가 우선
    assert terminals.created[-1]["workspace_id"] == worktree.id

    other = tmp_path / "other"
    other.mkdir()
    projects.register(str(other))
    with pytest.raises(InvalidRequestError):
        await service.run(
            project.id, tool.id, mode="terminal", workspace_id=workspace_id_for(other)
        )

    pwd = service.create(
        project.id,
        ArtifactSpec(
            name="pwd",
            path=sys.executable,
            environment_id=env_id,
            args=["-c", "import os; print(os.getcwd())"],
        ),
    )
    captured = await service.run(project.id, pwd.id, mode="capture", workspace_id=worktree.id)
    assert isinstance(captured, ExecResult) and captured.exit_code == 0, captured
    assert normalize_path(captured.stdout.strip()) == normalize_path(worktree.path)


async def test_ssh_terminal_mode_requires_logged_in_terminal(
    artifacts: ArtifactService,
    projects: ProjectService,
    environments: EnvironmentService,
    terminals: FakeTerminals,
    project_dir: Path,
) -> None:
    project = projects.register(str(project_dir))
    host = environments.create_ssh_host(SshHostSpec(name="h", host="lab"))
    artifact = artifacts.create(
        project.id,
        ArtifactSpec(name="remote", path="/opt/tool", environment_id=f"ssh:{host.id}"),
    )
    assert artifacts.command_line(artifact, ["x y"]) == "/opt/tool 'x y'"
    with pytest.raises(InvalidRequestError):
        await artifacts.run(project.id, artifact.id, mode="terminal")
    assert terminals.created == []
    # 원격 홈 기준 경로는 원격 셸이 `~`를 확장해야 찾는다.
    home = artifacts.create(
        project.id,
        ArtifactSpec(name="home", path="~/my tools/x", environment_id=f"ssh:{host.id}"),
    )
    assert artifacts.command_line(home, ["x y"]) == "~/'my tools/x' 'x y'"
