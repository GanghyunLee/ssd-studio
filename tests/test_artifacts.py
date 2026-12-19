from __future__ import annotations

import json
import sys
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import ValidationError

from ssd_studio.errors import InvalidRequestError, NotFoundError
from ssd_studio.models import Environment, ExecResult, Terminal
from ssd_studio.services.artifacts import ArtifactService, ArtifactSpec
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
    """ArtifactService가 쓰는 TerminalService 일부를 기록한다. 입력 API는 없다: 사용자 실행은
    기존 터미널에 입력하지 않고 새 산출물 터미널을 연다(docs 9.3)."""

    def __init__(self, environments: EnvironmentService) -> None:
        self._environments = environments
        self.terminals: dict[str, Terminal] = {}
        self.created: list[dict[str, object]] = []

    def add(self, environment: Environment, **fields: object) -> Terminal:
        terminal = Terminal.model_validate(
            {
                "id": f"t{len(self.terminals)}",
                "title": "t",
                "environment": environment,
                "created_at": datetime.now(UTC),
                **fields,
            }
        )
        self.terminals[terminal.id] = terminal
        return terminal

    async def create(
        self,
        environment_id: str,
        *,
        workspace_id: str | None = None,
        cwd: str | None = None,
        title: str | None = None,
        cols: int = 120,
        rows: int = 30,
        command: str | None = None,
        artifact_id: str | None = None,
    ) -> Terminal:
        self.created.append(
            {
                "environment_id": environment_id,
                "workspace_id": workspace_id,
                "cwd": cwd,
                "title": title,
                "cols": cols,
                "rows": rows,
                "command": command,
                "artifact_id": artifact_id,
            }
        )
        return self.add(
            self._environments.get(environment_id),
            title=title or "t",
            workspace_id=workspace_id,
            cwd=cwd,
            command=command,
            artifact_id=artifact_id,
        )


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
    return ArtifactService(state, events, projects, environments, terminals)


@pytest.fixture
async def exec_service(environments: EnvironmentService) -> AsyncIterator[ExecService]:
    service = ExecService(environments)
    yield service
    await service.aclose()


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


# --- 실제 실행 (에이전트 출력 캡처와 같은 경로: command_line → ExecService) ---


async def _run_capture(
    artifacts: ArtifactService,
    exec_service: ExecService,
    project_id: str,
    spec: ArtifactSpec,
    extra: list[str] | None = None,
) -> ExecResult:
    artifact = artifacts.create(project_id, spec)
    # 상대 경로 산출물은 command_line이 절대 경로로 만든다. cwd는 환경 기본 위치다.
    result = await exec_service.run(
        artifact.environment_id, artifacts.command_line(artifact, extra)
    )
    assert result.exit_code == 0, result.stderr
    return result


@windows_only
@pytest.mark.parametrize("env_id", ["cmd", "powershell", "gitbash"])
async def test_native_argv_round_trip(
    artifacts: ArtifactService,
    exec_service: ExecService,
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
    result = await _run_capture(artifacts, exec_service, project.id, spec, args)
    assert json.loads(result.stdout) == args


@windows_only
async def test_powershell_script_artifact(
    artifacts: ArtifactService,
    exec_service: ExecService,
    projects: ProjectService,
    project_dir: Path,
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
    result = await _run_capture(
        artifacts, exec_service, project.id, spec, ["이름 값", "a b", "it's", "$x"]
    )
    assert result.stdout.splitlines() == ["name=이름 값", "[a b]", "[it's]", "[$x]"]


@windows_only
async def test_cmd_script_artifact(
    artifacts: ArtifactService,
    exec_service: ExecService,
    projects: ProjectService,
    project_dir: Path,
) -> None:
    project = projects.register(str(project_dir))
    script = project_dir / "show args.cmd"
    script.write_text("@echo off\r\nfor %%a in (%*) do echo [%%~a]\r\nexit /b 0\r\n")
    spec = ArtifactSpec(name="cmd", path="./show args.cmd", environment_id="cmd")
    result = await _run_capture(artifacts, exec_service, project.id, spec, ["a b", "x&y", "plain"])
    assert result.stdout.splitlines() == ["[a b]", "[x&y]", "[plain]"]


@pytest.mark.parametrize("env_id", ["gitbash", "wsl:Ubuntu", "bash"])
async def test_posix_script_artifact(
    artifacts: ArtifactService,
    exec_service: ExecService,
    projects: ProjectService,
    project_dir: Path,
    need_env,
    env_id: str,
) -> None:
    need_env(env_id)
    project = projects.register(str(project_dir))
    script = project_dir / "show args.sh"
    script.write_bytes(b"#!/bin/sh\nprintf '[%s]\\n' \"$@\"\n")
    script.chmod(0o755)
    spec = ArtifactSpec(name="sh", path="./show args.sh", environment_id=env_id)
    args = ["a b", "it's", 'say "hi"', "$HOME", "한글", "back\\slash"]
    result = await _run_capture(artifacts, exec_service, project.id, spec, args)
    assert result.stdout.splitlines() == [f"[{a}]" for a in args]


# --- 사용자 실행: 새 산출물 터미널 (docs 9.3) ---


async def test_run_opens_a_new_artifact_terminal(
    artifacts: ArtifactService,
    projects: ProjectService,
    environments: EnvironmentService,
    terminals: FakeTerminals,
    project_dir: Path,
) -> None:
    project = projects.register(str(project_dir))
    env_id = "cmd" if sys.platform == "win32" else "bash"
    existing = terminals.add(environments.get(env_id))
    artifact = artifacts.create(
        project.id, ArtifactSpec(name="tool " * 40, path="tool", environment_id=env_id, args=["-v"])
    )
    terminal = await artifacts.run(project.id, artifact.id, cols=90, rows=20)
    created = terminals.created[-1]
    assert created["environment_id"] == env_id and created["cwd"] == project.path
    assert created["workspace_id"] == workspace_id_for(project.path)
    assert created["title"] == artifact.name[:120]
    assert (created["cols"], created["rows"]) == (90, 20)
    assert created["command"] == artifacts.command_line(artifact)
    assert created["artifact_id"] == artifact.id
    assert terminal.artifact_id == artifact.id and terminal.command == created["command"]
    assert terminal.id != existing.id  # 지금 열린 터미널에는 입력하지 않는다(입력 API가 없다)

    with pytest.raises(NotFoundError):
        await artifacts.run(project.id, "missing")


async def test_run_command_artifact_uses_the_saved_line(
    artifacts: ArtifactService,
    projects: ProjectService,
    terminals: FakeTerminals,
    project_dir: Path,
) -> None:
    project = projects.register(str(project_dir))
    env_id = "powershell" if sys.platform == "win32" else "bash"
    line = "echo a | sort > out.txt; ./build/tool --x 'y z'"
    artifact = artifacts.create(
        project.id, ArtifactSpec(name="c", kind="command", command=line, environment_id=env_id)
    )
    terminal = await artifacts.run(project.id, artifact.id)
    assert terminal.command == line
    assert terminals.created[-1]["cwd"] == project.path


async def test_runs_in_the_requested_workspace(
    state: StateStore,
    events: EventBus,
    environments: EnvironmentService,
    terminals: FakeTerminals,
    exec_service: ExecService,
    repo: Path,
    tmp_path: Path,
    git: str,
) -> None:
    projects = ProjectService(state, events, git=git)
    service = ArtifactService(state, events, projects, environments, terminals)
    project = projects.register(str(repo))
    worktree = await projects.add_worktree(project.id, "wt", True)
    env_id = "cmd" if sys.platform == "win32" else "bash"
    tool = service.create(
        project.id, ArtifactSpec(name="tool", path="build/tool", environment_id=env_id)
    )

    terminal = await service.run(project.id, tool.id, workspace_id=worktree.id)
    created = terminals.created[-1]
    assert created["workspace_id"] == worktree.id and created["cwd"] == worktree.path
    # 상대 경로 산출물은 그 worktree의 빌드 결과를 가리킨다.
    assert str(Path(worktree.path, "build", "tool")) in str(terminal.command)

    terminal = await service.run(project.id, tool.id)  # 기본은 루트 Workspace
    created = terminals.created[-1]
    assert created["workspace_id"] == workspace_id_for(project.path)
    assert created["cwd"] == project.path
    assert str(Path(project.path, "build", "tool")) in str(terminal.command)

    fixed = service.create(
        project.id,
        ArtifactSpec(name="c", path="tool", environment_id=env_id, cwd=str(repo / "sub")),
    )
    await service.run(project.id, fixed.id, workspace_id=worktree.id)
    assert terminals.created[-1]["cwd"] == str(repo / "sub")  # artifact.cwd가 우선
    assert terminals.created[-1]["workspace_id"] == worktree.id

    other = tmp_path / "other"
    other.mkdir()
    projects.register(str(other))
    with pytest.raises(InvalidRequestError):
        await service.run(project.id, tool.id, workspace_id=workspace_id_for(other))

    # 에이전트 캡처 경로(command_line + Workspace 경로)도 그 worktree에서 실행한다.
    pwd = service.create(
        project.id,
        ArtifactSpec(
            name="pwd",
            path=sys.executable,
            environment_id=env_id,
            args=["-c", "import os; print(os.getcwd())"],
        ),
    )
    line = service.command_line(pwd, base_dir=worktree.path)
    captured = await exec_service.run(env_id, line, cwd=worktree.path)
    assert captured.exit_code == 0, captured
    assert normalize_path(captured.stdout.strip()) == normalize_path(worktree.path)


async def test_ssh_artifact_runs_without_a_logged_in_terminal(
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
    terminal = await artifacts.run(project.id, artifact.id)
    # 원격 경로는 손대지 않고, 원격 cwd는 지정하지 않으면 로그인 폴더다.
    assert terminal.command == "/opt/tool" and terminals.created[-1]["cwd"] is None
    # 원격 홈 기준 경로는 원격 셸이 `~`를 확장해야 찾는다.
    home = artifacts.create(
        project.id,
        ArtifactSpec(name="home", path="~/my tools/x", environment_id=f"ssh:{host.id}"),
    )
    assert artifacts.command_line(home, ["x y"]) == "~/'my tools/x' 'x y'"


# --- command 종류 (docs 9.1) ---


def test_spec_fields_per_kind() -> None:
    env = "bash"
    program = ArtifactSpec(name="p", path="tool", environment_id=env)
    assert program.kind == "program" and program.command is None
    with pytest.raises(ValidationError):
        ArtifactSpec(name="p", path="tool", command="echo", environment_id=env)
    with pytest.raises(ValidationError):
        ArtifactSpec(name="p", environment_id=env)  # program에는 path가 필요하다
    command = ArtifactSpec(name="c", kind="command", command="echo hi", environment_id=env)
    assert command.path is None and command.args == []
    with pytest.raises(ValidationError):
        ArtifactSpec(name="c", kind="command", environment_id=env)
    with pytest.raises(ValidationError):
        ArtifactSpec(name="c", kind="command", command="x", path="tool", environment_id=env)
    with pytest.raises(ValidationError):
        ArtifactSpec(name="c", kind="command", command="x", args=["-v"], environment_id=env)
    with pytest.raises(ValidationError):
        ArtifactSpec.model_validate(
            {"name": "c", "kind": "other", "command": "x", "environment_id": env}
        )


def test_spec_command_text_rules() -> None:
    env = "bash"

    def spec(command: str) -> ArtifactSpec:
        return ArtifactSpec(name="c", kind="command", command=command, environment_id=env)

    assert spec("a\r\nb\rc\n").command == "a\nb\nc"
    assert spec("  echo hi  ").command == "echo hi"
    assert spec("x" * 8000).command == "x" * 8000
    for bad in ("x" * 8001, "", " \n ", "a\tb", "a\x00b", "a\x1bb", "a\x7fb"):
        with pytest.raises(ValidationError):
            spec(bad)
    with pytest.raises(ValidationError):
        ArtifactSpec(name="p", path="x" * 4097, environment_id=env)


def test_cmd_environments_reject_multi_line_commands(
    artifacts: ArtifactService,
    projects: ProjectService,
    environments: EnvironmentService,
    project_dir: Path,
) -> None:
    project = projects.register(str(project_dir))
    cmd_host = environments.create_ssh_host(SshHostSpec(name="w", host="win", remote_shell="cmd"))
    posix_host = environments.create_ssh_host(SshHostSpec(name="l", host="lin"))
    targets = [f"ssh:{cmd_host.id}"] + (["cmd"] if sys.platform == "win32" else [])
    for env_id in targets:
        with pytest.raises(InvalidRequestError):
            artifacts.create(
                project.id,
                ArtifactSpec(name="c", kind="command", command="a\nb", environment_id=env_id),
            )
        one = artifacts.create(
            project.id,
            ArtifactSpec(name="c", kind="command", command="a & b", environment_id=env_id),
        )
        with pytest.raises(InvalidRequestError):  # 수정도 같다
            artifacts.update(
                project.id,
                one.id,
                ArtifactSpec(name="c", kind="command", command="a\nb", environment_id=env_id),
            )
    multi = artifacts.create(
        project.id,
        ArtifactSpec(
            name="m", kind="command", command="a\nb", environment_id=f"ssh:{posix_host.id}"
        ),
    )
    assert multi.command == "a\nb"


def test_command_line_of_command_artifacts(
    artifacts: ArtifactService, projects: ProjectService, project_dir: Path
) -> None:
    project = projects.register(str(project_dir))
    env_id = "powershell" if sys.platform == "win32" else "bash"
    line = "./build/tool --x 'a b' | Select-String y > out.txt"
    artifact = artifacts.create(
        project.id, ArtifactSpec(name="c", kind="command", command=line, environment_id=env_id)
    )
    assert artifact.kind == "command" and artifact.path is None
    assert artifacts.command_line(artifact) == line
    assert artifacts.command_line(artifact, base_dir=str(project_dir / "x")) == line
    with pytest.raises(InvalidRequestError):
        artifacts.command_line(artifact, ["extra"])
    assert artifacts.command_line(artifact, []) == line


def test_old_state_entries_read_as_program_and_gain_kind(tmp_path: Path) -> None:
    path = tmp_path / "studio.json"
    entry = {
        "id": "a1",
        "project_id": "p1",
        "name": "old",
        "path": "bin/tool",
        "environment_id": "bash",
        "args": ["-v"],
        "cwd": None,
        "description": None,
    }
    path.write_text(json.dumps({"version": 1, "artifacts": [entry]}), encoding="utf-8")
    store = StateStore(path)
    [artifact] = store.snapshot().artifacts
    assert artifact.kind == "program" and artifact.path == "bin/tool" and artifact.command is None
    store.update(lambda state: None)
    [saved] = json.loads(path.read_text(encoding="utf-8"))["artifacts"]
    assert saved["kind"] == "program" and saved["path"] == "bin/tool"
    assert saved["command"] is None
