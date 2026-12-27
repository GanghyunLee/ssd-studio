"""산출물 터미널(docs 9.3): 실제 PTY(Windows는 ConPTY)에서 명령 한 줄을 실행하고 끝나는 프로세스의
종료 코드가 `Terminal.exit_code`가 된다. 실행 명세는 제품의 `EnvironmentService`가 만든 그대로다.

POSIX의 종료 코드 전달은 `tests/terminal/test_session.py`의 가짜 PTY로도 확인한다. SSH는
`tests/integration/test_ssh_e2e.py`의 루프백 SSH 서버에서 확인한다.
"""

from __future__ import annotations

import asyncio
import re
import sys
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path

import pytest

from ssd_studio.models import Terminal
from ssd_studio.services.environments import EnvironmentService
from ssd_studio.services.shell import quote_powershell
from ssd_studio.terminal import StateEvent, TerminalService
from ssd_studio.terminal.integration import powershell_init

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="Windows 전용")
WAIT = 60.0

INTEGRATED_SHELLS = [
    (
        "powershell",
        "Write-Output ('record-' + $PID); cmd /c exit 7",
        "Write-Output ('armed-' + 'now'); Start-Sleep -Seconds 45",
    ),
    ("gitbash", 'printf "%s%s\\n" record- "$$"; (exit 7)', "printf '%s%s\\n' armed- now; sleep 45"),
    ("bash", 'printf "%s%s\\n" record- "$$"; (exit 7)', "printf '%s%s\\n' armed- now; sleep 45"),
    (
        "wsl:Ubuntu",
        'printf "%s%s\\n" record- "$$"; (exit 7)',
        "printf '%s%s\\n' armed- now; sleep 45",
    ),
]


@pytest.fixture
async def terminals(environments: EnvironmentService) -> AsyncIterator[TerminalService]:
    service = TerminalService(
        environments.terminal_launch,
        resolve_command_launch=environments.command_terminal_launch,
    )
    try:
        yield service
    finally:
        await service.aclose()


@pytest.fixture
async def integrated_terminals(environments: EnvironmentService) -> AsyncIterator[TerminalService]:
    service = TerminalService(
        environments.terminal_launch,
        resolve_command_launch=environments.command_terminal_launch,
        resolve_integration=environments.integrated_terminal_launch,
    )
    try:
        yield service
    finally:
        await service.aclose()


@windows_only
async def test_powershell_history_does_not_start_a_command(
    integrated_terminals: TerminalService, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    history = tmp_path / "history.txt"
    history.write_text("Write-Output previous\n", encoding="utf-8")

    def init(scope: str, *, artifact: bool) -> str:
        # Reproduce PSReadLine 2.0's history callback on the first read even on newer versions.
        setup = r"""
Set-PSReadLineOption -HistorySavePath @history@ -AddToHistoryHandler { $false }
$global:testReadLine = (Get-Item Function:PSConsoleHostReadLine).ScriptBlock
$global:testHistoryLoaded = $false
function global:PSConsoleHostReadLine {
    if (-not $global:testHistoryLoaded) {
        $global:testHistoryLoaded = $true
        $options = Get-PSReadLineOption
        $saved = Get-Content -LiteralPath $options.HistorySavePath
        if ($saved -eq 'Write-Output previous') {
            try { $null = $options.AddToHistoryHandler.Invoke($saved) }
            finally { [Console]::WriteLine('history-loaded') }
        }
    }
    & $global:testReadLine
}
"""
        return setup.replace("@history@", quote_powershell(str(history))) + powershell_init(
            scope, artifact=artifact
        )

    monkeypatch.setattr("ssd_studio.services.environments.powershell_init", init)
    service = integrated_terminals
    terminal = await service.create("powershell", cwd=str(tmp_path))
    async with asyncio.timeout(WAIT):
        await _wait_screen(service, terminal.id, "history-loaded")
    assert service.get(terminal.id).shell_command is None
    result = await service.run_command(terminal.id, "Write-Output ('first-' + 'ok')", timeout=WAIT)
    assert result.exit_code == 0 and result.output == "first-ok"

    subscription = service.subscribe(terminal.id)
    try:
        await service.write_user_input(terminal.id, "Write-Output ('user-' + 'ok')\r")
        async with asyncio.timeout(WAIT):
            async for event in subscription:
                if not isinstance(event, StateEvent):
                    continue
                command = event.terminal.shell_command
                if command and command.source == "user" and command.status == "completed":
                    assert command.exit_code == 0
                    break
            else:
                raise AssertionError(service.read_output(terminal.id))
    finally:
        subscription.close()
    assert "user-ok" in service.read_output(terminal.id)
    assert history.read_text(encoding="utf-8") == "Write-Output previous\n"


async def _wait_ready(service: TerminalService, terminal_id: str) -> Terminal:
    subscription = service.subscribe(terminal_id)
    try:
        async with asyncio.timeout(WAIT):
            async for event in subscription:
                if isinstance(event, StateEvent) and event.terminal.artifact_ready:
                    return event.terminal
    finally:
        subscription.close()
    raise AssertionError(service.read_output(terminal_id))


@pytest.mark.parametrize(
    ("environment_id", "command"), [(env, cmd) for env, cmd, _ in INTEGRATED_SHELLS]
)
async def test_persistent_artifact_retains_shell_pid_and_scrollback(
    integrated_terminals: TerminalService,
    need_env,
    tmp_path: Path,
    environment_id: str,
    command: str,
) -> None:
    need_env(environment_id)
    service = integrated_terminals
    terminal = await service.create(
        environment_id, command=command, cwd=str(tmp_path), artifact_id="run"
    )
    assert terminal.artifact_rerun == "same_tab", service.read_output(terminal.id)
    before = await _wait_ready(service, terminal.id)
    assert before.artifact_run and before.artifact_run.exit_code == 7
    first = re.findall(r"(?m)^record-(\d+)$", service.read_output(terminal.id))
    assert len(first) == 1
    rerun = service.rerun_artifact(terminal.id)
    assert rerun.id == terminal.id and rerun.created_at == terminal.created_at
    after = await _wait_ready(service, terminal.id)
    assert after.artifact_run and after.artifact_run.exit_code == 7
    assert after.artifact_run.id != before.artifact_run.id
    assert re.findall(r"(?m)^record-(\d+)$", service.read_output(terminal.id)) == first * 2


@pytest.mark.parametrize(
    ("environment_id", "sleep"), [(env, sleep) for env, _, sleep in INTEGRATED_SHELLS]
)
async def test_persistent_artifact_ctrl_c_returns_to_the_shell(
    integrated_terminals: TerminalService,
    need_env,
    tmp_path: Path,
    environment_id: str,
    sleep: str,
) -> None:
    need_env(environment_id)
    service = integrated_terminals
    terminal = await service.create(
        environment_id, command=sleep, cwd=str(tmp_path), artifact_id="sleep"
    )
    assert terminal.artifact_rerun == "same_tab", service.read_output(terminal.id)
    async with asyncio.timeout(WAIT):
        await _wait_screen(service, terminal.id, "armed-now")
    await service.write_user_input(terminal.id, "\x03")
    after = await _wait_ready(service, terminal.id)
    assert (
        after.status == "running"
        and after.artifact_run
        and after.artifact_run.status == "cancelled"
    )


async def _finish(
    terminals: TerminalService,
    environment_id: str,
    command: str,
    cwd: Path,
    answer: Callable[[TerminalService, str], Awaitable[None]] | None = None,
) -> tuple[Terminal, str]:
    """산출물 터미널을 열고 끝날 때까지 기다린다. (끝난 상태, 화면 글)."""
    terminal = await terminals.create(
        environment_id, cwd=str(cwd), title="artifact", command=command, artifact_id="a1"
    )
    subscription = terminals.subscribe(terminal.id)
    try:
        async with asyncio.timeout(WAIT):
            if answer is not None:
                await answer(terminals, terminal.id)
            async for event in subscription:
                if isinstance(event, StateEvent) and event.terminal.status == "exited":
                    return event.terminal, terminals.read_output(terminal.id)
    except TimeoutError:
        text = terminals.read_output(terminal.id)
        raise AssertionError(f"{WAIT}초 안에 끝나지 않았다:\n{text}") from None
    finally:
        subscription.close()
    raise AssertionError("구독이 끝났다")


async def _wait_screen(terminals: TerminalService, terminal_id: str, needle: str) -> None:
    subscription = terminals.subscribe(terminal_id)
    try:
        while needle not in terminals.read_output(terminal_id):
            if await subscription.get() is None:
                return
    finally:
        subscription.close()


@windows_only
@pytest.mark.parametrize(
    ("command", "code"),
    [
        ("Write-Output ('a' + 'b'); exit 3", 3),
        # 실패한 네이티브 명령의 종료 코드를 에필로그가 되살린다(5.1의 -Command는 1로 뭉갠다).
        ("Write-Output ('a' + 'b'); cmd /c exit 5", 5),
        ("Write-Output ('a' + 'b')", 0),
        # 큰따옴표와 여러 줄은 셸 문법 그대로 전달된다.
        ('$x = "a"; Write-Output "$($x)b"; exit 4', 4),
        ("Write-Output ('a' + 'b')\nexit 9", 9),
    ],
)
async def test_powershell_exit_codes(
    terminals: TerminalService, tmp_path: Path, command: str, code: int
) -> None:
    finished, text = await _finish(terminals, "powershell", command, tmp_path)
    assert finished.exit_code == code, text
    assert "ab" in text and finished.artifact_id == "a1"


@windows_only
async def test_powershell_artifact_can_prompt_the_user(
    terminals: TerminalService, tmp_path: Path
) -> None:
    async def answer(service: TerminalService, terminal_id: str) -> None:
        await _wait_screen(service, terminal_id, "name")
        await service.write_user_input(terminal_id, "kim\r")

    finished, text = await _finish(
        terminals,
        "powershell",
        "$n = Read-Host 'name'; Write-Output ('hello-' + $n); exit 2",
        tmp_path,
        answer,
    )
    assert finished.exit_code == 2 and "hello-kim" in text, text


@windows_only
@pytest.mark.parametrize(("command", "code"), [("echo a^b & exit /b 4", 4), ("echo a^b", 0)])
async def test_cmd_exit_codes(
    terminals: TerminalService, tmp_path: Path, command: str, code: int
) -> None:
    finished, text = await _finish(terminals, "cmd", command, tmp_path)
    assert finished.exit_code == code, text
    assert "ab" in text


@windows_only
async def test_cmd_artifact_expands_variables(terminals: TerminalService, tmp_path: Path) -> None:
    # 안쪽 cmd가 %VAR%를 평소대로 확장한다(바깥 cmd의 한 번 확장은 전달 변수에만 쓰인다).
    finished, text = await _finish(terminals, "cmd", "echo [%PATH%]", tmp_path)
    assert finished.exit_code == 0, text
    assert "%PATH%" not in text and "system32" in text.lower(), text


@windows_only
async def test_powershell_artifact_starts_in_its_folder(
    terminals: TerminalService, tmp_path: Path
) -> None:
    folder = tmp_path / "작업 폴더"
    folder.mkdir()
    finished, text = await _finish(
        terminals, "powershell", "Write-Output ('at-' + (Split-Path -Leaf (Get-Location)))", folder
    )
    assert finished.exit_code == 0 and "at-작업 폴더" in text, text


@windows_only
async def test_cmd_artifact_runs_in_its_folder(terminals: TerminalService, tmp_path: Path) -> None:
    (tmp_path / "marker 파일.txt").write_text("x", encoding="utf-8")
    finished, text = await _finish(terminals, "cmd", 'if exist "marker*" exit /b 6', tmp_path)
    assert finished.exit_code == 6, text


async def test_posix_shell_exit_codes(
    terminals: TerminalService, environments: EnvironmentService, need_env, tmp_path: Path
) -> None:
    environment_id = "gitbash" if sys.platform == "win32" else "bash"
    need_env(environment_id)
    (tmp_path / "in-folder.txt").write_text("x", encoding="utf-8")
    finished, text = await _finish(
        terminals, environment_id, "ls | sed 's/^/seen-/'; echo a''b; exit 7", tmp_path
    )
    assert finished.exit_code == 7, text
    # 작업 폴더에서 실행했고 파이프가 셸 문법대로 동작한다.
    assert "seen-in-folder.txt" in text and "ab" in text


@windows_only
async def test_wsl_exit_codes(
    terminals: TerminalService, environments: EnvironmentService, tmp_path: Path
) -> None:
    wsl = next((env.id for env in environments.list() if env.kind == "wsl"), None)
    if wsl is None:
        pytest.skip("WSL 배포판이 없다")
    finished, text = await _finish(terminals, wsl, "echo a''b; pwd; exit 8", tmp_path)
    assert finished.exit_code == 8, text
    assert "ab" in text
