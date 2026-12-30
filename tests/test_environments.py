from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest
from pydantic import ValidationError

from ssd_studio.errors import InvalidRequestError, NotFoundError
from ssd_studio.models import ShellFamily
from ssd_studio.services import environments as environments_module
from ssd_studio.services.environments import (
    EnvironmentService,
    SshHostSpec,
    _with_remote_cwd,
    find_cmd,
    find_git_bash,
    find_posix_bash,
    find_powershell,
    parse_ssh_config,
    parse_wsl_list,
)
from ssd_studio.services.events import EventBus

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="Windows 전용")


def test_parse_wsl_list_utf16() -> None:
    raw = "\ufeffdocker-desktop\r\nUbuntu\r\nUbuntu-22.04\r\n\r\n".encode("utf-16-le")
    assert parse_wsl_list(raw) == ["Ubuntu", "Ubuntu-22.04"]


def test_parse_wsl_list_utf8_and_noise() -> None:
    raw = b"Debian\ndocker-desktop-data\nWindows Subsystem for Linux has no distributions\n"
    assert parse_wsl_list(raw) == ["Debian"]


@windows_only
def test_detects_windows_shells(environments: EnvironmentService) -> None:
    by_id = {env.id: env for env in environments.list()}
    assert by_id["powershell"].kind == "powershell"
    assert by_id["cmd"].detail.lower().endswith("cmd.exe")
    assert all(env.location == "local" for env in by_id.values() if env.kind != "wsl")


@windows_only
def test_detects_git_bash_not_wsl_launcher(environments: EnvironmentService) -> None:
    found = find_git_bash()
    if found is None:
        pytest.skip("Git for Windows가 없다")
    bash, msystem = found
    assert Path(bash).parts[-2:] == ("bin", "bash.exe")
    system_root = os.environ.get("SYSTEMROOT", r"C:\Windows").lower()
    assert not bash.lower().startswith(system_root)
    assert msystem in ("MINGW64", "CLANGARM64", "MINGW32")
    env = environments.get("gitbash")
    assert env.detail == bash
    known = Path(r"D:\Program Files\Git\bin\bash.exe")
    if known.is_file():  # 이 저장소 개발 머신의 설치 위치
        assert Path(bash) == known


@windows_only
def test_detects_wsl_distros(environments: EnvironmentService, need_env) -> None:
    need_env("wsl:Ubuntu")
    env = environments.get("wsl:Ubuntu")
    assert env.kind == "wsl" and env.location == "wsl"
    assert not any(e.id.startswith("wsl:docker-desktop") for e in environments.list())


def test_unknown_environment(environments: EnvironmentService) -> None:
    with pytest.raises(NotFoundError):
        environments.get("nope")
    with pytest.raises(NotFoundError):
        environments.terminal_launch("ssh:missing", None)


def test_ssh_host_crud_and_environment(environments: EnvironmentService, events: EventBus) -> None:
    host = environments.create_ssh_host(
        SshHostSpec(name="랩 서버", host="lab.example", port=2222, user="tester")
    )
    env = environments.get(f"ssh:{host.id}")
    assert env.kind == "ssh" and env.location == "remote"
    assert f"ssh:{host.id}" in {e.id for e in environments.list()}
    assert environments.shell_family(f"ssh:{host.id}") == "posix"

    updated = environments.update_ssh_host(
        host.id, SshHostSpec(name="n", host="10.0.0.5", remote_shell="powershell")
    )
    assert updated.port == 22 and updated.user is None
    assert environments.shell_family(f"ssh:{host.id}") == "powershell"
    environments.delete_ssh_host(host.id)
    assert environments.list_ssh_hosts() == []
    with pytest.raises(NotFoundError):
        environments.delete_ssh_host(host.id)
    with pytest.raises(NotFoundError):
        environments.update_ssh_host(host.id, SshHostSpec(name="n", host="h"))


@pytest.mark.parametrize(
    ("change", "notified"),
    [
        ({"name": "renamed"}, False),
        ({"host": "10.0.0.6"}, True),
        ({"port": 2200}, True),
        ({"user": "root"}, True),
        ({"identity_file": "other_key"}, True),
        ({"remote_shell": "powershell"}, True),
    ],
)
def test_host_listener_only_for_connection_changes(
    environments: EnvironmentService, change: dict[str, object], notified: bool
) -> None:
    base = {"name": "n", "host": "10.0.0.5", "user": "me", "identity_file": "key"}
    host = environments.create_ssh_host(SshHostSpec.model_validate(base))
    calls: list[str] = []
    environments.add_host_listener(calls.append)
    environments.update_ssh_host(host.id, SshHostSpec.model_validate(base))  # 그대로
    assert calls == []
    environments.update_ssh_host(host.id, SshHostSpec.model_validate({**base, **change}))
    assert calls == ([f"ssh:{host.id}"] if notified else [])
    calls.clear()
    environments.delete_ssh_host(host.id)  # 지우면 언제나
    assert calls == [f"ssh:{host.id}"]


@pytest.mark.parametrize(
    "fields",
    [
        {"host": "-oProxyCommand=calc"},
        {"host": "evil host"},
        {"host": "a\nb"},
        {"host": "user@host"},
        {"user": "-l"},
        {"user": "two words"},
        {"user": "tab\tname"},
        {"identity_file": "-F/tmp/x"},
        {"identity_file": "a\x00b"},
        {"port": 0},
        {"port": 70000},
        {"name": ""},
        {"unknown": 1},
    ],
)
def test_ssh_host_validation_rejects(fields: dict[str, object]) -> None:
    base: dict[str, object] = {"name": "n", "host": "example.com"}
    with pytest.raises(ValidationError):
        SshHostSpec.model_validate({**base, **fields})


def test_ssh_host_validation_accepts_reasonable_values() -> None:
    spec = SshHostSpec(
        name=" 서버 ",
        host="fe80::1%eth0",
        user="DOMAIN\\me",
        identity_file=r"C:\Users\John Doe\.ssh\id_ed25519",
    )
    assert spec.name == "서버"
    assert SshHostSpec(name="n", host="h", user="", identity_file="").user is None


def test_ssh_launch_specs(environments: EnvironmentService) -> None:
    ssh = environments._local().ssh
    if ssh is None:
        pytest.skip("ssh 클라이언트가 없다")
    host = environments.create_ssh_host(
        SshHostSpec(name="n", host="lab", port=2200, user="me", identity_file="key file")
    )
    env, spec = environments.terminal_launch(f"ssh:{host.id}", "ignored")
    assert env.id == f"ssh:{host.id}"
    interactive = [ssh, "-tt", "-o", "NumberOfPasswordPrompts=5"]
    assert spec.argv == [*interactive, "-p", "2200", "-i", "key file", "-l", "me", "--", "lab"]
    assert spec.cwd is None and spec.shell_family == "posix"

    plain = environments.create_ssh_host(SshHostSpec(name="p", host="alias"))
    _, spec = environments.terminal_launch(f"ssh:{plain.id}", None)
    assert spec.argv == [*interactive, "--", "alias"]  # 기본 포트는 넘기지 않는다(ssh_config 존중)

    exec_spec = environments.exec_launch(f"ssh:{host.id}", "ls -la", "/srv/my dir")
    assert exec_spec.argv[:5] == [ssh, "-o", "BatchMode=yes", "-o", "ConnectTimeout=15"]
    assert exec_spec.argv[-3:] == ["--", "lab", "cd -- '/srv/my dir' || exit 1\nls -la"]
    assert "StrictHostKeyChecking=no" not in exec_spec.argv

    _, query = environments.ssh_disk_query_launch(env.id, "lsblk")
    _, transfer = environments.deployment_launch(env.id, "sh", terminal=True)
    common = {
        "StrictHostKeyChecking=yes",
        "ClearAllForwardings=yes",
        "ForwardAgent=no",
        "ControlPath=none",
        "ForwardX11=no",
        "PermitLocalCommand=no",
        "ConnectTimeout=15",
    }

    def options(argv: list[str]) -> set[str]:
        return {argv[i + 1] for i, arg in enumerate(argv) if arg == "-o"}

    assert query.argv[1] == "-T"
    assert options(query.argv) == common | {"BatchMode=no"}
    assert transfer.argv[1] == "-tt"
    assert options(transfer.argv) == common | {
        "BatchMode=yes",
        "PreferredAuthentications=publickey",
        "RemoteCommand=none",
        "ServerAliveInterval=10",
        "ServerAliveCountMax=3",
    }


_PS_CD = (
    "try{{Set-Location -LiteralPath {path} -ErrorAction Stop}}"
    "catch{{[Console]::Error.WriteLine($_.Exception.Message);exit 1}}; "
)


# cd 실패 시 `&&`처럼 첫 문장만 건너뛰지 않고 셸을 끝내야 한다. 복합 명령의 뒷부분(`; b`, `|| b`,
# 다음 줄, cmd의 `& b`)이 원격 홈에서 실행되면 안 된다.
@pytest.mark.parametrize(
    ("remote_shell", "command", "cwd", "expected"),
    [
        ("posix", "ls", "/srv/my dir", "cd -- '/srv/my dir' || exit 1\nls"),
        ("posix", "make clean; rm -rf out", "/b", "cd -- /b || exit 1\nmake clean; rm -rf out"),
        ("posix", "a || b", "/b", "cd -- /b || exit 1\na || b"),
        ("posix", "a\nb", "/b", "cd -- /b || exit 1\na\nb"),
        # 선행 `~/`는 원격 홈으로 확장되게 인용 밖에 둔다. `~user`는 확장하지 않는다.
        ("posix", "ls", "~/my proj", "cd -- ~/'my proj' || exit 1\nls"),
        ("posix", "ls", "~", "cd -- ~ || exit 1\nls"),
        ("posix", "ls", "~root/x", "cd -- '~root/x' || exit 1\nls"),
        # Set-Location 실패는 종료 오류가 아니므로 -ErrorAction Stop이 없으면 명령이 실행된다.
        # 명령 안의 trap이 그 오류를 잡지 못하게 try/catch에서 끝낸다.
        ("powershell", "ls", "/srv/my dir", _PS_CD.format(path="'/srv/my dir'") + "ls"),
        ("powershell", "a; b\nc", "/b", _PS_CD.format(path="'/b'") + "a; b\nc"),
        ("cmd", "ls", "/srv/my dir", 'cd /d "/srv/my dir" || exit /b 1 & ls'),
        ("cmd", "a & b", "/b", "cd /d /b || exit /b 1 & a & b"),
        ("cmd", "a || b", "/b", "cd /d /b || exit /b 1 & a || b"),
    ],
)
def test_ssh_exec_stops_when_the_remote_cwd_fails(
    environments: EnvironmentService,
    remote_shell: ShellFamily,
    command: str,
    cwd: str,
    expected: str,
) -> None:
    if environments._local().ssh is None:
        pytest.skip("ssh 클라이언트가 없다")
    host = environments.create_ssh_host(
        SshHostSpec(name="n", host="lab", remote_shell=remote_shell)
    )
    spec = environments.exec_launch(f"ssh:{host.id}", command, cwd)
    assert spec.argv[-1] == expected and spec.shell_family == remote_shell


# sshd는 cmd에 `cmd /c <한 줄>`로 넘기므로 둘째 줄부터는 조용히 버려진다. 작업 디렉터리의
# NUL·줄바꿈은 cd 줄을 끊어 뒤를 명령으로 실행시킬 수 있다.
@pytest.mark.parametrize(
    ("remote_shell", "command", "cwd"),
    [
        ("cmd", "echo a\necho b", None),
        ("cmd", "echo a\r\necho b", "/b"),
        ("cmd", "echo a\recho b", None),
        ("cmd", "dir", "C:\\x\r\ndel /q *"),
        ("posix", "ls", "/b\x00c"),
        ("posix", "ls", "/b\nrm -rf ~"),
        ("powershell", "ls", "a\rb"),
    ],
)
def test_ssh_exec_rejects_lines_the_remote_shell_would_misread(
    environments: EnvironmentService, remote_shell: ShellFamily, command: str, cwd: str | None
) -> None:
    host = environments.create_ssh_host(
        SshHostSpec(name="n", host="lab", remote_shell=remote_shell)
    )
    with pytest.raises(InvalidRequestError):
        environments.exec_launch(f"ssh:{host.id}", command, cwd)


def test_ssh_cmd_exec_accepts_a_trailing_newline(environments: EnvironmentService) -> None:
    if environments._local().ssh is None:
        pytest.skip("ssh 클라이언트가 없다")
    host = environments.create_ssh_host(SshHostSpec(name="n", host="lab", remote_shell="cmd"))
    assert environments.exec_launch(f"ssh:{host.id}", "dir\r\n", None).argv[-1] == "dir"


@pytest.mark.parametrize("cwd", ["/tmp/a\x00b", "/tmp/a\nb", "~/a\rb"])
def test_local_exec_rejects_nul_and_newlines_in_cwd(
    environments: EnvironmentService, cwd: str
) -> None:
    local = [env.id for env in environments.list() if env.location != "remote"]
    if not local:
        pytest.skip("로컬 셸이 없다")
    for environment_id in local:
        with pytest.raises(InvalidRequestError):
            environments.exec_launch(environment_id, "echo", cwd)


# 원격 셸 대신 같은 종류의 로컬 셸로 실제로 실행해 본다. 표식을 만드는 뒷부분이 실행되지
# 않아야 한다. 각 명령은 cd가 성공하면 `m_b`를 만든다(대조군으로 확인한다).
_COMPOUND: dict[ShellFamily, list[str]] = {
    "posix": [
        "echo a > m_a; echo b > m_b",
        "false || echo b > m_b",
        "true && echo b > m_b",
        "echo a > m_a\necho b > m_b",
        "echo a > m_a & wait; echo b > m_b",
    ],
    "cmd": [
        "echo a> m_a & echo b> m_b",
        "dir m_none >nul 2>&1 || echo b> m_b",
        "echo a> m_a && echo b> m_b",
    ],
    "powershell": [
        "New-Item m_a; New-Item m_b",
        "New-Item m_a\nNew-Item m_b",
        # 같은 범위의 trap은 앞 문장(Set-Location)의 종료 오류도 잡아 다음 문장으로 넘어간다.
        "trap { continue }; New-Item m_b",
    ],
}
_COMMAND_VAR = "SSD_TEST_REMOTE_COMMAND"


def _run_like_sshd(
    family: ShellFamily, remote: str, cwd: Path
) -> subprocess.CompletedProcess[bytes]:
    """원격 sshd처럼 `<셸> -c <명령>`(cmd는 `/c`)으로 실행한다. 프로세스 cwd가 원격 홈 역할이다."""
    argv: list[str] | str
    env: dict[str, str] | None = None
    if family == "posix":
        if sys.platform == "win32":
            git_bash = find_git_bash()
            shell = git_bash[0] if git_bash else None
        else:
            shell = find_posix_bash()
        if shell is None:
            pytest.skip("POSIX 셸이 없다")
        # MSYS가 인수를 다시 해석(glob, 따옴표)하지 않게 환경 변수로 넘겨 그대로 평가한다.
        argv = [shell, "-c", f'eval "${_COMMAND_VAR}"']
        env = {**os.environ, _COMMAND_VAR: remote}
    elif family == "powershell":
        powershell = find_powershell()
        if powershell is None:
            pytest.skip("PowerShell이 없다")
        argv = [powershell[0], "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", remote]
    else:
        if sys.platform != "win32":
            pytest.skip("Windows 전용")
        # Win32-OpenSSH처럼 한 줄을 `cmd /c`에 넘긴다. 명령줄 문자열을 그대로 쓴다(argv 인용 없음).
        argv = f'"{find_cmd()}" /d /c "{remote}"'
    return subprocess.run(argv, cwd=cwd, env=env, capture_output=True, timeout=60, check=False)


@pytest.mark.parametrize(
    ("family", "command"),
    [(family, command) for family, commands in _COMPOUND.items() for command in commands],
)
def test_remote_cwd_failure_runs_no_part_of_a_compound_command(
    family: ShellFamily, command: str, tmp_path: Path
) -> None:
    home = tmp_path / "home"
    (home / "exists").mkdir(parents=True)
    missing = _run_like_sshd(family, _with_remote_cwd(family, command, "no such dir"), home)
    assert missing.returncode != 0, missing
    assert sorted(path.name for path in home.iterdir()) == ["exists"], missing

    ran = _run_like_sshd(family, _with_remote_cwd(family, command, "exists"), home)
    assert (home / "exists" / "m_b").is_file(), ran
    assert sorted(path.name for path in home.iterdir()) == ["exists"], ran


@windows_only
def test_local_launch_specs(environments: EnvironmentService, need_env, tmp_path: Path) -> None:
    _, spec = environments.terminal_launch("powershell", str(tmp_path))
    assert spec.argv[1:] == ["-NoLogo"] and spec.cwd == str(tmp_path)
    assert spec.shell_family == "powershell"
    _, spec = environments.terminal_launch("cmd", None)
    assert spec.shell_family == "cmd" and spec.cwd == str(Path.home())
    with pytest.raises(InvalidRequestError):
        environments.terminal_launch("cmd", str(tmp_path / "missing"))
    with pytest.raises(InvalidRequestError):
        environments.exec_launch("cmd", "echo a\necho b", None)

    need_env("gitbash")
    _, spec = environments.terminal_launch("gitbash", str(tmp_path))
    assert spec.argv[1:] == ["--login", "-i"]
    assert spec.env["CHERE_INVOKING"] == "1" and spec.env["MSYSTEM"]
    assert spec.shell_family == "posix"


@windows_only
def test_wsl_launch_specs(environments: EnvironmentService, need_env, tmp_path: Path) -> None:
    need_env("wsl:Ubuntu")
    # cwd는 `wsl --cd`가 아니라 셸 안에서 바꾼다(없는 경로면 시작하지 않는다).
    _, spec = environments.terminal_launch("wsl:Ubuntu", str(tmp_path))
    assert spec.argv[1:6] == ["-d", "Ubuntu", "--cd", "~", "--exec"]
    assert spec.argv[-2:] == ["sh", str(tmp_path)]
    _, spec = environments.terminal_launch("wsl:Ubuntu", None)
    assert spec.argv[1:] == ["-d", "Ubuntu", "--cd", "~"]  # 기본 셸 그대로
    exec_spec = environments.exec_launch("wsl:Ubuntu", "uname -a", None)
    assert exec_spec.argv[1:] == ["-d", "Ubuntu", "--cd", "~", "--exec", "bash", "-lc", "uname -a"]
    assert exec_spec.env == {"WSL_UTF8": "1"}
    exec_spec = environments.exec_launch("wsl:Ubuntu", "uname -a", "/tmp")
    assert exec_spec.argv[-3].endswith("\nuname -a") and exec_spec.argv[-2:] == ["bash", "/tmp"]
    for bad in ("relative/dir", "~other", str(tmp_path / "missing")):
        with pytest.raises(InvalidRequestError):
            environments.terminal_launch("wsl:Ubuntu", bad)


# --- 산출물 터미널 (docs 9.3) ---


def test_ssh_command_terminal_spec(environments: EnvironmentService) -> None:
    ssh = environments._local().ssh
    if ssh is None:
        pytest.skip("ssh 클라이언트가 없다")
    host = environments.create_ssh_host(
        SshHostSpec(name="n", host="lab", port=2200, user="me", identity_file="key file")
    )
    env, spec = environments.command_terminal_launch(f"ssh:{host.id}", "./run 'a b'", "/srv/x y")
    assert env.id == f"ssh:{host.id}" and spec.shell_family == "posix" and spec.cwd is None
    # -tt로 터미널을 주고 BatchMode를 쓰지 않는다: 비밀번호·호스트 키 확인을 사용자가 입력한다.
    assert spec.argv == [
        ssh,
        "-tt",
        "-p",
        "2200",
        "-i",
        "key file",
        "-l",
        "me",
        "--",
        "lab",
        "cd -- '/srv/x y' || exit 1\n./run 'a b'",
    ]
    assert not any("BatchMode" in arg for arg in spec.argv)
    _, spec = environments.command_terminal_launch(f"ssh:{host.id}", "ls", None)
    assert spec.argv[-2:] == ["lab", "ls"]  # cwd가 없으면 로그인 폴더

    win = environments.create_ssh_host(SshHostSpec(name="w", host="win", remote_shell="cmd"))
    _, spec = environments.command_terminal_launch(f"ssh:{win.id}", "dir & ver", "C:\\work")
    assert spec.shell_family == "cmd"
    assert spec.argv[-1] == "cd /d C:\\work || exit /b 1 & dir & ver"
    with pytest.raises(InvalidRequestError):
        environments.command_terminal_launch(f"ssh:{win.id}", "dir\nver", None)
    pwsh = environments.create_ssh_host(SshHostSpec(name="p", host="ps", remote_shell="powershell"))
    _, spec = environments.command_terminal_launch(f"ssh:{pwsh.id}", "Get-Date", "/srv")
    # 원격 PowerShell에도 네이티브 명령의 종료 코드를 되살리는 에필로그를 붙인다.
    epilogue = environments_module._PS_EPILOGUE
    assert spec.argv[-1] == _PS_CD.format(path="'/srv'") + f"Get-Date\n{epilogue}"


@windows_only
def test_local_command_terminal_specs(
    environments: EnvironmentService, need_env, tmp_path: Path
) -> None:
    env, spec = environments.command_terminal_launch("powershell", "Read-Host x\nexit 3", None)
    assert env.id == "powershell" and spec.shell_family == "powershell"
    # 프로필을 읽고(-NoProfile 없음) 프롬프트에 답할 수 있다(-NonInteractive 없음).
    assert spec.argv[1:3] == ["-NoLogo", "-Command"]
    assert spec.argv[3] == f"Read-Host x\nexit 3\n{environments_module._PS_EPILOGUE}"
    assert "-NonInteractive" not in spec.argv and "-NoProfile" not in spec.argv
    assert spec.cwd == str(Path.home())
    # 작업 폴더가 있으면 프로필이 바꿨을 수 있는 위치를 되돌린다(실패하면 실행하지 않고 1).
    _, spec = environments.command_terminal_launch("powershell", "Get-Location", str(tmp_path))
    assert spec.argv[3].startswith(_PS_CD.format(path=f"'{tmp_path}'") + "Get-Location\n")

    _, spec = environments.command_terminal_launch("cmd", "echo a & exit /b 4", str(tmp_path))
    assert spec.shell_family == "cmd" and spec.cwd == str(tmp_path)
    # ExecService처럼 명령을 환경 변수로 넘기지만 코드페이지를 바꾸지 않는다.
    assert spec.argv[1:] == ["/d", "/v:off", "/s", "/c", "%SSD_STUDIO_EXEC%"]
    assert "chcp" not in " ".join(spec.argv) and "chcp" not in spec.env["SSD_STUDIO_EXEC"]
    assert spec.env["SSD_STUDIO_EXEC"].endswith('/d /s /c ^"echo a ^& exit /b 4^"')
    with pytest.raises(InvalidRequestError):
        environments.command_terminal_launch("cmd", "echo a\necho b", None)
    with pytest.raises(InvalidRequestError):
        environments.command_terminal_launch("cmd", "echo", str(tmp_path / "missing"))

    need_env("gitbash")
    _, spec = environments.command_terminal_launch("gitbash", "ls | wc -l", str(tmp_path))
    assert spec.argv[1:] == ["--login", "-c", "ls | wc -l"] and spec.shell_family == "posix"
    assert spec.env["CHERE_INVOKING"] == "1" and spec.env["MSYSTEM"]


@windows_only
def test_wsl_command_terminal_spec(environments: EnvironmentService, need_env) -> None:
    need_env("wsl:Ubuntu")
    _, spec = environments.command_terminal_launch("wsl:Ubuntu", "uname -a", "/tmp")
    # ExecService와 같다: 셸 안에서 cd하고 실패하면 명령을 실행하지 않는다.
    assert spec.argv == environments.exec_launch("wsl:Ubuntu", "uname -a", "/tmp").argv
    assert spec.argv[-3].endswith("\nuname -a") and spec.argv[-2:] == ["bash", "/tmp"]


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX 전용")
def test_posix_command_terminal_spec(environments: EnvironmentService, tmp_path: Path) -> None:
    _, spec = environments.command_terminal_launch("bash", "ls | wc -l", str(tmp_path))
    assert spec.argv[1:] == ["--login", "-c", "ls | wc -l"] and spec.cwd == str(tmp_path)


async def test_refresh_publishes_event(environments: EnvironmentService, events: EventBus) -> None:
    with events.subscribe() as sub:
        await environments.refresh()
        assert (await anext(sub))["type"] == "environments_changed"


async def test_refresh_does_not_block_readers(
    environments: EnvironmentService, monkeypatch: pytest.MonkeyPatch
) -> None:
    # `wsl -l` 같은 느린 탐지 중에도 이벤트 루프의 list()/get()은 이전 결과를 바로 돌려준다.
    before = environments.list()
    started, release = threading.Event(), threading.Event()
    detected = environments_module.detect_local()

    def slow_detect():
        started.set()
        release.wait(10)
        return detected

    monkeypatch.setattr(environments_module, "detect_local", slow_detect)
    task = asyncio.create_task(environments.refresh())
    try:
        assert await asyncio.to_thread(started.wait, 5)
        assert [env.id for env in environments.list()] == [env.id for env in before]
        if before:
            assert environments.get(before[0].id) == before[0]
        assert not task.done()
    finally:
        release.set()
    assert [env.id for env in await task] == [env.id for env in before]


def test_protected_env_goes_into_every_launch_spec(environments: EnvironmentService) -> None:
    assert environments.protected_env == ()
    environments.set_protected_env(["OPENAI_API_KEY", "ANTHROPIC_API_KEY", "OPENAI_API_KEY"])
    expected = ("OPENAI_API_KEY", "ANTHROPIC_API_KEY")
    assert environments.protected_env == expected
    ids = [env.id for env in environments.list()]
    if environments._local().ssh is not None:
        ids.append(f"ssh:{environments.create_ssh_host(SshHostSpec(name='n', host='lab')).id}")
    for environment_id in ids:
        _, spec = environments.terminal_launch(environment_id, None)
        assert spec.unset_env == expected, environment_id
        assert environments.exec_launch(environment_id, "echo", None).unset_env == expected
        _, spec = environments.command_terminal_launch(environment_id, "echo", None)
        assert spec.unset_env == expected, environment_id

    for bad in (["BAD NAME"], ["1X"], ["A=B"], [""], ["OK", "x-y"], [None]):
        with pytest.raises(InvalidRequestError):
            environments.set_protected_env(bad)  # pyright: ignore[reportArgumentType]
    assert environments.protected_env == expected  # 실패하면 이전 목록을 유지한다
    environments.set_protected_env([])
    assert environments.protected_env == ()


def test_parse_ssh_config(tmp_path: Path) -> None:
    ssh_dir = tmp_path / ".ssh"
    (ssh_dir / "conf.d").mkdir(parents=True)
    (ssh_dir / "conf.d" / "extra").write_text("Host included\n  HostName 10.1.1.1\n")
    config = ssh_dir / "config"
    config.write_text(
        "# 주석\n"
        "Include conf.d/*\n"
        "Host *\n  User everyone\n"
        "Host lab lab-alias\n"
        "  HostName lab.example.com\n"
        "  User=tester\n"
        "  Port 2222\n"
        '  IdentityFile "~/.ssh/my key"\n'
        "Host !negated *.wild\n  User nobody\n"
        "Match host foo\n  User matched\n"
        "Host -bad\n",
        encoding="utf-8",
    )
    hosts = {h.name: h for h in parse_ssh_config(config)}
    assert set(hosts) == {"included", "lab", "lab-alias"}
    lab = hosts["lab"]
    assert lab.host == "lab" and lab.hostname == "lab.example.com"
    assert lab.user == "tester" and lab.port == 2222
    assert lab.identity_file == "~/.ssh/my key"
    assert hosts["included"].hostname == "10.1.1.1" and hosts["included"].port == 22
    assert parse_ssh_config(tmp_path / "missing") == []


@windows_only
def test_local_powershell_command_terminal_moves_to_the_absolute_folder(
    environments: EnvironmentService, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 상대 작업 폴더는 서버의 현재 폴더 기준 절대 경로로 바꿔 넘긴다. 프로필이 위치를 바꿔도 같다.
    (tmp_path / "out dir").mkdir()
    monkeypatch.chdir(tmp_path)
    _, spec = environments.command_terminal_launch("powershell", "Get-Location", "out dir")
    target = str(tmp_path / "out dir")
    assert spec.cwd == target
    assert spec.argv[3] == (
        _PS_CD.format(path=f"'{target}'") + f"Get-Location\n{environments_module._PS_EPILOGUE}"
    )
