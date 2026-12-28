"""SSH 종단 간 테스트. 실제 Service API → 시스템 ssh 클라이언트(ConPTY/subprocess) → 임시 SSH 서버.

서버·격리 방법은 conftest를 참고한다. 제품이 만든 ssh argv에 `-F <임시 설정>`만 더해 실행하고,
사용자의 실제 `~/.ssh`는 읽지도 쓰지도 않는다(세션 끝에 변경 여부를 확인한다).

임시 서버가 실제 원격 sshd와 다른 점(여기서 검증하지 못하는 것):
- 서버 쪽 PTY가 없다. 되울림과 줄 편집은 asyncssh의 줄 편집기가 흉내 내며, readline·stty·잡 컨트롤이
  없다. Ctrl-C는 break로 서버에 도착하지만 원격 셸에 SIGINT로 전해지지 않는다.
- 공개 키 인증과 디스크 조회 전용 연결의 비밀번호 입력을 확인한다. 패스프레이즈,
  keyboard-interactive와 처음 보는 호스트 키 확인 프롬프트는 다루지 않는다.
- 원격 "posix" 셸은 Windows에서는 Git Bash다. 로그인 셸 환경(HOME, PATH)은 실제 리눅스와 다르다.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import sys
import time
from io import BufferedReader
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from agent_core import ToolContext, ToolError

from ssd_studio.agent.mount import STUDIO_PRINCIPAL
from ssd_studio.agent.scope import WorkspaceScope
from ssd_studio.agent.terminal_input import TerminalInputs
from ssd_studio.agent.tools import (
    ArtifactRunInput,
    ArtifactRunTool,
    ExecCommandInput,
    ExecCommandTool,
    NoInput,
    TerminalListTool,
)
from ssd_studio.errors import ConflictError
from ssd_studio.models import Terminal
from ssd_studio.services import deployments
from ssd_studio.services.artifacts import ArtifactSpec
from ssd_studio.services.disks import LINUX_COMMAND, WINDOWS_SCRIPT, encoded_powershell
from ssd_studio.services.environments import SshHostSpec, find_git_bash, find_posix_bash, find_ssh
from ssd_studio.services.projects import workspace_id_for
from ssd_studio.terminal import OutputEvent, StateEvent

if TYPE_CHECKING:
    from conftest import SshStudio


def _unavailable() -> str | None:
    if find_ssh() is None:
        return "ssh 클라이언트가 없다"
    if sys.platform == "win32" and find_git_bash() is None:
        return "원격 POSIX 셸로 쓸 Git Bash가 없다"
    if sys.platform != "win32" and find_posix_bash() is None:
        return "원격 POSIX 셸로 쓸 bash가 없다"
    return None


_SKIP_REASON = _unavailable()
pytestmark = pytest.mark.skipif(_SKIP_REASON is not None, reason=_SKIP_REASON or "")

WAIT = 60.0
KOREAN = "한글_입출력 확인"


def _clean(output: str, command: str) -> None:
    """에이전트 결과에 표식과 되울린 명령이 섞이지 않았는지 확인한다."""
    assert "__SDS_" not in output, output
    assert command not in output, output


# ---- 실행 명세와 격리 ----


async def test_launch_specs_are_the_products_with_only_the_isolating_config_added(
    studio: SshStudio,
) -> None:
    environments = studio.services.environments
    environments.terminal_launch(studio.environment_id, "ignored")
    environments.exec_launch(studio.environment_id, "true", None)
    ssh = find_ssh()
    if sys.platform == "win32":
        # 제품이 고르는 클라이언트는 Windows 내장 OpenSSH다(Git의 ssh가 아니다).
        assert ssh is not None and ssh.lower().endswith(r"\system32\openssh\ssh.exe")
    target = ["-p", str(studio.server.port), "-i", str(studio.keys.client_path), "-l", "tester"]
    terminal, exec_ = studio.launches
    assert terminal.product == [
        ssh,
        "-tt",
        "-o",
        "NumberOfPasswordPrompts=5",
        *target,
        "--",
        "127.0.0.1",
    ]
    assert exec_.product == [
        ssh, "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", "-T", *target, "--", "127.0.0.1",
        "true",
    ]  # fmt: skip
    for launch in studio.launches:
        assert launch.actual == [ssh, "-F", str(studio.config_path), *launch.product[1:]]


async def test_host_key_checking_uses_the_temporary_known_hosts(studio: SshStudio) -> None:
    """임시 known_hosts의 키가 다르면 접속을 거부한다. 격리가 검사를 약하게 하지 않았다는 증거다."""
    studio.trust_other_host_key()
    result = await studio.services.exec.run(studio.environment_id, "echo should-not-run")
    assert result.exit_code == 255, result
    assert "Host key verification failed" in result.stderr
    assert result.stdout == "" and not studio.server.sessions


# ---- 대화형 터미널 ----


async def test_terminal_connects_and_round_trips_user_input(studio: SshStudio) -> None:
    terminals = studio.services.terminals
    terminal = await studio.ready()
    assert terminal.status == "running" and terminal.exit_code is None
    assert terminal.environment.kind == "ssh" and terminal.environment.location == "remote"

    (session,) = studio.server.sessions
    assert session.username == "tester" and session.command is None
    assert session.term_type == "xterm-256color" and session.term_size == (120, 30)

    subscription = terminals.subscribe(terminal.id)
    try:
        await terminals.write_user_input(terminal.id, "echo hello_''world\r")
        await studio.wait_screen(terminal.id, "hello_world")
        await terminals.write_user_input(terminal.id, "echo 한글_''입출력 확인\r")
        text = await studio.wait_screen(terminal.id, KOREAN)
        assert "�" not in text
        # 구독자(WebSocket)가 받는 원본 출력에도 같은 글자가 온다.
        raw = ""
        async with asyncio.timeout(WAIT):
            while KOREAN not in raw:
                event = await subscription.get()
                assert event is not None, "구독이 끊겼다"
                if isinstance(event, OutputEvent):
                    raw += event.data
    finally:
        subscription.close()
    assert terminals.get(terminal.id).controller == "user"


async def test_terminal_resize_reaches_the_server(studio: SshStudio) -> None:
    terminal = await studio.ready()
    (session,) = studio.server.sessions
    studio.services.terminals.resize(terminal.id, 97, 33)
    await asyncio.wait_for(session.resized.wait(), WAIT)
    assert session.term_size == (97, 33)


async def test_remote_exit_status_ends_the_terminal(studio: SshStudio) -> None:
    terminal = await studio.ready()
    await studio.services.terminals.write_user_input(terminal.id, "exit 5\r")
    exited = await studio.wait_state(terminal.id, lambda t: t.status == "exited")
    assert exited.exit_code == 5
    (session,) = studio.server.sessions
    assert session.exit_status == 5 and not session.client_gone


@pytest.mark.parametrize("ssh_password", ["private upload test password"], indirect=True)
async def test_password_login_reused_for_exec_stdin_capture_and_deploy(
    studio: SshStudio, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ssh_password: str
) -> None:
    services = studio.services
    envs = services.environments
    monkeypatch.setattr(envs, "_ssh_config", studio.client_dir / "config")
    envs.update_ssh_host(
        studio.host.id,
        SshHostSpec(
            name="lab", host="127.0.0.1", port=studio.server.port, user="tester", shared_login=True
        ),
    )
    work = tmp_path / "work"
    work.mkdir()
    project = services.projects.register(str(work))
    workspace = workspace_id_for(project.path)
    scope = WorkspaceScope(services, project.id, workspace, str(work), TerminalInputs())
    tool = ExecCommandTool(scope)
    ctx = ToolContext(run_id="r", session_id="s", call_id="c", principal=STUDIO_PRINCIPAL)
    data = b"a\x00b" * 100000
    source = work / "app.bin"
    source.write_bytes(data)
    target = studio.server.home / "ssd test" / "app.bin"
    mkdir = ExecCommandInput(environment_id=studio.environment_id, command="mkdir 'ssd test'")

    async def execute(request: ExecCommandInput) -> str:
        assert tool.approval(request, ctx)
        return await tool.run(request, ctx)

    with pytest.raises(ToolError, match="로그인"):
        await execute(mkdir)
    terminal = await services.terminals.create(studio.environment_id, workspace_id=workspace)
    await studio.wait_screen(terminal.id, "비밀번호")
    await services.terminals.write_user_input(terminal.id, ssh_password + "\r")
    assert "authenticated" in await services.terminals.wait_for_ssh_login(terminal.id)
    (connection,) = studio.server.connections
    listing = await TerminalListTool(scope).run(NoInput(), ctx)
    assert f"environment_id={studio.environment_id}" in listing and "authenticated" in listing
    assert "Exit code: 0" in await execute(mkdir)
    assert target.parent.is_dir()
    transfer = ExecCommandInput(
        environment_id=studio.environment_id,
        stdin_file=source.name,
        cwd="~/ssd test",
        command="set -C && cat > app.bin && sha256sum app.bin",
    )
    for invalid in ("../outside", "/outside", ".git/config", "C:/outside", "."):
        with pytest.raises(ToolError):
            await execute(transfer.model_copy(update={"stdin_file": invalid}))
    assert not target.exists()
    result = await execute(transfer)
    assert hashlib.sha256(data).hexdigest() in result
    assert target.read_bytes() == data
    assert ssh_password not in result
    source.write_bytes(b"new")
    assert "Exit code: 0" not in await execute(transfer)
    assert target.read_bytes() == data

    smoke = b'#!/bin/sh\necho "smoke $1"\n'
    source.write_bytes(smoke)
    script = transfer.model_copy(update={"command": "set -C && cat > smoke && sha256sum smoke"})
    assert hashlib.sha256(smoke).hexdigest() in await execute(script)
    run = ExecCommandInput(
        environment_id=studio.environment_id,
        cwd="~/ssd test",
        command="chmod u+x smoke && ./smoke --version",
    )
    output = await execute(run)
    assert "Exit code: 0" in output and "stdout:\nsmoke --version" in output

    services.artifacts.create(
        project.id,
        ArtifactSpec(
            name="check",
            kind="command",
            command="test -s app.bin && echo verified",
            environment_id=studio.environment_id,
            cwd="~/ssd test",
        ),
    )
    capture = ArtifactRunTool(scope)
    check = ArtifactRunInput(name="check")
    assert capture.approval(check, ctx)
    output = await capture.run(check, ctx)
    assert "Exit code: 0" in output and "stdout:\nverified" in output

    source.write_bytes(b"#!/bin/sh\necho deployed > result.txt\nexit 7\n")
    artifact = services.artifacts.create(
        project.id,
        ArtifactSpec(
            name="demo",
            path=source.name,
            environment_id="gitbash" if sys.platform == "win32" else "bash",
        ),
    )
    deployed = await services.deployments.deploy(
        project.id,
        artifact.id,
        workspace_id=workspace,
        environment_id=studio.environment_id,
        path="~/demo.sh",
        cols=110,
        rows=28,
    )
    assert deployed.terminal is not None, deployed.deployment
    finished = await studio.wait_state(deployed.terminal.id, lambda t: t.status == "exited")
    assert finished.exit_code == 7, services.terminals.read_output(finished.id)
    assert (studio.server.home / "result.txt").read_bytes().strip() == b"deployed"
    assert studio.server.sessions[-1].term_type and not studio.server.sessions[-2].term_type
    assert studio.server.connections == {connection} and not studio.launches
    assert ssh_password not in services.terminals.read_output(terminal.id)

    assert tool.approval(transfer, ctx)
    assert capture.approval(check, ctx)
    envs.update_ssh_host(
        studio.host.id, SshHostSpec(name="changed", host="127.0.0.1", user="other")
    )
    with pytest.raises(ToolError, match="changed after"):
        await tool.run(transfer, ctx)
    with pytest.raises(ToolError, match="changed after"):
        await capture.run(check, ctx)


# ---- 산출물 터미널 (docs 9.3) ----


@pytest.mark.parametrize(
    "case",
    [
        "success",
        "exit_255",
        "missing_parent",
        "integrity",
        "host_key",
        "disconnect",
        "stale",
        "changed",
    ],
)
async def test_ssh_deploy_artifact(
    studio: SshStudio, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    services = studio.services
    project_dir = tmp_path / "project"
    project_dir.mkdir()
    source = project_dir / "실행 파일 'a&b.sh"
    code = 255 if case == "exit_255" else 0
    script = '#!/bin/sh\nprintf "%s\\n" "$1" > ran.txt\n'
    if case == "disconnect":
        script += "echo program_entered; sleep 60\n"
    data = (script + f"exit {code}\n").encode()
    source.write_bytes(data)
    project = services.projects.register(str(project_dir))
    artifact = services.artifacts.create(
        project.id,
        ArtifactSpec(
            name="deploy",
            path=source.name,
            environment_id="gitbash" if sys.platform == "win32" else "bash",
            args=["한글 'arg; $HOME &"],
        ),
    )
    home = studio.server.home
    name = "배포 파일 'a&$b.sh"
    old = home / name
    old.write_bytes(b"previous file")
    version = services.environments.get(studio.environment_id).connection_version
    if case in ("stale", "changed"):
        loop = asyncio.get_running_loop()
        original_hash = deployments._hash_source

        def change_while_hashing(stream: BufferedReader) -> str:
            replacement = SshHostSpec(
                name="lab", host="127.0.0.1", port=studio.server.port, user="other"
            )
            loop.call_soon_threadsafe(
                services.environments.update_ssh_host, studio.host.id, replacement
            )
            return original_hash(stream)

        if case == "changed":
            monkeypatch.setattr(deployments, "_hash_source", change_while_hashing)
        with pytest.raises(ConflictError) as caught:
            await services.deployments.deploy(
                project.id,
                artifact.id,
                workspace_id=workspace_id_for(project.path),
                environment_id=studio.environment_id,
                connection_version="previous" if case == "stale" else version,
                path=f"~/{name}",
                cols=120,
                rows=30,
            )
        assert caught.value.code == "environment_changed"
        assert studio.server.sessions == []
        assert old.read_bytes() == b"previous file"
        return
    if case == "integrity":
        monkeypatch.setattr(deployments, "_hash_source", lambda _: "0" * 64)
    if case == "host_key":
        studio.trust_other_host_key()
    result = await services.deployments.deploy(
        project.id,
        artifact.id,
        workspace_id=workspace_id_for(project.path),
        environment_id=studio.environment_id,
        connection_version=version,
        path=f"~/missing-parent/{name}" if case == "missing_parent" else f"~/{name}",
        cols=120,
        rows=30,
    )
    report = result.deployment
    assert report.source_path == str(source)
    assert report.target_environment.id == studio.environment_id
    if case in ("success", "exit_255", "disconnect"):
        assert result.terminal is not None, report
        if case == "disconnect":
            await studio.wait_screen(result.terminal.id, "program_entered")
            for connection in list(studio.server.connections):
                connection.abort()
        finished = await studio.wait_state(result.terminal.id, lambda t: t.status == "exited")
        assert finished.deployment is not None
        if case == "disconnect":
            assert finished.deployment.execution == "unknown"
            assert finished.exit_code is None and finished.deployment.exit_code is None
        else:
            assert finished.deployment.execution == "finished", services.terminals.read_output(
                finished.id
            )
            assert finished.exit_code == finished.deployment.exit_code == code
        assert report.transfer == "verified" and report.sha256 == hashlib.sha256(data).hexdigest()
        assert old.read_bytes() == data
        assert (home / "ran.txt").read_text(encoding="utf-8").strip() == "한글 'arg; $HOME &"
        assert len(studio.server.sessions) == 2
    else:
        assert result.terminal is None and report.execution == "not_started", report
        assert report.transfer == "failed" and report.error
        if case == "integrity":
            assert "SHA-256" in report.error
        if case == "host_key":
            assert "호스트 키" in report.error
        assert not services.terminals.list()
        assert old.read_bytes() == b"previous file"
        assert not (home / "ran.txt").exists()
        assert len(studio.server.sessions) == (0 if case == "host_key" else 1)
    if case != "disconnect":
        assert not list(home.glob(".ssd-studio-*"))


async def _run_artifact(
    studio: SshStudio, tmp_path: Path, command: str, cwd: str | None = None
) -> Terminal:
    services = studio.services
    folder = tmp_path / "project"
    folder.mkdir(exist_ok=True)
    project = services.projects.register(str(folder))
    artifact = services.artifacts.create(
        project.id,
        ArtifactSpec(
            name="remote",
            kind="command",
            command=command,
            environment_id=studio.environment_id,
            cwd=cwd,
        ),
    )
    return await services.artifacts.run(project.id, artifact.id)


async def test_ssh_artifact_runs_its_command_and_ends_with_its_exit_code(
    studio: SshStudio, tmp_path: Path
) -> None:
    (studio.server.home / "작업 폴더").mkdir()
    terminal = await _run_artifact(studio, tmp_path, "echo out''put; pwd; exit 7", cwd="작업 폴더")
    assert terminal.artifact_id and terminal.command == "echo out''put; pwd; exit 7"
    exited = await studio.wait_state(terminal.id, lambda t: t.status == "exited")
    assert exited.exit_code == 7
    assert exited.artifact_rerun == "new_tab" and not exited.artifact_ready
    with pytest.raises(ConflictError) as rerun:
        studio.services.terminals.rerun_artifact(terminal.id)
    assert rerun.value.code == "rerun_unsupported"
    text = studio.services.terminals.read_output(terminal.id)
    assert "output" in text and "/작업 폴더" in text, text
    # -tt로 터미널을 요청하고 BatchMode 없이 키 인증으로 접속했다.
    launch = studio.launches[-1]
    assert launch.product[1] == "-tt" and not any("BatchMode" in a for a in launch.product)
    assert launch.product[-1] == "cd -- '작업 폴더' || exit 1\necho out''put; pwd; exit 7"
    (session,) = studio.server.sessions
    assert session.exit_status == 7


async def test_ssh_artifact_does_not_run_when_the_remote_cwd_is_missing(
    studio: SshStudio, tmp_path: Path
) -> None:
    terminal = await _run_artifact(studio, tmp_path, "echo ran''here", cwd="no such dir")
    exited = await studio.wait_state(terminal.id, lambda t: t.status == "exited")
    assert exited.exit_code == 1
    assert "ranhere" not in studio.services.terminals.read_output(terminal.id)


# 원격 Windows 셸에서도 명령의 종료 코드가 탭의 종료 코드다. PowerShell은 실패한 네이티브 명령의
# 코드를 에필로그가 되살린다.
_WINDOWS_ARTIFACT = {
    "cmd": ("echo a^b & exit /b 4", 4),
    "powershell": ("Write-Output ('a' + 'b'); cmd /c exit 5", 5),
}


@pytest.mark.parametrize("remote_family", ["cmd", "powershell"], indirect=True)
async def test_ssh_artifact_exit_codes_on_windows_remote_shells(
    studio: SshStudio, tmp_path: Path
) -> None:
    command, code = _WINDOWS_ARTIFACT[studio.server.shell.family]
    terminal = await _run_artifact(studio, tmp_path, command)
    exited = await studio.wait_state(terminal.id, lambda t: t.status == "exited")
    text = studio.services.terminals.read_output(terminal.id)
    assert exited.exit_code == code, text
    assert "ab" in text


# ---- 에이전트 명령(공유 터미널) ----


async def test_run_command_returns_output_and_exit_codes(studio: SshStudio) -> None:
    terminals = studio.services.terminals
    terminal = await studio.ready()

    command = "echo first; echo 한글 둘째"
    ok = await terminals.run_command(terminal.id, command, timeout=WAIT)
    assert (ok.output, ok.exit_code, ok.timed_out, ok.interrupted) == (
        "first\n한글 둘째",
        0,
        False,
        False,
    )
    _clean(ok.output, command)

    failed = await terminals.run_command(terminal.id, "(exit 3)", timeout=WAIT)
    assert (failed.output, failed.exit_code) == ("", 3)

    command = "no_such_command_e2e"
    missing = await terminals.run_command(terminal.id, command, timeout=WAIT)
    assert missing.exit_code == 127
    assert missing.output.endswith(f"{command}: command not found"), missing.output
    assert "__SDS_" not in missing.output

    command = 'x=\'a b\'; printf \'<%s>\' "$x" \'c"d\' "$HOME" | sed "s|$HOME|~|"; echo'
    quoted = await terminals.run_command(terminal.id, command, timeout=WAIT)
    assert (quoted.output, quoted.exit_code) == ('<a b><c"d><~>', 0)
    _clean(quoted.output, command)

    command = "for i in 1 2; do\n  echo line$i\ndone"
    multi = await terminals.run_command(terminal.id, command, timeout=WAIT)
    assert (multi.output, multi.exit_code) == ("line1\nline2", 0)

    # 화면 폭(120)을 넘는 줄은 한 줄로, 많은 줄은 빠짐없이 돌려준다.
    wide = await terminals.run_command(terminal.id, "printf '%0300d\\n' 7", timeout=WAIT)
    assert wide.output == "0" * 299 + "7"
    many = await terminals.run_command(terminal.id, "seq 1 2000", timeout=WAIT)
    assert many.output.splitlines() == [str(i) for i in range(1, 2001)] and not many.truncated

    # 셸 상태(cd, 변수)는 다음 명령에 이어진다.
    await terminals.run_command(terminal.id, "mkdir -p sub && cd sub && E2E=kept", timeout=WAIT)
    state = await terminals.run_command(terminal.id, 'echo "${PWD##*/} $E2E"', timeout=WAIT)
    assert state.output == "sub kept"
    assert terminals.get(terminal.id).controller == "none"


async def test_agent_answers_a_prompt_of_a_running_command(studio: SshStudio) -> None:
    terminals = studio.services.terminals
    terminal = await studio.ready()
    pending = await terminals.run_command(
        terminal.id, 'read -r answer; echo "got:$answer"', timeout=2
    )
    assert pending.timed_out and pending.exit_code is None
    with pytest.raises(ConflictError):  # 끝나지 않은 명령이 있으면 다음 명령은 거부한다
        await terminals.run_command(terminal.id, "echo next", timeout=WAIT)
    await terminals.send_agent_input(terminal.id, "예스\n")
    await studio.wait_screen(terminal.id, "got:예스")
    after = await terminals.run_command(terminal.id, "echo next", timeout=WAIT)
    assert (after.output, after.exit_code) == ("next", 0)


# ---- ExecService (BatchMode, 키 인증) ----


async def test_exec_separates_streams_and_exit_codes(studio: SshStudio) -> None:
    run = studio.services.exec.run
    env = studio.environment_id
    result = await run(env, "echo out; echo 한글 에러 >&2; exit 4")
    assert (result.stdout, result.stderr, result.exit_code) == ("out\n", "한글 에러\n", 4)
    assert not result.timed_out and not result.truncated

    ok = await run(env, "echo 한글")
    assert (ok.stdout, ok.stderr, ok.exit_code) == ("한글\n", "", 0)

    missing = await run(env, "no_such_command_e2e")
    assert missing.exit_code == 127 and "command not found" in missing.stderr


async def test_exec_command_text_arrives_unmangled(studio: SshStudio) -> None:
    command = (
        "v='$HOME'; printf '[%s]' \"a  b\" 'c\"d' \"$v\" \\$HOME \"e;f\" 'g\\h' \"한글\" '`x`'"
        " %PATH% '*';"
        ' echo; echo "semi;colon"\necho "new line"'
    )
    result = await studio.services.exec.run(studio.environment_id, command)
    assert result.stderr == "" and result.exit_code == 0
    assert result.stdout == (
        '[a  b][c"d][$HOME][$HOME][e;f][g\\h][한글][`x`][%PATH%][*]\nsemi;colon\nnew line\n'
    )
    # 서버가 받은 명령 문자열이 제품이 넘긴 것과 한 글자도 다르지 않다.
    assert studio.server.sessions[-1].command == command


async def test_exec_stdin_with_openssh_key(studio: SshStudio, tmp_path: Path) -> None:
    data = bytes(range(256)) * 1024
    (tmp_path / "source.bin").write_bytes(data)
    result = await studio.services.exec.run(
        studio.environment_id, "cat > copy.bin", stdin_file=(str(tmp_path), "source.bin")
    )
    assert result.exit_code == 0 and studio.launches
    assert (studio.server.home / "copy.bin").read_bytes() == data


async def test_exec_runs_in_the_remote_cwd(studio: SshStudio) -> None:
    (studio.server.home / "작업 폴더").mkdir()
    result = await studio.services.exec.run(studio.environment_id, "pwd", cwd="작업 폴더")
    assert result.exit_code == 0 and result.stdout.endswith("/작업 폴더\n"), result
    assert studio.server.sessions[-1].command == "cd -- '작업 폴더' || exit 1\npwd"
    # 선행 `~/`는 원격 셸이 원격 홈(서버의 HOME)으로 확장한다.
    result = await studio.services.exec.run(studio.environment_id, "pwd", cwd="~/작업 폴더")
    assert result.exit_code == 0 and result.stdout.endswith("/작업 폴더\n"), result
    assert studio.server.sessions[-1].command == "cd -- ~/'작업 폴더' || exit 1\npwd"


@pytest.mark.parametrize("remote_family", ["posix", "cmd", "powershell"], indirect=True)
async def test_exec_does_not_run_the_command_when_the_remote_cwd_is_missing(
    studio: SshStudio,
) -> None:
    result = await studio.services.exec.run(studio.environment_id, "echo ran", cwd="no such dir")
    assert "ran" not in result.stdout, result
    assert result.exit_code not in (None, 0), result


# 이어 붙인 명령. cd가 성공하면 원격 cwd에 e2e_a, e2e_b를 만든다.
_COMPOUND = {
    "posix": "echo a > e2e_a; echo b > e2e_b",
    "cmd": "echo a> e2e_a & echo b> e2e_b",
    "powershell": "New-Item e2e_a\nNew-Item e2e_b",
}


@pytest.mark.parametrize("remote_family", ["posix", "cmd", "powershell"], indirect=True)
async def test_exec_runs_no_part_of_a_compound_command_when_the_remote_cwd_is_missing(
    studio: SshStudio,
) -> None:
    """`cd X && a; b`처럼 뒷부분(`b`)만 원격 홈에서 실행되는 일이 없어야 한다."""
    home = studio.server.home
    command = _COMPOUND[studio.server.shell.family]
    run = studio.services.exec.run
    missing = await run(studio.environment_id, command, cwd="no such dir")
    assert missing.exit_code not in (None, 0), missing
    assert not list(home.glob("e2e_*")), missing

    (home / "ok dir").mkdir()
    ran = await run(studio.environment_id, command, cwd="ok dir")
    assert ran.exit_code == 0, ran
    assert sorted(path.name for path in (home / "ok dir").iterdir()) == ["e2e_a", "e2e_b"]
    assert not list(home.glob("e2e_*")), ran


async def test_exec_timeout_kills_the_local_ssh_client(studio: SshStudio) -> None:
    before = studio.ssh_clients()
    started = time.monotonic()
    task = asyncio.create_task(
        studio.services.exec.run(studio.environment_id, "echo started; sleep 60", timeout=5)
    )
    # 원격 명령이 시작된 뒤의 ssh 클라이언트를 잡는다. 프로세스 생성은 알림이 없어 폴링한다.
    async with asyncio.timeout(WAIT):
        while not (clients := studio.ssh_clients(exclude=before)) or not studio.server.sessions:  # noqa: ASYNC110
            await asyncio.sleep(0.05)
    result = await task
    assert result.timed_out and result.exit_code is None
    assert time.monotonic() - started < 20
    assert len(clients) == 1 and not await studio.wait_gone(clients)
    # 서버는 클라이언트가 끊긴 것을 보고 원격 프로세스를 정리한다.
    (session,) = studio.server.sessions
    await asyncio.wait_for(session.finished.wait(), WAIT)
    assert session.client_gone and session.exit_status is None
    assert session.process and not await studio.wait_gone(session.process)


# ---- Windows 원격 셸(remote_shell: cmd/powershell) ----
# 서버 쪽 셸을 파이프로 띄운다. 실제 Win32-OpenSSH sshd는 PTY 세션을 ConPTY(UTF-8)로 띄우고
# PSReadLine을 쓰므로 되울림 모양과 코드 페이지가 다르다. exec는 sshd처럼 `-c`/`/c`로 실행한다.

_WINDOWS_EXEC = {
    "cmd": {
        "streams": "echo out& echo err 1>&2& exit /b 4",
        "korean": "echo 한글",
        "quoting": 'echo "a & b" %USERNAME%',
        "cwd": "cd",
    },
    "powershell": {
        "streams": "Write-Output out; [Console]::Error.WriteLine('err'); exit 4",
        "korean": "Write-Output 한글",
        "quoting": 'Write-Output "a`"b" \'c & d\' $env:USERNAME',
        "cwd": "(Get-Location).Path",
    },
}
_WINDOWS_QUOTING_OUTPUT = {
    "cmd": '"a & b" {user}\n',
    "powershell": 'a"b\nc & d\n{user}\n',
}
# (명령, 출력, exit code). 없는 명령의 출력은 OEM 코드 페이지라 확인하지 않는다.
_WINDOWS_RUN = {
    "cmd": [
        ("echo first& echo second", "first\nsecond", 0),
        ("cmd /c exit 3", "", 3),
        ("no_such_command_e2e", None, 9009),
    ],
    "powershell": [
        ("Write-Output first; Write-Output second", "first\nsecond", 0),
        ("cmd /c exit 3", "", 3),
        ("no_such_command_e2e", None, 1),
    ],
}


@pytest.mark.parametrize("remote_family", ["cmd", "powershell"], indirect=True)
async def test_windows_remote_shell_exec(studio: SshStudio) -> None:
    family = studio.server.shell.family
    commands = _WINDOWS_EXEC[family]
    run = studio.services.exec.run
    env = studio.environment_id

    streams = await run(env, commands["streams"])
    assert (streams.stdout, streams.stderr.strip(), streams.exit_code) == ("out\n", "err", 4)
    # 원격 셸이 OEM 코드 페이지로 출력해도 ExecService가 줄 단위로 되읽는다.
    korean = await run(env, commands["korean"])
    assert (korean.stdout, korean.exit_code) == ("한글\n", 0)
    quoting = await run(env, commands["quoting"])
    user = os.environ.get("USERNAME", "")
    assert quoting.stdout == _WINDOWS_QUOTING_OUTPUT[family].format(user=user), quoting
    assert studio.server.sessions[-1].command == commands["quoting"]

    workdir = studio.server.home / "작업 폴더"
    workdir.mkdir()
    in_cwd = await run(env, commands["cwd"], cwd=str(workdir))
    assert (in_cwd.stdout, in_cwd.exit_code) == (f"{workdir}\n", 0), in_cwd


@pytest.mark.parametrize("remote_family", ["cmd", "powershell"], indirect=True)
async def test_windows_remote_shell_run_command(studio: SshStudio) -> None:
    terminals = studio.services.terminals
    terminal = await studio.ready()
    for command, output, exit_code in _WINDOWS_RUN[studio.server.shell.family]:
        result = await terminals.run_command(terminal.id, command, timeout=WAIT)
        assert result.exit_code == exit_code and not result.timed_out, (command, result)
        assert "__SDS_" not in result.output, result
        if output is not None:  # 없는 명령의 오류 문구에는 명령 이름이 들어 있다
            assert result.output == output, (command, result)
            _clean(result.output, command)


# ---- 접속 실패 ----


async def test_connection_refused_ends_the_terminal_and_fails_exec(studio: SshStudio) -> None:
    environment_id = studio.add_host(port=studio.unused_port())
    terminals = studio.services.terminals
    terminal = await studio.open(environment_id)
    exited = await studio.wait_state(terminal.id, lambda t: t.status == "exited")
    assert exited.exit_code == 255
    assert "Connection refused" in terminals.read_output(terminal.id)
    with pytest.raises(ConflictError):
        await terminals.run_command(terminal.id, "echo hi", timeout=WAIT)

    started = time.monotonic()
    result = await studio.services.exec.run(environment_id, "echo hi")
    assert result.exit_code == 255 and not result.timed_out and result.stdout == ""
    assert "Connection refused" in result.stderr
    assert time.monotonic() - started < 20
    assert not studio.server.sessions


# ---- 종료 ----


async def test_closing_the_terminal_kills_ssh_and_the_remote_shell(studio: SshStudio) -> None:
    before = studio.ssh_clients()
    terminal = await studio.ready()
    clients = studio.ssh_clients(exclude=before)
    assert len(clients) == 1
    (session,) = studio.server.sessions
    await studio.services.terminals.close(terminal.id)
    assert not await studio.wait_gone(clients)
    await asyncio.wait_for(session.finished.wait(), WAIT)
    assert session.client_gone
    assert session.process and not await studio.wait_gone(session.process)


async def test_server_shutdown_ends_the_open_terminal(studio: SshStudio) -> None:
    before = studio.ssh_clients()
    terminal = await studio.ready()
    clients = studio.ssh_clients(exclude=before)
    await studio.server.aclose()
    exited = await studio.wait_state(terminal.id, lambda t: t.status == "exited")
    assert exited.exit_code == 255  # ssh: 원격이 연결을 닫음
    (session,) = studio.server.sessions
    assert session.process and not await studio.wait_gone(session.process)
    assert len(clients) == 1 and not await studio.wait_gone(clients)


# ---- 디스크 목록 (docs 5.4): 읽기 전용 조회 명령이 원격 셸에 그대로 도착한다 ----


async def test_disk_inventory_on_a_posix_remote(studio: SshStudio) -> None:
    inventory = await studio.services.disks.inventory(studio.environment_id)
    assert studio.server.sessions[-1].command == LINUX_COMMAND
    assert (inventory.machine, inventory.platform, inventory.version) == (
        studio.environment_id,
        "linux",
        1,
    )
    if sys.platform == "win32":
        # 원격 POSIX 셸이 Git Bash라 lsblk가 없다: 오류인 목록이 된다.
        assert inventory.error is not None and "lsblk" in inventory.error, inventory
        assert inventory.disks == []
        assert studio.services.disks.index_for(studio.environment_id) is None
    else:
        assert inventory.error is None or "lsblk" in inventory.error, inventory


@pytest.mark.parametrize("remote_family", ["powershell"], indirect=True)
async def test_disk_inventory_on_a_windows_remote(studio: SshStudio) -> None:
    inventory = await studio.services.disks.inventory(studio.environment_id)
    assert studio.server.sessions[-1].command == encoded_powershell(WINDOWS_SCRIPT)
    assert inventory.error is None, inventory
    assert inventory.platform == "windows"
    assert inventory.disks, inventory
    assert all(d.path == f"\\\\.\\PhysicalDrive{d.number}" for d in inventory.disks)
    # 이 기계의 부팅 디스크가 시스템 디스크로 보인다.
    assert any(d.system for d in inventory.disks), inventory
    index = studio.services.disks.index_for(studio.environment_id)
    assert index is not None
    boot = next(d for d in inventory.disks if d.system)
    assert index.system_reason(f"disk:{boot.number}") is not None


async def test_ssh_disk_query_rejects_stale_destination_before_spawn(studio: SshStudio) -> None:
    with pytest.raises(ConflictError) as caught:
        async with studio.services.disks.ssh_query_terminal(
            studio.environment_id, connection_version="previous"
        ):
            pytest.fail("unexpected SSH session")
    assert caught.value.code == "environment_changed"
    assert studio.server.sessions == []


@pytest.mark.parametrize("remote_family", ["posix", "powershell"], indirect=True)
@pytest.mark.parametrize("ssh_password", ["test-only disk query password"], indirect=True)
async def test_disk_inventory_with_password_in_private_ssh_terminal(
    studio: SshStudio, ssh_password: str
) -> None:
    disks = studio.services.disks
    first = await disks.inventory(studio.environment_id)
    assert first.error and "SSH 키 인증" in first.error

    version = studio.services.environments.get(studio.environment_id).connection_version
    assert version
    async with disks.ssh_query_terminal(studio.environment_id, connection_version=version) as (
        terminal,
        finish,
    ):
        assert studio.services.terminals.list() == []
        subscription = terminal.subscribe()
        output = ""
        sent = False
        async with asyncio.timeout(WAIT):
            async for event in subscription:
                if isinstance(event, OutputEvent):
                    output += event.data
                    if not sent and "password:" in output.lower():
                        await terminal.write_user_input(ssh_password + "\r")
                        sent = True
                if isinstance(event, StateEvent) and event.terminal.status == "exited":
                    assert event.terminal.exit_code == 0
                    break
        assert sent and ssh_password not in output
        succeeded = finish()

    inventory = await disks.inventory(studio.environment_id)
    assert inventory.version == first.version + 1
    if studio.server.shell.family == "posix" and sys.platform == "win32":
        assert not succeeded and inventory.error and "lsblk" in inventory.error
    else:
        assert succeeded and inventory.error is None
        assert any(disk.system for disk in inventory.disks)
    assert studio.server.sessions[-1].term_type is None


@pytest.mark.parametrize("ssh_password", ["test-only disk query password"], indirect=True)
async def test_password_disk_query_rejects_a_changed_host_key(studio: SshStudio) -> None:
    studio.trust_other_host_key()
    disks = studio.services.disks
    async with disks.ssh_query_terminal(studio.environment_id) as (terminal, finish):
        subscription = terminal.subscribe()
        async with asyncio.timeout(WAIT):
            async for event in subscription:
                if isinstance(event, OutputEvent):
                    assert "password:" not in event.data.lower()
                if isinstance(event, StateEvent) and event.terminal.status == "exited":
                    assert event.terminal.exit_code == 255
                    break
        assert not finish()
    assert studio.server.sessions == []
