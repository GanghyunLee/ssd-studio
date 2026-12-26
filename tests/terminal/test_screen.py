"""화면 모델(ANSI → 텍스트) 단위 테스트."""

from __future__ import annotations

import time

import pytest

from ssd_studio.terminal.screen import ScreenText, strip_ansi


def render(*chunks: str, cols: int = 40, rows: int = 10) -> list[str]:
    screen = ScreenText(cols, rows)
    for chunk in chunks:
        screen.feed(chunk)
    return screen.tail(1000)


def test_plain_lines_and_trailing_blank_lines_are_trimmed() -> None:
    assert render("one\r\ntwo\r\n\r\n") == ["one", "two"]


@pytest.mark.parametrize("rows", [1, 10, 200])
@pytest.mark.parametrize("ending", ["\n", "\r\n", "\r", "tail"])
def test_bulk_scroll_matches_incremental_rendering(rows: int, ending: str) -> None:
    bulk = ScreenText(12, rows, max_history=170)
    incremental = ScreenText(12, rows, max_history=170)
    for screen in (bulk, incremental):
        screen.feed("previous\r\nabcdefghij")
    text = "wrapped\r\n" + "0123456789  \r\n\nshort\n" * 66 + "last\n" + ending
    bulk.feed(text)
    for ch in text:
        incremental.feed(ch)
    for change in ("", "more\r\n", "\x1b[Hedit"):
        for screen in (bulk, incremental):
            screen.feed(change)
        assert bulk.cursor == incremental.cursor
        assert bulk.cursor_line == incremental.cursor_line
        assert bulk.logical_lines() == incremental.logical_lines()


def test_burst_preserves_escapes_wrap_and_split_command_marker() -> None:
    screen = ScreenText(8, 4)
    markers: list[str] = []
    lines = "x\r\n" * 500
    screen.feed(lines + "\x1b]133;", markers.append)
    screen.feed("C\x07" + lines + "wide 한글\r\nlonger than width\r\nabc\rX", markers.append)
    assert markers == ["\x1b]133;C\x07"]
    assert screen.tail(3) == ["wide 한글", "longer than width", "Xbc"]


def test_sgr_osc_and_dcs_are_removed() -> None:
    text = (
        "\x1b[1;31mred\x1b[0m \x1b]0;window title\x07plain\x1b]8;;http://x\x1b\\link\x1bPq#0\x1b\\!"
    )
    assert render(text) == ["red plainlink!"]


def test_carriage_return_overwrites_from_line_start() -> None:
    assert render("progress 10%\rprogress 100%\r\ndone") == ["progress 100%", "done"]
    assert render("abcdef\rxy") == ["xycdef"]


def test_backspace_moves_left_and_erase_removes_rest() -> None:
    assert render("abc\b\bX") == ["aXc"]
    assert render("typo\b\b\b\b\x1b[Kfixed") == ["fixed"]


def test_tab_advances_to_next_stop() -> None:
    assert render("a\tb") == ["a       b"]


def test_cursor_addressing_as_emitted_by_conpty() -> None:
    # ConPTY는 프롬프트 뒤의 되울림을 절대 좌표로, 다음 줄을 줄바꿈 대신 CUP로 보낸다.
    assert render("PS C:\\> ", "\x1b[1;9Hecho hi\x1b[1;16H", "\x1b[2;1Hhi\r\nPS C:\\> ") == [
        "PS C:\\> echo hi",
        "hi",
        "PS C:\\>",
    ]


def test_psreadline_style_repaint_does_not_duplicate_text() -> None:
    chunks = ["> ", "\x1b[1;3He", "\x1b[1;3H\x1b[93mec\x1b[0m", "\x1b[1;3H\x1b[93mecho\x1b[0m"]
    assert render(*chunks) == ["> echo"]


def test_cursor_forward_fills_with_spaces() -> None:
    assert render("a\x1b[3Cb") == ["a   b"]


def test_erase_characters_and_delete_characters() -> None:
    assert render("abcdef\x1b[1;2H\x1b[2X") == ["a  def"]
    assert render("abcdef\x1b[1;2H\x1b[2P") == ["adef"]


def test_wide_characters_use_two_columns() -> None:
    # "한글"은 4칸이다. 5번째 칸(0부터 4)으로 가서 쓰면 바로 뒤에 붙는다.
    assert render("한글\x1b[1;5H!") == ["한글!"]
    assert render("가나다\r\x1b[2CX") == ["가X다"]


def test_escape_sequence_split_across_chunks() -> None:
    assert render("a\x1b", "[3", "1mb\x1b]0;ti", "tle\x07c") == ["abc"]


def test_unterminated_escape_does_not_swallow_following_output_forever() -> None:
    screen = ScreenText(40, 10)
    screen.feed("\x1b]0;never terminated")
    screen.feed("x" * 10_000)
    screen.feed("\r\nvisible")
    assert screen.tail(1)[-1] == "visible"


def test_long_line_is_one_logical_line() -> None:
    lines = render("x" * 95 + "\r\nnext", cols=40)
    assert lines == ["x" * 95, "next"]


def test_exactly_full_line_followed_by_newline_adds_no_blank_line() -> None:
    assert render("x" * 40 + "\r\ny", cols=40) == ["x" * 40, "y"]


def test_scrolling_moves_lines_to_history_and_numbers_stay_stable() -> None:
    screen = ScreenText(20, 4)
    for index in range(10):
        screen.feed(f"line {index}\r\n")
    assert screen.tail(100) == [f"line {index}" for index in range(10)]
    numbered = {begin: text for begin, _, text in screen.logical_lines(0)}
    assert numbered[3] == "line 3"
    # 더 밀려난 뒤에도 같은 번호가 같은 줄을 가리킨다.
    for index in range(10, 20):
        screen.feed(f"line {index}\r\n")
    assert dict((b, t) for b, _, t in screen.logical_lines(3, limit=1)) == {3: "line 3"}


def test_limited_reads_preserve_wraps_across_history_and_screen() -> None:
    screen = ScreenText(4, 2, max_history=8)
    screen.feed("skip\r\n" * 10 + "abcdefgh\r\none\r\ntwo\r\n12345678\r\nend")
    assert screen.logical_lines(11, limit=2) == [(10, 12, "abcdefgh"), (12, 13, "one")]
    assert screen.logical_lines(15, limit=2) == [(14, 16, "12345678"), (16, 17, "end")]


def test_history_is_bounded() -> None:
    screen = ScreenText(20, 4, max_history=50)
    for index in range(500):
        screen.feed(f"line {index}\r\n")
    assert screen.first_line > 0
    assert screen.tail(1000)[0] == f"line {screen.first_line}"
    assert screen.tail(3) == ["line 497", "line 498", "line 499"]


def test_clear_screen_keeps_text_in_history() -> None:
    assert render("before\r\n", "\x1b[2J\x1b[H", "after") == ["before", "after"]


def test_alternate_screen_content_is_not_kept() -> None:
    lines = render(
        "shell$ vim\r\n", "\x1b[?1049h\x1b[2J\x1b[Hvim buffer\r\n~\r\n", "\x1b[?1049l", "shell$ "
    )
    assert lines == ["shell$ vim", "shell$"]


def test_scroll_up_sequence() -> None:
    screen = ScreenText(20, 3)
    screen.feed("a\r\nb\r\nc\x1b[1S\x1b[3;1Hd")
    assert screen.tail(10) == ["a", "b", "c", "d"]


def test_resize_smaller_keeps_cursor_row_like_conpty() -> None:
    screen = ScreenText(20, 6)
    screen.feed("1\r\n2\r\n3\r\n4\r\n5\r\nprompt> ")
    screen.resize(20, 3)
    # 줄어든 화면에서 커서는 마지막(3번째) 행이다. 그 행을 절대 좌표로 덮어쓴다.
    screen.feed("\x1b[3;9Htyped")
    assert screen.tail(10) == ["1", "2", "3", "4", "5", "prompt> typed"]


def test_width_change_reflows_wrapped_lines_like_conpty() -> None:
    # ConPTY 80x20에서 실제로 관찰한 배치: 프롬프트 줄, 200자 줄 둘, 짧은 줄, 프롬프트.
    screen = ScreenText(80, 20)
    screen.feed("PS> cmd\r\n" + "a" * 200 + "\r\n" + "b" * 200 + "\r\ntail\r\nPS> ")
    assert screen.cursor == (8, 4)
    screen.resize(60, 20)  # 200자 줄이 3행에서 4행으로 늘어난다
    assert screen.cursor == (10, 4)
    screen.resize(100, 20)  # 2행으로 줄어든다
    assert screen.cursor == (6, 4)
    screen.feed("\x1b[7;5Htyped")
    assert screen.tail(10) == ["PS> cmd", "a" * 200, "b" * 200, "tail", "PS> typed"]


def test_reflow_pushes_overflow_to_history_and_keeps_text() -> None:
    screen = ScreenText(40, 4)
    screen.feed("x" * 100 + "\r\n한글" * 1 + "\r\n$ ")
    screen.resize(11, 4)
    screen.feed("ok")
    assert screen.tail(10) == ["x" * 100, "한글", "$ ok"]
    screen.resize(3, 4)  # 전각 문자가 칸 경계에 걸려도 잘리지 않는다
    assert screen.tail(10) == ["x" * 100, "한글", "$ ok"]


def test_set_cursor_moves_following_output() -> None:
    screen = ScreenText(40, 10)
    screen.feed("first\r\n")
    screen.set_cursor(3, 2)
    screen.feed("X")
    assert screen.cursor == (3, 3)
    assert screen.tail(10) == ["first", "", "", "  X"]


def test_strip_ansi_is_stateless() -> None:
    assert strip_ansi("\x1b[31mred\x1b[0m\x1b]0;t\x07 ok") == "red ok"


# ---- 신뢰할 수 없는 출력 ----

CSI_FINALS = "@ABCDEFGHIJKLMPSTXZ`abcdefghilmnrstu"


@pytest.mark.parametrize("number", ["999999999", "9" * 5000], ids=["large", "beyond-int-limit"])
def test_huge_csi_arguments_stay_within_the_screen(number: str) -> None:
    screen = ScreenText(80, 24)
    screen.feed("line1\r\nline2 with text")
    started = time.perf_counter()
    for final in CSI_FINALS:
        # 화면 가운데에서: 줄·문자 삽입이 화면 밖까지 자리를 만들지 않아야 한다.
        screen.feed(f"\x1b[5;10Hx\x1b[{number}{final}y")
        screen.feed(
            f"\x1b[{number};{number}{final}\x1b[?{number}{final}\x1b[{number};1;{number}{final}"
        )
    assert time.perf_counter() - started < 2.0
    assert screen.end_line - screen.screen_line <= 24
    assert sum(len(text) for _, _, text in screen.logical_lines(screen.screen_line)) <= 80 * 24
    screen.feed("\x1b[2J\x1b[1;1Hstill works")
    assert screen.tail(1) == ["still works"]


def test_insert_is_limited_to_the_rest_of_the_line_and_screen() -> None:
    assert render("abcdef\x1b[1;3H\x1b[999999999@", cols=10) == ["ab"]
    assert render("abcdef\x1b[1;3H\x1b[2@", cols=10) == ["ab  cdef"]
    assert render("a\r\nb\r\nc\x1b[2;1H\x1b[999999999L", rows=5) == ["a"]
    assert render("a\r\nb\r\nc\x1b[2;1H\x1b[1L", rows=5) == ["a", "", "b", "c"]


def test_oversized_and_unterminated_sequences_do_not_stall() -> None:
    screen = ScreenText(120, 30)
    started = time.perf_counter()
    screen.feed("\x1b[" + ";" * 200_000 + "H")  # 인수가 아주 많은 CSI
    screen.feed("\x1b[" + "1;" * 200_000)  # 끝나지 않는 CSI
    screen.feed("\x1b]0;" + "t" * 1_000_000)  # 끝나지 않는 OSC
    screen.feed("\x1bP" + "d" * 1_000_000)  # 끝나지 않는 DCS
    screen.feed("\x1b[6n\x1b]0;x" * 20_000)  # 완성되지 않는 시퀀스의 반복
    screen.feed("\t" * 100_000 + "\b" * 100_000)
    screen.feed("\r\n\x1b[2Jend")
    assert time.perf_counter() - started < 5.0
    assert screen.tail(1) == ["end"]
    assert screen.end_line - screen.first_line <= 20_000 + 30


def test_reading_the_tail_of_one_enormous_line_does_not_join_all_of_it() -> None:
    screen = ScreenText(100, 30)
    screen.feed("x" * 3_000_000)  # 줄바꿈이 없는 출력. 3만 행이 한 논리 줄이다
    started = time.perf_counter()
    for _ in range(300):
        lines = screen.logical_lines(screen.screen_line)
        assert len(lines) == 1 and len(lines[0][2]) <= (64 + 30) * 100
    assert time.perf_counter() - started < 2.0


def test_combining_characters_do_not_pile_up_in_one_cell() -> None:
    screen = ScreenText(80, 24)
    started = time.perf_counter()
    # 제한이 없으면 붙일 때마다 칸의 문자열 전체를 복사한다(20만 개에 1초 이상, 제곱으로 증가).
    screen.feed("a" + "\u0301" * 1_000_000 + "b")
    assert time.perf_counter() - started < 5.0
    (line,) = screen.tail(1)
    assert line.startswith("a\u0301") and line.endswith("b") and len(line) <= 12
    # 보통의 결합 문자는 그대로 남는다.
    assert render("e\u0301 한\u0301") == ["e\u0301 한\u0301"]


def test_many_unparsable_escapes_in_one_chunk_are_handled_in_linear_time() -> None:
    screen = ScreenText(120, 30)
    started = time.perf_counter()
    screen.feed("\x1b" * 2_000_000 + "\r\nend")
    screen.feed("\x1b]x\x1bPy\x1b[1;" * 200_000 + "\r\nend2")
    assert time.perf_counter() - started < 10.0
    assert screen.tail(1) == ["end2"]


def test_incomplete_sequence_at_the_end_of_a_chunk_is_still_joined() -> None:
    assert render("x" * 20_000 + "\x1b[3", "1mred\x1b]0;ti", "tle\x07!", cols=100)[-1].endswith(
        "xred!"
    )


def test_home_then_erase_to_end_keeps_the_text_and_line_numbers() -> None:
    screen = ScreenText(40, 10)
    screen.feed("one\r\ntwo\r\nthree\r\n")
    before = screen.cursor_line
    screen.feed("\x1b[H\x1b[Jfresh")  # tmux·screen의 clear, `printf '\\033[H\\033[J'`
    assert screen.cursor_line >= before  # 이미 쓴 줄 번호를 다시 쓰지 않는다
    assert screen.tail(10) == ["one", "two", "three", "fresh"]
    # 화면 가운데에서의 "끝까지 지우기"는 아래쪽만 지운다.
    assert render("a\r\nb\r\nc\x1b[2;1H\x1b[Jz") == ["a", "z"]


def test_line_numbers_beyond_the_end_are_tolerated() -> None:
    screen = ScreenText(40, 10)
    screen.feed("a\r\nb\r\nc\r\nd\x1b[2;1H\x1b[J")  # 아래쪽 줄이 사라진다
    assert screen.end_line == 2
    assert screen.logical_lines(4) == []
