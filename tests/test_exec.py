"""실제 셸로 실행한다. 없는 환경은 건너뛴다."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import uuid
from pathlib import Path

import pytest

from ssd_studio.errors import InvalidRequestError, NotFoundError
from ssd_studio.models import ExecResult, LaunchSpec
from ssd_studio.services._proc import NO_WINDOW, child_env, decode_output
from ssd_studio.services.environments import EnvironmentService
from ssd_studio.services.exec import ExecService

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="Windows 전용")
KOREAN = "한글 출력 테스트"


@pytest.fixture
def executor(environments: EnvironmentService) -> ExecService:
    return ExecService(environments)


async def test_wsl_directory_uses_selected_mount_mapping(
    executor: ExecService, environments: EnvironmentService, monkeypatch: pytest.MonkeyPatch
) -> None:
    def deploy(environment_id, command):
        assert environment_id == "wsl:Dev"
        assert "cd -P -- '/alias $(test)'" in command
        assert "wslpath -a -w" in command
        return None, LaunchSpec(["probe"], "posix")

    result = ExecResult(exit_code=0, stdout="/vol/d/repo\nD:\\repo\n", stderr="", duration_ms=1)

    async def run(spec, **kwargs):
        assert spec.argv == ["probe"]
        assert kwargs["timeout"] == 15
        return result

    monkeypatch.setattr(environments, "deployment_launch", deploy)
    monkeypatch.setattr(executor, "run_spec", run)
    for cwd in ("/alias $(test)", r"\\wsl$\Other\alias $(test)"):
        assert await executor.resolve_wsl_cwd("wsl:Dev", cwd) == ("/vol/d/repo", r"D:\repo")
    result.truncated = True
    with pytest.raises(InvalidRequestError):
        await executor.resolve_wsl_cwd("wsl:Dev", "/alias $(test)")


def test_decode_output_handles_oem_code_page() -> None:
    assert decode_output("가나\r\n".encode()) == "가나\n"
    if sys.platform == "win32":
        mixed = "한글\r\n".encode("cp949") + "둘째\r\n".encode()
        assert decode_output(mixed) == "한글\n둘째\n"
    # 출력 상한에서 잘린 UTF-8 꼬리는 버린다
    assert decode_output("abc가".encode()[:-1], partial_tail=True) == "abc"


@windows_only
async def test_powershell(executor: ExecService, tmp_path: Path) -> None:
    result = await executor.run(
        "powershell",
        f"Write-Output '{KOREAN}'; [Console]::Error.WriteLine('에러'); (Get-Location).Path; exit 3",
        cwd=str(tmp_path),
    )
    assert result.exit_code == 3
    assert result.stdout.splitlines() == [KOREAN, str(tmp_path)]
    assert result.stderr.strip() == "에러"
    assert not result.timed_out and not result.truncated


@windows_only
async def test_powershell_native_exit_code_and_quotes(executor: ExecService) -> None:
    result = await executor.run("powershell", 'Write-Output "a `"b`" c"; cmd /c exit 5')
    assert result.stdout == 'a "b" c\n'
    assert result.exit_code == 5
    failed = await executor.run("powershell", "Get-Item C:\\definitely\\missing\\path")
    assert failed.exit_code == 1 and "missing" in failed.stderr
    ok = await executor.run("powershell", "cmd /c exit 5; Write-Output after")
    assert ok.exit_code == 0


@windows_only
async def test_cmd(executor: ExecService, tmp_path: Path) -> None:
    result = await executor.run(
        "cmd",
        f'echo {KOREAN}& echo "a & b"& echo err 1>&2& cd& exit /b 4',
        cwd=str(tmp_path),
    )
    assert result.exit_code == 4
    assert result.stdout.splitlines() == [KOREAN, '"a & b"', str(tmp_path)]
    assert result.stderr.strip() == "err"


@windows_only
async def test_cmd_expands_variables_and_runs_children_in_utf8(executor: ExecService) -> None:
    result = await executor.run(
        "cmd", 'echo %USERNAME%|findstr . & powershell -NoProfile -Command "Write-Output 둘째"'
    )
    lines = result.stdout.splitlines()
    assert lines[0] and "%" not in lines[0]
    assert lines[1] == "둘째"


async def test_git_bash(executor: ExecService, need_env, tmp_path: Path) -> None:
    need_env("gitbash")
    result = await executor.run(
        "gitbash", f"echo '{KOREAN}'; echo oops >&2; pwd -W; exit 7", cwd=str(tmp_path)
    )
    assert result.exit_code == 7
    lines = result.stdout.splitlines()
    assert lines[0] == KOREAN
    assert Path(lines[1]) == tmp_path
    assert result.stderr.strip() == "oops"


async def test_wsl(executor: ExecService, need_env, tmp_path: Path) -> None:
    need_env("wsl:Ubuntu")
    result = await executor.run(
        "wsl:Ubuntu", f"echo '{KOREAN}'; echo oops >&2; pwd; exit 9", cwd=str(tmp_path)
    )
    assert result.exit_code == 9
    lines = result.stdout.splitlines()
    assert lines[0] == KOREAN
    assert lines[1].startswith("/mnt/") and lines[1].endswith(tmp_path.name)
    assert result.stderr.strip() == "oops"


@windows_only
async def test_timeout_kills_process_tree(executor: ExecService) -> None:
    marker = f"ssd-studio-test-{uuid.uuid4().hex}"
    started = time.monotonic()
    result = await executor.run(
        "cmd",
        f'powershell -NoProfile -Command "Start-Sleep 60 # {marker}"',
        timeout=3,
    )
    assert result.timed_out and result.exit_code is None
    assert time.monotonic() - started < 20
    assert not _processes_with(marker)


async def test_background_child_does_not_hang(executor: ExecService, need_env) -> None:
    need_env("gitbash")
    started = time.monotonic()
    result = await executor.run("gitbash", "sleep 60 & echo started")
    assert result.stdout.strip() == "started" and result.exit_code == 0
    assert time.monotonic() - started < 20


@windows_only
async def test_output_cap(environments: EnvironmentService) -> None:
    executor = ExecService(environments, max_output_bytes=1000)
    result = await executor.run("powershell", "Write-Output ('x' * 5000); exit 0")
    assert result.truncated
    assert len(result.stdout.encode()) <= 1000
    assert result.exit_code == 0


async def test_invalid_requests(executor: ExecService) -> None:
    with pytest.raises(NotFoundError):
        await executor.run("nope", "echo")
    env_id = "cmd" if sys.platform == "win32" else "bash"
    with pytest.raises(InvalidRequestError):
        await executor.run(env_id, "   ")
    with pytest.raises(InvalidRequestError):
        await executor.run(env_id, "echo hi", timeout=0)


@pytest.mark.parametrize("env_id", ["powershell", "cmd", "gitbash", "bash"])
async def test_missing_local_cwd_is_rejected_before_running(
    executor: ExecService, need_env, tmp_path: Path, env_id: str
) -> None:
    need_env(env_id)
    marker = tmp_path / "ran.txt"
    with pytest.raises(InvalidRequestError):
        await executor.run(env_id, f"echo x > '{marker}'", cwd=str(tmp_path / "missing"))
    assert not marker.exists()


async def test_missing_wsl_cwd_does_not_run_the_command(executor: ExecService, need_env) -> None:
    need_env("wsl:Ubuntu")
    result = await executor.run("wsl:Ubuntu", "echo ran", cwd="/no/such/dir")
    assert "ran" not in result.stdout
    assert result.exit_code == 1
    assert "/no/such/dir" in result.stderr


@pytest.fixture
def korean_dir(tmp_path: Path) -> str:
    path = tmp_path / "한글 dir"
    path.mkdir()
    return str(path)


@pytest.mark.parametrize("cwd", ["~/../..", "WINDOWS"])
async def test_wsl_cwd_forms(executor: ExecService, need_env, korean_dir: str, cwd: str) -> None:
    need_env("wsl:Ubuntu")
    target = korean_dir if cwd == "WINDOWS" else cwd
    result = await executor.run("wsl:Ubuntu", 'echo "$# $PWD"', cwd=target)
    assert result.exit_code == 0, result
    expected = "/" if cwd != "WINDOWS" else "/한글 dir"
    assert result.stdout.strip().startswith("0 /") and result.stdout.strip().endswith(expected)


@windows_only
def test_wsl_terminal_starts_in_cwd_or_not_at_all(
    environments: EnvironmentService, need_env, tmp_path: Path
) -> None:
    need_env("wsl:Ubuntu")
    # 대화형 셸 명세를 표준 입력으로 돌려 본다.
    _, spec = environments.terminal_launch("wsl:Ubuntu", str(tmp_path))
    ok = subprocess.run(
        spec.argv, input=b"pwd\n", capture_output=True, timeout=60, creationflags=NO_WINDOW
    )
    assert ok.returncode == 0, ok
    assert decode_output(ok.stdout).splitlines()[-1].endswith(tmp_path.name)
    _, spec = environments.terminal_launch("wsl:Ubuntu", "/no/such/dir")
    bad = subprocess.run(
        spec.argv, input=b"echo ran\n", capture_output=True, timeout=60, creationflags=NO_WINDOW
    )
    assert bad.returncode == 1 and b"ran" not in bad.stdout
    assert b"/no/such/dir" in bad.stderr


def test_child_env_drops_protected_names() -> None:
    base = {"PATH": "p", "SECRET": "s", "KEEP": "inherited", "WSLENV": "SECRET/u:PATH/l:OTHER"}
    # 명시한 env가 우선하고, WSLENV에서도 보호 대상 이름만 빠진다.
    assert child_env({"KEEP": "explicit"}, ("SECRET", "KEEP"), base=base) == {
        "PATH": "p",
        "KEEP": "explicit",
        "WSLENV": "PATH/l:OTHER",
    }
    assert child_env({}, ("SECRET",), base={"WSLENV": "SECRET/p", "A": "1"}) == {"A": "1"}
    assert child_env({}, (), base=base) == base
    assert child_env({}, (), base={"SDS_TOKEN": "token", "WSLENV": "SDS_TOKEN/u:OTHER"}) == {
        "WSLENV": "OTHER",
    }
    if sys.platform == "win32":
        folded = child_env({"path": "n"}, ("secret",), base=base)
        assert folded == {"path": "n", "KEEP": "inherited", "WSLENV": "PATH/l:OTHER"}


@pytest.mark.parametrize("env_id", ["powershell", "cmd", "gitbash", "bash", "wsl:Ubuntu"])
async def test_protected_env_is_invisible_in_shells(
    environments: EnvironmentService, need_env, monkeypatch: pytest.MonkeyPatch, env_id: str
) -> None:
    need_env(env_id)
    secret, visible = f"secret-{uuid.uuid4().hex}", f"visible-{uuid.uuid4().hex}"
    monkeypatch.setenv("SSD_TEST_SECRET", secret)
    monkeypatch.setenv("SSD_TEST_VISIBLE", visible)
    if env_id.startswith("wsl:"):
        # WSLENV에 올린 변수만 WSL로 넘어간다. 보호 대상은 여기서도 빠져야 한다.
        inherited = os.environ.get("WSLENV")
        names = "SSD_TEST_SECRET/u:SSD_TEST_VISIBLE/u"
        monkeypatch.setenv("WSLENV", f"{names}:{inherited}" if inherited else names)
    environments.set_protected_env(["SSD_TEST_SECRET"])
    listing = {
        "powershell": 'Get-ChildItem Env: | ForEach-Object { "$($_.Name)=$($_.Value)" }',
        "cmd": "set",
    }.get(env_id, "env")
    result = await ExecService(environments).run(env_id, listing)
    assert result.exit_code == 0, result
    assert f"SSD_TEST_VISIBLE={visible}" in result.stdout  # 목록 자체는 제대로 나온다
    assert secret not in result.stdout and "SSD_TEST_SECRET" not in result.stdout


def _processes_with(marker: str) -> list[str]:
    """명령줄에 marker가 든 프로세스. 조회 명령 자체에는 marker를 넣지 않는다."""
    query = (
        "Get-CimInstance Win32_Process | Select-Object ProcessId, CommandLine "
        "| ConvertTo-Json -Compress"
    )
    output = subprocess.run(
        ["powershell", "-NoProfile", "-Command", query],
        capture_output=True,
        check=True,
        creationflags=NO_WINDOW,
    ).stdout
    processes = json.loads(decode_output(output))
    return [p["CommandLine"] for p in processes if marker in (p.get("CommandLine") or "")]
