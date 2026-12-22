"""실제 셸을 PTY에서 띄워 세션 기본 동작을 확인한다(셸마다 한 번씩)."""

from __future__ import annotations

import asyncio
import ctypes
import os
import re
import shutil
import sys
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from ssd_studio.errors import ConflictError, NotFoundError
from ssd_studio.models import Environment, LaunchSpec
from ssd_studio.terminal import OutputEvent, StateEvent
from ssd_studio.terminal.screen import strip_ansi

if TYPE_CHECKING:
    from conftest import Harness, ProcessProbe, ShellCase


async def test_echo_round_trip_with_korean_text(harness: Harness, shell: ShellCase) -> None:
    terminal = await harness.open(shell, workspace_id="ws1")
    assert terminal.status == "running" and terminal.exit_code is None
    assert terminal.environment == shell.environment and terminal.workspace_id == "ws1"
    assert harness.notifications, "생성 시 알림이 와야 한다"

    await harness.service.write_user_input(terminal.id, shell.say("hello_", "world") + "\r")
    await harness.wait_screen(terminal.id, "hello_world")
    await harness.service.write_user_input(terminal.id, shell.say("한글_", "입출력 확인") + "\r")
    text = await harness.wait_screen(terminal.id, "한글_입출력 확인")
    assert "�" not in text
    assert harness.service.get(terminal.id).controller == "user"


async def test_resize_is_seen_by_the_shell(harness: Harness, shell: ShellCase) -> None:
    terminal = await harness.ready(shell)
    harness.service.resize(terminal.id, 97, 33)
    seen = ""
    for _ in range(5):  # 크기 변경이 자식에게 전달되는 데 시간이 걸릴 수 있다
        seen = (await harness.service.run_command(terminal.id, shell.columns, timeout=60)).output
        if seen.strip() == "97":
            break
    assert seen.strip() == "97"


async def test_exit_code_is_detected_and_session_stays_until_closed(
    harness: Harness, shell: ShellCase
) -> None:
    terminal = await harness.ready(shell)
    before = len(harness.notifications)
    await harness.service.write_user_input(terminal.id, "exit 7\r")
    exited = await harness.wait_state(terminal.id, lambda t: t.status == "exited")
    assert exited.exit_code == 7
    assert len(harness.notifications) > before

    # 끝난 세션도 닫기 전까지 목록에 남고 출력을 읽을 수 있다.
    assert [t.status for t in harness.service.list()] == ["exited"]
    assert "ready_mark" in harness.service.read_output(terminal.id)
    with pytest.raises(ConflictError) as raised:
        await harness.service.write_user_input(terminal.id, "x")
    assert raised.value.code == "terminal_exited"

    await harness.service.close(terminal.id)
    with pytest.raises(NotFoundError):
        harness.service.get(terminal.id)


async def test_late_subscriber_gets_scrollback_replay(harness: Harness, shell: ShellCase) -> None:
    terminal = await harness.ready(shell)
    subscription = harness.service.subscribe(terminal.id)
    try:
        first = await asyncio.wait_for(subscription.get(), 10)
        replay = await asyncio.wait_for(subscription.get(), 10)
    finally:
        subscription.close()
    assert isinstance(first, StateEvent) and first.terminal.id == terminal.id
    assert isinstance(replay, OutputEvent)
    assert "ready_mark" in strip_ansi(replay.data)


async def test_close_kills_the_child_process_tree(
    harness: Harness, shell: ShellCase, procs: ProcessProbe
) -> None:
    terminal = await harness.ready(shell)
    await harness.service.write_user_input(terminal.id, shell.child + "\r")
    text = await harness.wait_screen(terminal.id, "CHILD_PID ")
    found = re.search(r"CHILD_PID (\d+)", text)
    assert found is not None, text
    child = int(found.group(1))
    assert await asyncio.to_thread(procs.alive, child, linux=shell.linux_pids)

    await harness.service.close(terminal.id)
    assert await asyncio.to_thread(procs.wait_dead, child, linux=shell.linux_pids)
    assert harness.service.list() == []


async def test_windows_close_reaps_child_missed_by_taskkill(
    harness: Harness, shells: dict[str, ShellCase], procs: ProcessProbe, monkeypatch
) -> None:
    if sys.platform != "win32":
        pytest.skip("Windows Job 전용")
    from ssd_studio.terminal import pty_windows

    terminal = await harness.ready(shells["powershell"])
    # Start a child outside the console. Simulate taskkill missing it during enumeration.
    command = (
        "$p = Start-Process ping.exe -ArgumentList '-n 30 127.0.0.1' "
        "-WindowStyle Hidden -PassThru; Write-Output ('JOB_' + 'PID ' + $p.Id)"
    )
    await harness.service.write_user_input(terminal.id, command + "\r")
    text = await harness.wait_screen(terminal.id, "JOB_PID ")
    found = re.search(r"JOB_PID (\d+)", text)
    assert found is not None, text
    child = int(found.group(1))
    assert await asyncio.to_thread(procs.alive, child)
    monkeypatch.setattr(pty_windows, "_kill_tree", lambda pid: None)
    await harness.service.close(terminal.id)
    assert await asyncio.to_thread(procs.wait_dead, child, timeout=5)


async def test_launch_spec_cwd_and_env_are_applied(
    harness: Harness, shell: ShellCase, tmp_path: Path
) -> None:
    workdir = tmp_path / "sds_cwd_check"
    workdir.mkdir()
    spec = replace(shell.spec, cwd=str(workdir), env={"SDS_TEST_VALUE": "값_42"})
    terminal = await harness.open_spec(shell.environment, spec)
    commands = {
        "posix": 'echo "$SDS_TEST_VALUE|$TERM|$(pwd)"',
        "powershell": '"$env:SDS_TEST_VALUE|$((Get-Location).Path)"',
        "cmd": "echo %SDS_TEST_VALUE%^|%CD%",
    }
    result = await harness.service.run_command(terminal.id, commands[shell.family], timeout=90)
    assert result.exit_code == 0
    if shell.name == "wsl":
        # WSL은 Windows 환경 변수를 넘기지 않는다(WSLENV 설정 대상). 작업 디렉터리만 확인한다.
        assert result.output.endswith("/sds_cwd_check")
        assert "|xterm-256color|" in result.output
    else:
        assert result.output.startswith("값_42|")
        assert result.output.rstrip("\\/").endswith("sds_cwd_check")
    if shell.name == "gitbash":
        assert "|xterm-256color|" in result.output


async def test_unset_env_keeps_protected_variables_out_of_the_shell(
    harness: Harness, shell: ShellCase, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 서버 프로세스의 환경에 Provider API 키가 들어 있는 상황
    monkeypatch.setenv("SDS_SECRET_KEY", "leaked-secret")
    monkeypatch.setenv("SDS_EXPLICIT", "inherited")
    monkeypatch.setenv("SDS_KEPT", "kept-value")
    # WSL에는 WSLENV에 적힌 변수만 넘어간다. 셋 다 넘기게 해 두고 빠지는지 본다.
    forwarded = ["SDS_SECRET_KEY/u", "SDS_EXPLICIT", "SDS_KEPT", os.environ.get("WSLENV", "")]
    monkeypatch.setenv("WSLENV", ":".join(item for item in forwarded if item))
    spec = replace(
        shell.spec,
        env={"SDS_EXPLICIT": "explicit"},
        # Windows에서는 이름의 대소문자가 달라도 같은 변수다.
        unset_env=(
            "sds_secret_key" if sys.platform == "win32" else "SDS_SECRET_KEY",
            "SDS_EXPLICIT",
            "SDS_NOT_SET",
        ),
    )
    terminal = await harness.open_spec(shell.environment, spec)
    probes = {
        "posix": 'echo "s=[$SDS_SECRET_KEY] e=[$SDS_EXPLICIT] k=[$SDS_KEPT] w=[$WSLENV]"',
        "powershell": (
            '"s=[$env:SDS_SECRET_KEY] e=[$env:SDS_EXPLICIT] k=[$env:SDS_KEPT] w=[$env:WSLENV]"'
        ),
        "cmd": "echo s=[%SDS_SECRET_KEY%] e=[%SDS_EXPLICIT%] k=[%SDS_KEPT%] w=[%WSLENV%]",
    }
    probe = await harness.service.run_command(terminal.id, probes[shell.family], timeout=90)
    assert "leaked-secret" not in probe.output
    # env에 명시한 값은 unset_env에 있어도 남고, 다른 변수는 그대로 상속된다.
    assert "e=[explicit] k=[kept-value]" in probe.output, probe.output
    forwarded_now = probe.output.rsplit("w=[", 1)[1]
    assert "SDS_SECRET_KEY" not in forwarded_now and "SDS_KEPT" in forwarded_now

    # 환경 전체를 출력해도(모델이 `env`/`set`을 실행하는 경우) 값이 보이지 않는다.
    dumps = {"posix": "env", "powershell": "cmd /c set", "cmd": "set"}
    dump = await harness.service.run_command(terminal.id, dumps[shell.family], timeout=90)
    assert "kept-value" in dump.output and not dump.truncated
    assert "leaked-secret" not in dump.output
    assert "leaked-secret" not in harness.service.read_output(terminal.id, lines=5000)


def test_windows_environment_keeps_names_as_written(monkeypatch: pytest.MonkeyPatch) -> None:
    if sys.platform != "win32":
        pytest.skip("Windows 전용")
    from ssd_studio.terminal import pty_windows

    inherited = {
        "Path": "C:\\bin",
        "http_proxy": "http://proxy",
        "Api_Key": "secret",
        "Shared": "inherited",
        "term": "dumb",
        "WSLENV": "API_KEY/u:http_proxy",
    }
    monkeypatch.setattr(pty_windows, "_inherited_environment", lambda: dict(inherited))
    spec = LaunchSpec(["bash"], "posix", env={"SHARED": "explicit"}, unset_env=("API_KEY",))
    env = pty_windows._build_environment(spec)
    assert env == {
        "Path": "C:\\bin",
        "http_proxy": "http://proxy",  # 대소문자를 구분하는 자식(Git Bash, WSL)을 위해 그대로 둔다
        "SHARED": "explicit",  # 대소문자만 다른 상속분과 겹치지 않는다
        "TERM": "xterm-256color",
        "WSLENV": "http_proxy",
    }
    assert pty_windows._search_path(env) == "C:\\bin"
    assert pty_windows._environment_block(env).startswith("http_proxy=http://proxy\0Path=")
    plain = pty_windows._build_environment(LaunchSpec(["cmd"], "cmd"))
    assert plain == inherited


async def test_lowercase_inherited_variable_reaches_git_bash_unchanged(
    harness: Harness, shells: dict[str, ShellCase]
) -> None:
    if sys.platform != "win32" or "gitbash" not in shells:
        pytest.skip("Windows의 Git Bash 전용")
    # os.environ은 이름을 대문자로 바꾸므로 프로세스 환경에 직접 소문자 이름으로 넣는다.
    kernel32 = ctypes.WinDLL("kernel32")
    kernel32.SetEnvironmentVariableW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p]
    assert kernel32.SetEnvironmentVariableW("sds_lower_proxy", "http://proxy.example")
    try:
        terminal = await harness.open(shells["gitbash"])
    finally:
        kernel32.SetEnvironmentVariableW("sds_lower_proxy", None)
    probe = 'echo "l=[$sds_lower_proxy] u=[$SDS_LOWER_PROXY]"'
    result = await harness.service.run_command(terminal.id, probe, timeout=90)
    assert result.output == "l=[http://proxy.example] u=[]"


async def test_ssh_client_runs_in_the_pty_and_its_exit_is_reported(harness: Harness) -> None:
    """sshd가 없어 접속은 확인하지 못한다. ssh 클라이언트 실행과 종료 감지만 본다."""
    ssh = shutil.which("ssh")
    if ssh is None:
        pytest.skip("ssh 클라이언트 없음")
    environment = Environment(id="ssh:test", kind="ssh", label="SSH test", location="remote")
    spec = LaunchSpec(
        [ssh, "-tt", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", "-p", "1", "--", "127.0.0.1"],
        "posix",
    )
    terminal = await harness.open_spec(environment, spec)
    assert terminal.environment.location == "remote"
    exited = await harness.wait_state(terminal.id, lambda t: t.status == "exited", timeout=60)
    assert exited.exit_code == 255  # 접속 실패 시 ssh의 exit code
    assert harness.service.read_output(terminal.id).strip()  # ssh의 오류 메시지가 보인다
    with pytest.raises(ConflictError) as raised:
        await harness.service.run_command(terminal.id, "echo hi")
    assert raised.value.code == "terminal_exited"
