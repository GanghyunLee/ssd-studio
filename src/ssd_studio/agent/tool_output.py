"""Approval labels, terminal output and recovery hints for Studio tools."""

from agent_core import ToolError

from ssd_studio.agent.scope import one_line, target_label
from ssd_studio.agent.terminal_input import TerminalLine
from ssd_studio.errors import StudioError
from ssd_studio.models import Artifact, CommandResult, Environment, ExecResult, Terminal
from ssd_studio.safety.devices import DiskIndex, system_disk

# agent-loom 기본 Tool 결과 한도(16,000자)보다 작게 잘라 끝부분이 실행기에서 잘리지 않게 한다.
_MAX_OUTPUT_CHARS = 12_000
_LOCATION_KO = {"local": "로컬 PC", "wsl": "WSL", "remote": "원격(SSH)"}
_CONTROL_NAMES = {"\r": "<Enter>", "\n": "<Enter>", "\t": "<Tab>", "\x1b": "<Esc>", "\x7f": "<Del>"}

_SUDO_HANDOFF = (
    "The command is still running under user control. A possible sudo password prompt was "
    "detected. Tell the user now to verify the host and command. If still prompted, respond in the "
    "named terminal or cancel there with Ctrl-C. Never ask for a password in chat or offer to "
    "enter it. Do not send input or repeat the command. Check completion before continuing."
)

SUDO_REFUSAL = "Nothing was sent. " + _SUDO_HANDOFF
_CONFLICT_HINTS = {
    "sudo_user_control": SUDO_REFUSAL,
    "user_typing": (
        "The user is typing in this terminal, so nothing was sent. Do not retry immediately: "
        "tell the user and continue when they are done."
    ),
    "user_takeover": (
        "The user took control of this terminal, so nothing was typed. Do not retry on your "
        "own: tell the user what you were about to run and wait for them to hand it back."
    ),
    "agent_in_control": (
        "This terminal is under agent control right now, so nothing was sent. Wait for the "
        "running command to finish (terminal_read) before trying again."
    ),
    "terminal_busy": (
        "This terminal is still running an earlier agent command (for example one whose "
        "terminal_run timed out), so nothing was sent. Do not re-run the command: check its "
        "progress with terminal_read and call terminal_run again only after it has finished. "
        "terminal_send_input still works for non-secret prompts. You can stop it with "
        'Ctrl-C (text "\\u0003", press_enter false). Another terminal is also free to use.'
    ),
    "terminal_exited": "This terminal session has exited. Open a new one with terminal_open.",
    "approval_stale": (
        "Nothing was typed: the terminal's settings or input state changed before typing. "
        "Check the terminal "
        "(terminal_read, terminal_list) and call the tool again to get a fresh approval."
    ),
}


def tool_error(exc: StudioError) -> ToolError:
    """서비스 오류를 모델이 다음 행동을 정할 수 있는 문장으로 바꾼다."""
    hint = _CONFLICT_HINTS.get(exc.code)
    return ToolError(f"{hint} (detail: {exc.message})" if hint else exc.message)


def clip(text: str, limit: int = _MAX_OUTPUT_CHARS) -> tuple[str, bool]:
    """앞 1/4과 뒤 3/4을 남긴다. 명령 출력은 끝부분(오류, 요약)이 더 중요하다."""
    if len(text) <= limit:
        return text, False
    head = limit // 4
    omitted = len(text) - limit
    return f"{text[:head]}\n… [{omitted} characters omitted] …\n{text[-(limit - head) :]}", True


def target_ko(environment: Environment | None, fallback_id: str) -> str:
    if environment is None:
        return f"확인할 수 없는 실행 환경: {fallback_id}"
    place = _LOCATION_KO.get(environment.location, environment.location)
    detail = f" — {environment.detail}" if environment.location == "remote" else ""
    return f"{environment.label} · {place}{detail}"


def terminal_ko(terminal: Terminal | None, terminal_id: str) -> str:
    if terminal is None:
        return f"확인할 수 없는 터미널: {terminal_id}"
    return f"{terminal.title} ({terminal.id})"


# 승인 카드에 보여 줄 보낸 글의 끝부분 길이.
_LINE_SHOWN_CHARS = 400
_LINE_LEFT_OVER = (
    "에이전트가 앞서 이 터미널에 보낸 입력이 셸 줄에 남아 있으면 명령 앞에 이어 붙음(실행 중인 "
    "프로그램이 이미 읽었으면 무관)"
)


def show_line(line: TerminalLine) -> str:
    """승인 카드에 보일 터미널에 보낸 글(끝부분)."""
    text = line.text
    if len(text) > _LINE_SHOWN_CHARS:
        text = "…" + text[-_LINE_SHOWN_CHARS:]
    shown = show_controls(text)
    if line.unknown is None:
        return shown
    return f"(알 수 없음. 아는 부분: {shown})" if shown else "(알 수 없음)"


def left_over(line: TerminalLine) -> tuple[str, str] | None:
    """공유 명령 실행 앞에 에이전트가 보낸 글이 남아 있을 수 있으면 (판정 불가 사유, 카드 표시).

    서비스는 사용자가 치다 만 줄만 지우고 에이전트의 입력은 지우지 않는다. 지워도 그 줄만 지우므로
    이어 쓰기·열린 따옴표 상태는 남는다. 그래서 제어권만 가져간 경우를 포함해 사용자가 마지막으로
    조작했어도 사유를 남긴다.
    """
    if line.clean:
        return None
    return _LINE_LEFT_OVER, show_line(line)


def show_controls(text: str) -> str:
    """승인 카드에서 제어 문자가 보이게 한다(Ctrl-C, Enter 등)."""

    def show(char: str) -> str:
        if char in _CONTROL_NAMES:
            return _CONTROL_NAMES[char]
        if char < " ":
            return f"<Ctrl-{chr(ord(char) + 64)}>"
        return char

    return "".join(show(char) for char in text)


def not_shell(terminal: Terminal) -> str:
    """산출물 터미널(docs 9.3)에 명령을 실행하려 할 때 모델에 돌려줄 안내."""
    return (
        f"Nothing was run: terminal '{terminal.id}' is not a shell. It runs a registered "
        "artifact as one process that ends when the command ends, so commands cannot be typed "
        "into it. Use terminal_read to see its output and terminal_send_input to answer a prompt "
        "of the running program; run commands in a shell terminal (terminal_list, terminal_open)."
    )


def no_extra_args(artifact: Artifact) -> str:
    """추가 인수를 준 `command` 산출물 실행(docs 9.1)에 모델에 돌려줄 안내."""
    return (
        f"Nothing was run: artifact '{artifact.name}' is a saved command line, which runs exactly "
        "as registered and takes no extra arguments. Call artifact_run again without args, or ask "
        "the user to register another artifact with the arguments you need."
    )


def terminal_header(terminal: Terminal) -> str:
    return (
        f'Target: terminal "{one_line(terminal.title, 60)}" [id {terminal.id}] — '
        f"{target_label(terminal.environment)}"
    )


# 시한이 지났을 때 실제로 아는 것만 말한다. 끝내는 것은 이 PC의 프로세스뿐이다(docs 5.3).
_EXEC_TIMEOUT_NOTES = {
    "local": "The process and its children on this PC were killed.",
    "wsl": (
        "The wsl.exe launcher on this PC was killed; whether the command inside the WSL "
        "distribution also stopped is not known. Check from a shared terminal of that "
        "distribution (for example with ps) before running it again."
    ),
    "remote": (
        "The SSH channel or client was closed, but the command may still be running on the remote "
        "host. Check from a shared terminal logged in to that host (for example with ps) before "
        "running it again."
    ),
}


def format_exec(
    environment: Environment, cwd: str | None, result: ExecResult, timeout: float
) -> str:
    target = f"Target: {target_label(environment)}, cwd={cwd or '(login directory)'}"
    lines = [target]
    if result.timed_out:
        note = _EXEC_TIMEOUT_NOTES.get(
            environment.location, "Whether the command stopped is not known."
        )
        lines.append(f"Timed out after {timeout:g}s; no exit code. {note}")
    else:
        lines.append(f"Exit code: {result.exit_code} ({result.duration_ms} ms)")
    stdout, cut_out = clip(result.stdout, _MAX_OUTPUT_CHARS // 2)
    stderr, cut_err = clip(result.stderr, _MAX_OUTPUT_CHARS // 2)
    if result.truncated or cut_out or cut_err:
        lines.append("Output truncated.")
    lines += ["stdout:", stdout.rstrip() or "(empty)", "stderr:", stderr.rstrip() or "(empty)"]
    return "\n".join(lines)


def device_label(device: str, index: DiskIndex | None) -> str:
    """`terminal_list`의 지정 장치: 캐시된 목록에서 찾으면 모델·일련번호와 시스템 디스크 표시."""
    if index is None:
        return device
    label, found = device, index.identity(device)
    if found is not None and len(found) == 1:
        model, serial = found[0]
        label += f" ({model + ', ' if model else ''}S/N {serial})"
    if system_disk(device, index) is not None:
        label += " [system disk: destructive ops always ask]"
    return label


def terminal_result(terminal: Terminal, result: CommandResult, wait: float) -> str:
    lines = [terminal_header(terminal)]
    if result.needs_user_input:
        return "\n".join([*lines, _SUDO_HANDOFF])
    if result.interrupted:
        lines.append(
            "Interrupted: the user took control of this terminal while the command was "
            "running. Do not retry or send more input to it; tell the user what you were doing."
        )
    elif result.timed_out:
        lines.append(
            f"Timed out after {wait:g}s: the command was not stopped and is still running. "
            "Until it finishes, terminal_run on this terminal is refused (terminal_busy). Do "
            "not run the command again: check its progress with terminal_read. "
            "terminal_send_input still works for non-secret prompts only. "
            "Never ask for or type credentials. You can "
            'stop it with Ctrl-C (text "\\u0003", press_enter false).'
        )
    elif result.shell_exited:
        lines.append("Exit code: unknown (the shell ended before the command reported one).")
    elif result.exit_code is None:
        lines.append("Exit code: unknown (the command did not report one).")
    else:
        lines.append(f"Exit code: {result.exit_code}")
    output, clipped = clip(result.output)
    if result.truncated or clipped:
        lines.append("Output truncated (middle omitted).")
    lines += ["Output:", output.rstrip() or "(no output)"]
    return "\n".join(lines)


def terminal_read(terminal: Terminal, text: str, count: int) -> str:
    output, clipped = clip(text)
    lines = [f"{terminal_header(terminal)} ({terminal.status})"]
    command = terminal.shell_command
    if terminal.sudo_prompt:
        lines.append(_SUDO_HANDOFF)
    elif terminal.controller == "user" and command and command.source == "agent":
        status = f"Last tracked agent command: {command.status}"
        if command.exit_code is not None:
            status += f" (exit code {command.exit_code})"
        lines.append(status)
    if clipped:
        lines.append("Output truncated (middle omitted). Ask for fewer lines to see all of it.")
    lines += [f"Last {count} lines of output:", output.rstrip() or "(no output)"]
    return "\n".join(lines)


def console_result(guest: Terminal, result: CommandResult) -> str:
    header = f"VM guest {guest.vm_id} (serial terminal {guest.id})"
    if result.needs_user_input:
        return f"{header}\n{_SUDO_HANDOFF}"
    if result.timed_out or result.interrupted or result.exit_code is None:
        return f"{header}: Result unknown. Do not retry. Ask the user to check the VM."
    output, clipped = clip(result.output)
    note = " (truncated)" if result.truncated or clipped else ""
    return f"{header}\nExit code: {result.exit_code}\nOutput{note}:\n{output}"
