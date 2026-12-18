"""명령 표식 조립 단위 테스트. 실제 셸에서의 동작은 test_run_command.py가 확인한다."""

from __future__ import annotations

import pytest

from ssd_studio.errors import InvalidRequestError
from ssd_studio.models import ShellFamily
from ssd_studio.terminal.sentinel import END_ABRUPT, MAX_COMMAND_CHARS, build_script

FAMILIES: tuple[ShellFamily, ...] = ("posix", "powershell", "cmd")
NONCE = "0a1b2c3d"


@pytest.mark.parametrize("family", FAMILIES)
def test_typed_line_never_contains_an_expanded_marker(family: ShellFamily) -> None:
    script = build_script(family, "echo hello", NONCE)
    # 터미널은 입력한 줄을 되울린다. 그 글자에서 표식이 일치하면 출력 구간을 잘못 잡는다.
    assert script.start.search(script.text) is None
    assert script.end.search(script.text) is None
    assert script.text.endswith("\r")
    assert "\n" not in script.text


@pytest.mark.parametrize("family", FAMILIES)
def test_markers_match_only_this_nonce(family: ShellFamily) -> None:
    script = build_script(family, "echo hello", NONCE)
    assert script.start.search(f"__SDS_S_{NONCE}__")
    assert script.start.search("__SDS_S_ffffffff__") is None
    found = script.end.search(f"tail__SDS_E_{NONCE}_-1073741510__")
    assert found is not None and int(found.group(1)) == -1073741510
    assert script.end.search(f"__SDS_E_{NONCE}_%s__") is None


def test_end_marker_without_exit_code_is_recognised() -> None:
    script = build_script("powershell", "exit 5", NONCE)
    found = script.end.search(f"__SDS_E_{NONCE}_{END_ABRUPT}__")
    assert found is not None and found.group(1) == END_ABRUPT
    # 명령이 끝까지 가지 못하면(exit, break, Ctrl-C) 이 표식을 찍는다.
    assert "if ($null -eq $__sds) { 'x' }" in script.text


def test_cmd_restores_the_window_title_that_call_leaves_behind() -> None:
    assert build_script("cmd", "echo hi", NONCE).text.endswith("__& title %ComSpec%\r")


def test_posix_quotes_single_quotes_and_keeps_newlines_as_enter() -> None:
    script = build_script("posix", "echo 'it''s'\necho two", NONCE)
    assert "eval 'echo '\\''it'\\'''\\''s'\\''\recho two'" in script.text


def test_powershell_doubles_every_single_quote_variant() -> None:
    script = build_script("powershell", "echo 'a' \u2019b\u2018", NONCE)
    assert "('echo ''a'' \u2019\u2019b\u2018\u2018' +" in script.text


def test_cmd_wraps_if_and_for_so_the_end_marker_is_not_part_of_their_body() -> None:
    assert "& (if exist x echo y)& echo(" in build_script("cmd", "if exist x echo y", NONCE).text
    assert (
        "& (dir & for %i in (1) do echo %i)& "
        in build_script("cmd", "dir & for %i in (1) do echo %i", NONCE).text
    )
    assert "& echo notify& echo(" in build_script("cmd", "echo notify", NONCE).text


def test_cmd_trailing_caret_does_not_escape_the_separator() -> None:
    assert "& echo a^ & echo(" in build_script("cmd", "echo a^", NONCE).text


@pytest.mark.parametrize(
    ("command", "code"),
    [
        ("echo a\necho b", "multiline_unsupported"),
        ('echo "unbalanced', "unbalanced_quote"),
    ],
)
def test_cmd_rejects_what_it_cannot_run_safely(command: str, code: str) -> None:
    with pytest.raises(InvalidRequestError) as raised:
        build_script("cmd", command, NONCE)
    assert raised.value.code == code


def test_cmd_escaped_quote_is_not_an_open_quote() -> None:
    build_script("cmd", 'echo ^" and "closed"', NONCE)


@pytest.mark.parametrize("family", FAMILIES)
@pytest.mark.parametrize(
    ("command", "code"),
    [
        ("   \n  ", "empty_command"),
        ("echo\tindented", "unsupported_character"),
        ("echo \x1b[31m", "unsupported_character"),
        ("x" * (MAX_COMMAND_CHARS + 1), "command_too_long"),
    ],
)
def test_rejected_commands(family: ShellFamily, command: str, code: str) -> None:
    with pytest.raises(InvalidRequestError) as raised:
        build_script(family, command, NONCE)
    assert raised.value.code == code


@pytest.mark.parametrize("family", ("posix", "powershell"))
def test_windows_line_endings_are_normalized(family: ShellFamily) -> None:
    script = build_script(family, "echo a\r\necho b\r\n", NONCE)
    assert "echo a\recho b'" in script.text
