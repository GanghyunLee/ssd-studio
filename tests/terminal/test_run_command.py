"""공유 명령 실행(`run_command`)과 입력 중재를 실제 셸에서 확인한다(셸마다 한 번씩)."""

from __future__ import annotations

import asyncio
import sys
from typing import TYPE_CHECKING

import pytest

from ssd_studio.errors import ConflictError, InvalidRequestError
from ssd_studio.models import CommandResult
from ssd_studio.terminal import session as session_module
from ssd_studio.terminal.session import AgentState

if TYPE_CHECKING:
    from conftest import Harness, ShellCase

# 감싸는 줄의 흔적. 결과에 하나라도 보이면 되울림이나 표식이 샌 것이다.
WRAPPER_TRACES = ("__SDS", "printf", "eval ", "Invoke-Expression", "errorlevel", "$__sds")


def assert_clean(result: CommandResult) -> None:
    for trace in WRAPPER_TRACES:
        assert trace not in result.output, f"{trace!r} 누출: {result.output!r}"
    assert not (result.timed_out or result.interrupted or result.truncated)


async def test_exit_codes_and_output_isolation(harness: Harness, shell: ShellCase) -> None:
    # 셸이 준비되기를 기다리지 않는다. 미리 입력한 줄은 셸이 뜬 뒤에 읽힌다.
    terminal = await harness.open(shell)

    async def run(command: str) -> CommandResult:
        return await harness.service.run_command(terminal.id, command, timeout=90)

    ok = await run(shell.say("alpha_", "beta"))
    assert (ok.output, ok.exit_code) == ("alpha_beta", 0)
    assert_clean(ok)

    failed = await run(shell.fail3)
    assert (failed.output, failed.exit_code) == ("", 3)

    # 앞 명령의 실패 코드가 남아 다음 결과에 섞이지 않는다.
    korean = await run(shell.say("한글_", "출력"))
    assert (korean.output, korean.exit_code) == ("한글_출력", 0)
    assert_clean(korean)

    missing = await run("nosuchcmd_zzz_42")
    assert missing.exit_code == shell.missing_code
    assert "nosuchcmd_zzz_42" in missing.output
    assert_clean(missing)

    assert harness.service.get(terminal.id).controller == "none"
    assert harness.service.get(terminal.id).agent_command is None


async def test_output_longer_than_the_screen(harness: Harness, shell: ShellCase) -> None:
    terminal = await harness.open(shell, cols=100, rows=24)
    many = {
        "posix": "for i in $(seq 1 300); do echo $i; done",
        "powershell": "1..300",
        "cmd": "for /l %i in (1,1,300) do @echo %i",
    }[shell.family]
    result = await harness.service.run_command(terminal.id, many, timeout=90)
    assert result.exit_code == 0
    assert result.output.split("\n") == [str(number) for number in range(1, 301)]

    # 화면 폭보다 긴 줄은 한 줄로 돌려준다.
    wide = {
        "posix": "printf 'w%.0s' $(seq 1 250); echo",
        "powershell": "'w' * 250",
        "cmd": "powershell -NoProfile -Command \"Write-Host ('w' * 250)\"",
    }[shell.family]
    result = await harness.service.run_command(terminal.id, wide, timeout=90)
    assert result.output == "w" * 250
    assert_clean(result)


async def test_narrow_terminal_still_finds_markers(harness: Harness, shell: ShellCase) -> None:
    # 표식보다 좁은 화면: 되울림과 표식이 여러 줄로 나뉘어 그려진다.
    terminal = await harness.open(shell, cols=16, rows=10)
    result = await harness.service.run_command(terminal.id, shell.say("narrow_", "ok"), timeout=90)
    assert (result.output, result.exit_code) == ("narrow_ok", 0)
    failed = await harness.service.run_command(terminal.id, shell.fail3, timeout=90)
    assert failed.exit_code == 3


async def test_resize_between_commands_keeps_output_clean(
    harness: Harness, shell: ShellCase
) -> None:
    """폭이 바뀌면 셸 쪽 화면이 다시 배치된다. 화면 모델이 따라가지 못하면 출력이 섞인다."""
    terminal = await harness.open(shell)
    first = await harness.service.run_command(terminal.id, shell.say("width_", "120"), timeout=90)
    assert first.output == "width_120"
    for cols, rows in ((70, 30), (150, 20), (45, 12)):
        harness.service.resize(terminal.id, cols, rows)
        result = await harness.service.run_command(
            terminal.id, shell.say("width_", str(cols)), timeout=90
        )
        assert (result.output, result.exit_code) == (f"width_{cols}", 0)
        assert_clean(result)


async def test_state_persists_between_commands(harness: Harness, shell: ShellCase) -> None:
    """명령은 현재 셸에서 실행된다. 변수와 작업 디렉터리가 다음 명령에 남는다."""
    terminal = await harness.open(shell)
    steps = {
        "posix": ("SDS_KEEP=kept; cd /", 'echo "$SDS_KEEP:$(pwd)"', "kept:/"),
        "powershell": (
            "$sdsKeep = 'kept'; cd $env:SystemRoot",
            '"${sdsKeep}:$(Split-Path -Leaf (pwd))"',
            "kept:Windows",
        ),
        "cmd": ("set SDS_KEEP=kept& cd /d %SystemRoot%", "echo %SDS_KEEP%:%CD:~3%", "kept:Windows"),
    }[shell.family]
    first = await harness.service.run_command(terminal.id, steps[0], timeout=90)
    assert first.exit_code == 0
    second = await harness.service.run_command(terminal.id, steps[1], timeout=90)
    assert second.output.lower() == steps[2].lower()


async def test_quotes_and_special_characters(harness: Harness, shell: ShellCase) -> None:
    terminal = await harness.open(shell)
    command, expected = {
        "posix": ("""printf '%s\\n' "a'b" 'c"d' 'e!f' "$((6 * 7))" # 주석""", "a'b\nc\"d\ne!f\n42"),
        "powershell": ("""Write-Output "a'b" 'c"d' 'e!f' (6 * 7) # 주석""", "a'b\nc\"d\ne!f\n42"),
        "cmd": ("""echo a'b "c d" e!f 50%""", """a'b "c d" e!f 50%"""),
    }[shell.family]
    result = await harness.service.run_command(terminal.id, command, timeout=90)
    assert (result.output, result.exit_code) == (expected, 0)


async def test_multiline_commands(harness: Harness, shell: ShellCase) -> None:
    terminal = await harness.open(shell)
    if shell.family == "cmd":
        with pytest.raises(InvalidRequestError) as raised:
            await harness.service.run_command(terminal.id, "echo one\necho two")
        assert raised.value.code == "multiline_unsupported"
        return
    script = {
        "posix": 'for i in 1 2 3; do\n  echo "item $i"\ndone\ncat <<EOF\nhere $((1 + 1))\nEOF',
        "powershell": 'foreach ($i in 1..3) {\n  "item $i"\n}\n"here $(1 + 1)"',
    }[shell.family]
    result = await harness.service.run_command(terminal.id, script, timeout=90)
    assert (result.output, result.exit_code) == ("item 1\nitem 2\nitem 3\nhere 2", 0)
    assert_clean(result)


async def test_unparsable_command_fails_instead_of_hanging(
    harness: Harness, shell: ShellCase
) -> None:
    terminal = await harness.open(shell)
    if shell.family == "cmd":
        with pytest.raises(InvalidRequestError):
            await harness.service.run_command(terminal.id, 'echo "unterminated')
        return
    result = await harness.service.run_command(terminal.id, "echo 'unterminated", timeout=90)
    assert result.exit_code not in (0, None) and not result.timed_out
    # 셸이 이어 쓰기 프롬프트에 걸려 있지 않다.
    after = await harness.service.run_command(terminal.id, shell.say("still_", "fine"), timeout=90)
    assert (after.output, after.exit_code) == ("still_fine", 0)


async def test_powershell_exit_status_rules(harness: Harness, shells: dict[str, ShellCase]) -> None:
    if "powershell" not in shells:
        pytest.skip("powershell 없음")
    terminal = await harness.open(shells["powershell"])

    async def run(command: str) -> CommandResult:
        return await harness.service.run_command(terminal.id, command, timeout=90)

    assert (await run("cmd /c exit 3")).exit_code == 3
    # 이전 명령의 $LASTEXITCODE(3)에 속지 않는다.
    assert (await run("Write-Output fine")).exit_code == 0
    # 네이티브 프로그램 없이 cmdlet만 실패해도 실패로 보고한다.
    cmdlet = await run("Get-Item C:\\nonexistent_sds_zzz")
    assert cmdlet.exit_code == 1 and "nonexistent_sds_zzz" in cmdlet.output
    assert (await run("cmd /c exit 0")).exit_code == 0
    # 마지막 문장의 결과가 전체 결과다(posix 셸과 같은 규칙).
    assert (await run("cmd /c exit 5; Write-Output after")).exit_code == 0
    assert (await run("Write-Output before; cmd /c exit 5")).exit_code == 5
    thrown = await run("throw 'boom_zzz'")
    assert thrown.exit_code == 1 and "boom_zzz" in thrown.output
    assert_clean(thrown)


async def test_powershell_table_output_comes_before_the_end_marker(
    harness: Harness, shells: dict[str, ShellCase]
) -> None:
    """표 형식 출력은 열 폭을 정하려고 300ms까지 모았다가 그린다. 표식 뒤로 밀리면 안 된다."""
    if "powershell" not in shells:
        pytest.skip("powershell 없음")
    terminal = await harness.open(shells["powershell"])

    async def run(command: str) -> CommandResult:
        result = await harness.service.run_command(terminal.id, command, timeout=90)
        assert_clean(result)
        return result

    table = await run("Get-Process -Id $PID | Select-Object Name,Id")
    assert table.exit_code == 0
    assert table.output.split() == [
        "Name",
        "Id",
        "----",
        "--",
        "powershell",
        table.output.split()[-1],
    ]
    objects = await run("1..3 | ForEach-Object { [pscustomobject]@{N=$_; Sq=$_*$_} }")
    assert [line.split() for line in objects.output.splitlines()] == [
        ["N", "Sq"],
        ["-", "--"],
        ["1", "1"],
        ["2", "4"],
        ["3", "9"],
    ]
    # 표 뒤의 네이티브 exit code와 오류 스트림도 그대로다.
    failed = await run("[pscustomobject]@{Disk='nvme0'; State='ok'}; cmd /c exit 4")
    assert failed.exit_code == 4 and "nvme0" in failed.output
    mixed = await run("[pscustomobject]@{Disk='nvme1'}; Get-Item C:\\nonexistent_sds_zzz; 'tail'")
    assert mixed.exit_code == 0
    assert "nvme1" in mixed.output and "nonexistent_sds_zzz" in mixed.output
    assert mixed.output.rstrip().endswith("tail")
    # 네이티브 프로그램은 여전히 파이프가 아닌 콘솔에 직접 쓴다(대화형 도구가 동작한다).
    python = sys.executable.replace("\\", "/")
    native = await run(
        f"& '{python}' -c 'import sys; print(sys.stdout.isatty(), sys.stdin.isatty())'"
    )
    assert (native.output, native.exit_code) == ("True True", 0)


async def test_clearing_the_screen_inside_a_command(harness: Harness, shell: ShellCase) -> None:
    terminal = await harness.ready(shell)
    commands = {
        "posix": ["clear; echo cleared", "printf '\\033[H\\033[J'; echo cleared", "clear"],
        "powershell": ["Clear-Host; 'cleared'", "'before'; Clear-Host; 'cleared'", "Clear-Host"],
        "cmd": ["cls & echo cleared", "echo before & cls & echo cleared", "cls"],
    }
    for command in commands[shell.family]:
        result = await harness.service.run_command(terminal.id, command, timeout=60)
        assert_clean(result)
        assert result.exit_code == 0, command
        assert result.output.split()[-1:] == (["cleared"] if "cleared" in command else []), command
    after = await harness.service.run_command(terminal.id, shell.say("still_", "fine"), timeout=60)
    assert (after.output, after.exit_code) == ("still_fine", 0)


async def test_timeout_leaves_the_command_running(harness: Harness, shell: ShellCase) -> None:
    terminal = await harness.ready(shell)
    # 사용자 입력(`ready`) 뒤에는 프롬프트인지 모른다. 에이전트 명령이 정상 종료하면 확인된다.
    assert harness.service.agent_state(terminal.id).prompt_unknown
    first = await harness.service.run_command(terminal.id, shell.say("first_", "ok"), timeout=90)
    assert first.exit_code == 0
    assert not harness.service.agent_state(terminal.id).prompt_unknown
    result = await harness.service.run_command(terminal.id, shell.sleep, timeout=1.5)
    assert result.timed_out and result.exit_code is None and not result.interrupted
    released = harness.service.get(terminal.id)
    assert released.controller == "none" and released.agent_command is None
    # 아직 도는 프로그램 안이다: 셸 프롬프트라고 볼 수 없다(테스트 SSD 지정을 적용하지 않는다).
    assert harness.service.agent_state(terminal.id).prompt_unknown

    with pytest.raises(ConflictError) as raised:
        await harness.service.run_command(terminal.id, shell.say("too_", "early"))
    assert raised.value.code == "terminal_busy"

    # 에이전트가 Ctrl-C로 중단시키면 다시 실행할 수 있다. 프로그램이 멈췄는지는 아직 모른다.
    await harness.service.send_agent_input(terminal.id, "\x03")
    assert harness.service.agent_state(terminal.id).prompt_unknown
    after = await harness.service.run_command(
        terminal.id, shell.say("after_", "interrupt"), timeout=90
    )
    assert (after.output, after.exit_code) == ("after_interrupt", 0)
    # 끝 표식과 함께 정상 종료한 명령이 프롬프트로 돌아왔음을 확인한다.
    assert not harness.service.agent_state(terminal.id).prompt_unknown


async def test_write_guard_is_checked_right_before_typing(
    harness: Harness, shell: ShellCase
) -> None:
    """쓰기 직전 확인이 거짓이면 아무것도 입력하지 않고 `approval_stale`이다."""
    terminal = await harness.ready(shell)
    first = await harness.service.run_command(terminal.id, shell.say("first_", "ok"), timeout=90)
    assert first.exit_code == 0
    seen: list[AgentState] = []

    def refuse(state: AgentState) -> bool:
        seen.append(state)
        return False

    for attempt in (
        harness.service.run_command(terminal.id, shell.say("guard_", "run"), guard=refuse),
        harness.service.send_agent_input(
            terminal.id, shell.say("guard_", "input") + "\r", guard=refuse
        ),
    ):
        with pytest.raises(ConflictError) as raised:
            await attempt
        assert raised.value.code == "approval_stale"
    assert [state.prompt_unknown for state in seen] == [False, False]
    released = harness.service.get(terminal.id)
    assert released.controller == "none" and released.agent_command is None
    assert not harness.service.agent_state(terminal.id).prompt_unknown

    # 확인이 참이면 그대로 실행한다. 입력하지 않은 앞의 두 호출은 화면에 흔적이 없다.
    result = await harness.service.run_command(
        terminal.id, shell.say("guard_", "ok"), timeout=90, guard=lambda state: True
    )
    assert (result.output, result.exit_code) == ("guard_ok", 0)
    screen = harness.service.read_output(terminal.id, lines=200)
    assert "guard_run" not in screen and "guard_input" not in screen


async def test_user_input_is_rejected_and_takeover_interrupts(
    harness: Harness, shell: ShellCase
) -> None:
    terminal = await harness.ready(shell)
    separator = " & " if shell.family == "cmd" else "; "
    command = shell.say("started_", "now") + separator + shell.sleep
    task = asyncio.create_task(harness.service.run_command(terminal.id, command, timeout=110))
    try:
        controlled = await harness.wait_state(terminal.id, lambda t: t.controller == "agent")
        assert controlled.agent_command == command
        await harness.wait_screen(terminal.id, "started_now")
        # 오래 도는 프로그램이 실제로 뜰 시간을 준다. cmd는 `&`로 이은 명령 사이에 받은 Ctrl-C를
        # 버리고, 막 시작한 프로그램은 아직 콘솔에 붙지 않아 받지 못한다.
        await asyncio.sleep(1.0)

        with pytest.raises(ConflictError) as raised:
            await harness.service.write_user_input(terminal.id, "x")
        assert raised.value.code == "agent_in_control"
        harness.service.resize(terminal.id, 110, 28)  # 크기 변경은 항상 허용

        after = await harness.service.takeover(terminal.id, interrupt=True)
        assert after.controller == "user" and after.agent_command is None
        result = await asyncio.wait_for(task, 15)
    finally:
        task.cancel()
    assert result.interrupted and not result.timed_out and result.exit_code is None
    assert "started_now" in result.output

    # Ctrl-C가 프로그램을 끝냈다: 셸이 프롬프트로 돌아와 다음 명령을 받는다.
    # (Ctrl-C 직후의 입력은 셸이 버리므로, 잠잠해지기를 기다리는 에이전트 경로로 확인한다.)
    after = await harness.service.run_command(terminal.id, shell.say("shell_", "back"), timeout=90)
    assert (after.output, after.exit_code) == ("shell_back", 0)
    await harness.service.write_user_input(terminal.id, shell.say("user_", "back") + "\r")
    await harness.wait_screen(terminal.id, "user_back")


async def test_user_typing_blocks_agent_and_stale_line_is_cleared(
    harness: Harness, shell: ShellCase, monkeypatch: pytest.MonkeyPatch
) -> None:
    terminal = await harness.ready(shell)
    monkeypatch.setattr(session_module, "AGENT_WAIT_FOR_USER", 0.5)
    await harness.service.write_user_input(terminal.id, "garbage_zzz qq")  # 치다 만 줄
    await harness.wait_screen(terminal.id, "garbage_zzz qq")
    with pytest.raises(ConflictError) as raised:
        await harness.service.run_command(terminal.id, shell.say("not_", "run"))
    assert raised.value.code == "user_typing"

    # 사용자가 줄을 남긴 채 자리를 비운 경우: 에이전트는 줄을 지우고 실행한다.
    monkeypatch.setattr(session_module, "USER_TYPING_WINDOW", 0.0)
    result = await harness.service.run_command(terminal.id, shell.say("clean_", "line"), timeout=90)
    assert (result.output, result.exit_code) == ("clean_line", 0)


async def test_shell_exit_during_command(harness: Harness, shell: ShellCase) -> None:
    terminal = await harness.ready(shell)
    result = await harness.service.run_command(terminal.id, "exit 5", timeout=90)
    assert result.exit_code is None and not result.timed_out and not result.interrupted
    exited = await harness.wait_state(terminal.id, lambda t: t.status == "exited")
    assert exited.exit_code == 5 and exited.controller == "none"
