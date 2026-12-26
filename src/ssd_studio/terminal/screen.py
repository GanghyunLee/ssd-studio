"""터미널 출력 스트림을 ANSI가 없는 텍스트 줄로 바꾸는 최소 화면 모델.

단순히 이스케이프만 지우면 안 되는 이유: ConPTY는 화면 버퍼를 다시 그려 보내므로 줄바꿈 대신
커서 이동(`CSI row;col H`)이 오고, PSReadLine은 글자를 칠 때마다 줄을 덮어쓴다. 그래서 커서
위치를 따라가며 `rows x cols` 화면을 유지하고, 위로 밀려난 줄을 히스토리로 쌓는다.

완전한 터미널 에뮬레이터가 아니다. 스크롤 영역(DECSTBM)과 문자 반복(REP)은 다루지 않는다.
대체 화면(vim, less)의 내용은 히스토리에 남기지 않는다.

출력은 신뢰할 수 없는 입력이다(원격 호스트, `cat`한 파일). 이 코드는 서버의 이벤트 루프에서
도므로 어떤 시퀀스도 화면 크기를 넘는 일을 하지 않게 한다: 인수는 `_MAX_PARAM`으로 자르고,
삽입·이동은 화면 안으로 제한하며, 끝나지 않는 시퀀스는 `_MAX_PENDING`까지만 모으고, 한 칸에
붙는 결합 문자 수도 제한한다.
"""

from __future__ import annotations

import re
import unicodedata
from collections import deque
from collections.abc import Callable
from functools import lru_cache
from itertools import islice

_TOKEN = re.compile(
    r"(?P<text>[^\x00-\x1f\x7f]+)"
    r"|(?P<csi>\x1b\[[0-?]*[ -/]*[@-~])"
    r"|(?P<osc>\x1b\][^\x07\x1b]*(?:\x07|\x1b\\))"
    r"|(?P<string>\x1b[PX^_][^\x1b]*\x1b\\)"  # DCS, SOS, PM, APC
    r"|(?P<esc>\x1b[ -/]+[0-~]|\x1b[0-OQ-WYZ\\`-~])"  # P, X, ^, _는 위의 문자열 시퀀스 시작
    r"|(?P<ctl>[\x00-\x1a\x1c-\x1f\x7f])"
)
# 청크 끝에서 잘린 이스케이프 시퀀스. 다음 청크와 이어 붙인다.
_INCOMPLETE = re.compile(r"\x1b(?:\[[0-?]*[ -/]*|\][^\x07\x1b]*\x1b?|[PX^_][^\x1b]*\x1b?|[ -/]*)")
_MAX_PENDING = 8192  # 끝나지 않는 OSC 등으로 버퍼가 무한히 커지지 않게 한다
# 한 칸에 붙일 결합 문자(폭 0) 수. 실제 문자는 몇 개를 넘지 않는다. 제한이 없으면 결합 문자만
# 이어지는 출력이 한 칸의 문자열을 끝없이 키운다(붙일 때마다 전체를 복사한다).
_MAX_COMBINING = 8
_MAX_PARAM = 9999  # CSI 인수 상한. 화면 크기보다 큰 값은 어차피 의미가 같다
# 논리 줄의 처음을 찾아 거슬러 올라가는 한도(행). 줄바꿈 없는 거대한 출력에서 조회할 때마다
# 히스토리 전체를 합치지 않게 한다. 명령 표식 한 줄(30자 남짓)은 최소 폭에서도 이 안에 든다.
_MAX_WALK_BACK = 64
_ALT_SCREEN_MODES = frozenset({"47", "1047", "1049"})
_STATELESS_ESCAPE = re.compile(
    r"\x1b\[[0-?]*[ -/]*[@-~]"
    r"|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)"
    r"|\x1b[PX^_][^\x1b]*\x1b\\"
    r"|\x1b[ -/]+[0-~]|\x1b[0-OQ-WYZ\\`-~]"
)


def strip_ansi(text: str) -> str:
    """상태 없이 이스케이프 시퀀스만 지운다. 커서 이동을 해석하지 않으므로 짧은 문자열용이다."""
    return _STATELESS_ESCAPE.sub("", text)


@lru_cache(maxsize=8192)
def _width(ch: str) -> int:
    """문자가 차지하는 칸 수. 한글 등 동아시아 전각은 2칸이고 ConPTY의 열 번호도 칸 기준이다."""
    if unicodedata.combining(ch) or unicodedata.category(ch) in ("Mn", "Me", "Cf", "Cc"):
        return 0
    return 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1


class _Row:
    __slots__ = ("cells", "wrapped")

    def __init__(self) -> None:
        # 칸마다 문자 하나. 전각 문자의 둘째 칸은 빈 문자열이다.
        self.cells: list[str] = []
        self.wrapped = False  # 화면 폭 때문에 다음 줄로 이어짐

    def text(self) -> str:
        text = "".join(self.cells)
        return text if self.wrapped else text.rstrip()


class ScreenText:
    """출력을 받아 텍스트 줄을 유지한다.

    줄에는 세션 시작부터 센 절대 번호가 있다. 히스토리로 넘어가도 번호가 바뀌지 않으므로
    호출자는 "이 줄 이후"를 번호로 가리킬 수 있다.
    """

    def __init__(self, cols: int, rows: int, *, max_history: int = 20_000) -> None:
        self.cols = max(2, cols)
        self.rows = max(1, rows)
        self._history: deque[tuple[str, bool]] = deque(maxlen=max_history)
        self._committed = 0  # 히스토리로 넘긴 줄 수(누적)
        self._screen: list[_Row] = [_Row()]
        self._r = 0
        self._c = 0  # cols와 같으면 "다음 글자에서 줄바꿈" 상태
        self._saved = (0, 0)
        self._main: tuple[list[_Row], int, int] | None = None  # 대체 화면 사용 중 보관한 주 화면
        self._pending = ""

    # ---- 조회 ----

    @property
    def first_line(self) -> int:
        """아직 보관 중인 가장 오래된 줄의 번호."""
        return self._committed - len(self._history)

    @property
    def screen_line(self) -> int:
        """화면 맨 윗줄의 번호. 그 앞(히스토리)의 줄은 번호도 내용도 더는 바뀌지 않는다."""
        return self._committed

    @property
    def end_line(self) -> int:
        return self._committed + len(self._screen)

    @property
    def cursor_line(self) -> int:
        return self._committed + self._r

    def logical_lines(
        self, start: int = 0, *, limit: int | None = None
    ) -> list[tuple[int, int, str]]:
        """`start`번 줄이 속한 논리 줄부터 `(첫 줄 번호, 끝 다음 번호, 텍스트)`를 돌려준다.

        화면 폭 때문에 나뉜 줄은 하나로 합친다. 단, `start`가 논리 줄의 중간이면 처음을 찾아
        `_MAX_WALK_BACK`행까지만 거슬러 올라간다(그보다 긴 줄은 중간부터 돌려준다).
        """
        first = self.first_line
        # 화면 지우기로 줄이 사라지면 호출자가 기억한 번호가 끝을 넘을 수 있다.
        start = min(max(start, first), self.end_line)
        floor = max(first, start - _MAX_WALK_BACK)
        while start > floor and self._row_at(start - 1)[1]:
            start -= 1
        # 가까운 쪽에서 시작한다. 앞쪽은 limit까지만 순회하고 뒤쪽은 필요한 행만 뒤집는다.
        count = self._committed - start
        if count <= 0:
            history_part = ()
        elif start - first <= count:
            history_part = islice(self._history, start - first, None)
        else:
            history_part = reversed(list(islice(reversed(self._history), count)))
        screen_part = self._screen[max(0, start - self._committed) :]
        result: list[tuple[int, int, str]] = []
        parts: list[str] = []
        begin = index = start
        for text, wrapped in history_part:
            parts.append(text)
            index += 1
            if not wrapped:
                result.append((begin, index, "".join(parts)))
                parts.clear()
                begin = index
                if limit is not None and len(result) >= limit:
                    return result
        for row in screen_part:
            parts.append(row.text())
            index += 1
            if not row.wrapped:
                result.append((begin, index, "".join(parts)))
                parts.clear()
                begin = index
                if limit is not None and len(result) >= limit:
                    return result
        if parts:
            result.append((begin, index, "".join(parts)))
        return result

    def tail(self, lines: int) -> list[str]:
        """마지막 `lines`개의 논리 줄. 끝의 빈 줄은 뺀다."""
        if lines <= 0:
            return []
        first, end = self.first_line, self.end_line
        span = lines + len(self._screen)
        while True:
            start = max(first, end - span)
            texts = [text for _, _, text in self.logical_lines(start)]
            while texts and not texts[-1].strip():
                texts.pop()
            if len(texts) >= lines or start == first:
                return texts[-lines:]
            span *= 2

    def _row_at(self, index: int) -> tuple[str, bool]:
        if index >= self._committed:
            row = self._screen[index - self._committed]
            return row.text(), row.wrapped
        return self._history[index - self.first_line]

    # ---- 입력 ----

    @property
    def cursor(self) -> tuple[int, int]:
        """화면 안의 커서 위치 (행, 열). 0부터 센다."""
        return self._r, min(self._c, self.cols - 1)

    def set_cursor(self, row: int, col: int) -> None:
        """실제 터미널이 알려 준 위치로 커서를 맞춘다."""
        self._move_to(row, col)

    def resize(self, cols: int, rows: int) -> None:
        """크기를 바꾼다. ConPTY(와 xterm.js)처럼 동작해야 이후의 절대 좌표가 같은 줄을 가리킨다.

        - 폭이 바뀌면 화면 폭 때문에 나뉜 줄을 새 폭으로 다시 나눈다(reflow).
        - 높이가 줄면 커서가 보이도록 위쪽을 히스토리로 밀어내고, 늘면 그대로 둔다.
        """
        cols = max(2, cols)
        if cols != self.cols and self._main is None:
            self._reflow(cols)
        self.cols = cols
        self.rows = max(1, rows)
        while self._r >= self.rows:
            self._scroll_up(1)
            self._r -= 1
        while len(self._screen) > self.rows:
            if self._r < len(self._screen) - 1 and not self._screen[-1].cells:
                self._screen.pop()
            else:
                self._scroll_up(1)
                self._r = max(0, self._r - 1)
        self._ensure_row(self._r)
        self._c = min(self._c, self.cols)

    def _reflow(self, cols: int) -> None:
        rows: list[_Row] = []
        cursor = (0, 0)
        line: list[str] = []
        offset: int | None = None  # 논리 줄 안에서의 커서 위치
        last_index = len(self._screen) - 1
        for index, row in enumerate(self._screen):
            if index == self._r:
                gap = min(self._c, self.cols) - len(row.cells)
                if gap > 0:
                    row.cells.extend(" " * gap)
                offset = len(line) + min(self._c, len(row.cells))
            line.extend(row.cells)
            if row.wrapped and index < last_index:
                continue
            # 논리 줄 하나를 새 폭으로 나눈다.
            start = 0
            while True:
                end = min(len(line), start + cols)
                if end < len(line) and not line[end]:
                    end -= 1  # 전각 문자를 둘로 가르지 않는다
                final = end >= len(line)
                piece = _Row()
                piece.cells = line[start:end]
                piece.wrapped = not final
                if offset is not None and (offset < end or final):
                    cursor = (len(rows), offset - start)
                    offset = None
                rows.append(piece)
                if final:
                    break
                start = end
            line = []
        self._screen = rows or [_Row()]
        self._r, self._c = cursor[0], min(cursor[1], cols)

    def feed(self, text: str, on_osc: Callable[[str], None] | None = None) -> None:
        if self._pending:
            text = self._pending + text
            self._pending = ""
        elif len(text) >= 1024 and self._feed_plain_lines(text):
            return
        match = _TOKEN.match
        pos, size = 0, len(text)
        while pos < size:
            token = match(text, pos)
            if token is None:
                # 남은 경우는 완성되지 않은 ESC 시퀀스뿐이다. 청크의 끝부분일 때만 다음 청크와
                # 이어 볼 가치가 있다(매번 나머지를 복사하면 ESC가 많은 청크에서 제곱 비용이 든다).
                if size - pos <= _MAX_PENDING and _INCOMPLETE.fullmatch(text, pos):
                    self._pending = text[pos:]
                    return
                pos += 1  # 해석할 수 없는 ESC는 버린다
                continue
            pos = token.end()
            kind = token.lastgroup
            if kind == "text":
                chunk = token.group()
                if chunk.isascii():
                    self._put_ascii(chunk)
                else:
                    self._put_wide(chunk)
            elif kind == "csi":
                self._csi(token.group())
            elif kind == "ctl":
                self._control(token.group())
            elif kind == "esc":
                self._escape(token.group())
            elif kind == "osc" and on_osc is not None:
                on_osc(token.group())
            # OSC(창 제목 등)와 DCS 계열은 화면에 영향이 없다.

    def _feed_plain_lines(self, text: str) -> bool:
        """화면 전체를 밀어내는 짧은 ASCII 줄은 행마다 토큰화·스크롤하지 않는다."""
        if self._main is not None or self._r != len(self._screen) - 1 or not text.isascii():
            return False
        # CRLF가 청크 경계에서 잘리면 마지막 CR은 커서에만 적용한다.
        plain = text.removesuffix("\r").replace("\r\n", "\n")
        if plain.count("\n") < self.rows or not plain.replace("\n", "").isprintable():
            return False
        lines = plain.split("\n")
        if max(map(len, lines)) > self.cols:
            return False

        # 첫 줄만 기존 커서에서 덮어쓰거나 다음 줄로 넘어갈 수 있다.
        self._put_ascii(lines[0])
        for row in self._screen:
            self._commit(row)
        history = lines[1 : -self.rows]
        self._history.extend((line.rstrip(), False) for line in history)
        self._committed += len(history)
        self._screen = [_Row() for _ in range(self.rows)]
        for row, line in zip(self._screen, lines[-self.rows :], strict=True):
            row.cells = list(line)
        self._r = self.rows - 1
        self._c = 0 if text.endswith("\r") else len(lines[-1])
        return True

    # ---- 글자 쓰기 ----

    def _ensure_row(self, index: int) -> None:
        screen = self._screen
        while len(screen) <= index:
            screen.append(_Row())

    def _commit(self, row: _Row) -> None:
        if self._main is None:
            self._history.append((row.text(), row.wrapped))
            self._committed += 1

    def _scroll_up(self, count: int) -> None:
        """위쪽 `count`줄을 히스토리로 넘긴다. 커서의 화면 위치는 바꾸지 않는다."""
        for _ in range(count):
            if not self._screen:
                break
            self._commit(self._screen.pop(0))
        self._ensure_row(min(self._r, self.rows - 1))

    def _linefeed(self) -> None:
        if self._r + 1 >= self.rows:
            self._scroll_up(1)
            self._r = self.rows - 1
        else:
            self._r += 1
        self._ensure_row(self._r)

    def _wrap(self) -> None:
        self._screen[self._r].wrapped = True
        self._linefeed()
        self._c = 0

    def _cells_at_cursor(self) -> list[str]:
        cells = self._screen[self._r].cells
        gap = self._c - len(cells)
        if gap > 0:
            cells.extend(" " * gap)
        return cells

    def _put_ascii(self, text: str) -> None:
        cols = self.cols
        pos, size = 0, len(text)
        while pos < size:
            if self._c >= cols:
                self._wrap()
            cells = self._cells_at_cursor()
            take = min(cols - self._c, size - pos)
            cells[self._c : self._c + take] = text[pos : pos + take]
            self._c += take
            pos += take

    def _put_wide(self, text: str) -> None:
        for ch in text:
            width = _width(ch)
            if width == 0:
                cells = self._screen[self._r].cells
                if 0 < self._c <= len(cells):
                    # 결합 문자는 앞 글자 칸에 붙인다(전각이면 첫째 칸).
                    target = self._c - 1
                    if not cells[target] and target > 0:
                        target -= 1
                    if len(cells[target]) <= _MAX_COMBINING:
                        cells[target] += ch
                continue
            if self._c + width > self.cols:
                self._wrap()
            cells = self._cells_at_cursor()
            cells[self._c : self._c + width] = [ch] if width == 1 else [ch, ""]
            self._c += width

    # ---- 제어 문자와 이스케이프 ----

    def _control(self, ch: str) -> None:
        if ch == "\r":
            self._c = 0
        elif ch in "\n\v\f":
            # 줄바꿈은 항상 줄 처음으로 보낸다. PTY 출력은 CRLF라 결과가 같고,
            # LF만 보내는 장치에서도 계단식으로 밀리지 않는다.
            self._linefeed()
            self._c = 0
        elif ch == "\b":
            self._c = max(0, min(self._c, self.cols - 1) - 1)
        elif ch == "\t":
            self._c = min(self.cols - 1, (self._c // 8 + 1) * 8)

    def _escape(self, sequence: str) -> None:
        if len(sequence) != 2:
            return  # 문자 집합 지정 등
        final = sequence[1]
        if final == "7":
            self._saved = (self._r, self._c)
        elif final == "8":
            self._move_to(*self._saved)
        elif final == "M":
            self._r = max(0, self._r - 1)
        elif final == "D":
            self._linefeed()
        elif final == "E":
            self._linefeed()
            self._c = 0
        elif final == "c":
            self._clear_screen()
            self._move_to(0, 0)

    def _move_to(self, row: int, col: int) -> None:
        self._r = max(0, min(row, self.rows - 1))
        self._c = max(0, min(col, self.cols - 1))
        self._ensure_row(self._r)

    def _clear_screen(self) -> None:
        """화면을 지운다. 주 화면이면 지워지는 내용을 히스토리에 남겨 텍스트를 잃지 않는다."""
        screen = self._screen
        last = len(screen)
        while last > 0 and not screen[last - 1].cells:
            last -= 1
        for row in screen[:last]:
            self._commit(row)
        self._screen = []
        self._ensure_row(self._r)

    def _csi(self, sequence: str) -> None:
        final = sequence[-1]
        if final == "m":
            return
        body = sequence[2:-1]
        private = body[:1] if body[:1] in ("?", ">", "<", "=") else ""
        if private:
            body = body[1:]
        if body and not body[-1].isdigit() and body[-1] != ";":
            return  # 중간 바이트가 있는 시퀀스(DECSCUSR 등)는 화면에 영향이 없다
        params = body.split(";")
        if private:
            if private == "?" and final in "hl":
                for mode in params:
                    if mode in _ALT_SCREEN_MODES:
                        self._set_alt_screen(final == "h")
            return

        def arg(index: int, default: int = 1) -> int:
            if index < len(params) and params[index].isdigit():
                text = params[index]
                # 자릿수가 아주 많으면 int 변환부터 실패한다(4300자리 한도). 길이로 먼저 거른다.
                return (min(int(text), _MAX_PARAM) if len(text) <= 5 else _MAX_PARAM) or default
            return default

        if final in "Hf":
            self._move_to(arg(0) - 1, arg(1) - 1)
        elif final == "A":
            self._move_to(self._r - arg(0), self._c)
        elif final in "Be":
            self._move_to(self._r + arg(0), self._c)
        elif final in "Ca":
            self._move_to(self._r, self._c + arg(0))
        elif final == "D":
            self._move_to(self._r, min(self._c, self.cols - 1) - arg(0))
        elif final == "E":
            self._move_to(self._r + arg(0), 0)
        elif final == "F":
            self._move_to(self._r - arg(0), 0)
        elif final in "G`":
            self._move_to(self._r, arg(0) - 1)
        elif final == "d":
            self._move_to(arg(0) - 1, self._c)
        elif final == "K":
            self._erase_in_line(arg(0, 0))
        elif final == "J":
            self._erase_in_display(arg(0, 0))
        elif final == "X":
            cells = self._screen[self._r].cells
            end = min(len(cells), self._c + arg(0))
            cells[self._c : end] = " " * max(0, end - self._c)
        elif final == "P":
            del self._screen[self._r].cells[self._c : self._c + arg(0)]
        elif final == "@":
            count = min(arg(0), self.cols - self._c)
            if count > 0:
                cells = self._cells_at_cursor()
                cells[self._c : self._c] = " " * count
                del cells[self.cols :]
        elif final == "L":
            count = min(arg(0), self.rows - self._r)
            self._screen[self._r : self._r] = [_Row() for _ in range(count)]
            del self._screen[self.rows :]
        elif final == "M":
            del self._screen[self._r : self._r + arg(0)]
            self._ensure_row(self._r)
        elif final == "S":
            self._scroll_up(min(arg(0), self.rows))
        elif final == "T":
            self._screen[0:0] = [_Row() for _ in range(min(arg(0), self.rows))]
            del self._screen[self.rows :]
            self._ensure_row(self._r)
        elif final == "s":
            self._saved = (self._r, self._c)
        elif final == "u":
            self._move_to(*self._saved)

    def _erase_in_line(self, mode: int) -> None:
        row = self._screen[self._r]
        if mode == 0:
            del row.cells[self._c :]
            row.wrapped = False
        elif mode == 1:
            end = min(len(row.cells), self._c + 1)
            row.cells[:end] = " " * end
        elif mode == 2:
            row.cells.clear()
            row.wrapped = False

    def _erase_in_display(self, mode: int) -> None:
        if mode == 0:
            if self._r == 0 and self._c == 0:
                # 커서 홈 뒤의 "끝까지 지우기"는 화면 전체 지우기다(`ESC[H ESC[J`, tmux·screen의
                # clear). 2와 같이 다뤄 내용을 히스토리에 남긴다. 줄을 그냥 없애면 이후의 출력이
                # 이미 쓴 줄 번호를 다시 쓴다.
                self._clear_screen()
                return
            self._erase_in_line(0)
            del self._screen[self._r + 1 :]
        elif mode == 1:
            for row in self._screen[: self._r]:
                row.cells.clear()
                row.wrapped = False
            self._erase_in_line(1)
        elif mode == 2:
            self._clear_screen()
        # 3(스크롤백 삭제)은 무시한다. 에이전트가 읽을 기록을 지우지 않는다.

    def _set_alt_screen(self, enable: bool) -> None:
        if enable and self._main is None:
            self._main = (self._screen, self._r, self._c)
            self._screen = []
            self._move_to(0, 0)
        elif not enable and self._main is not None:
            self._screen, row, col = self._main
            self._main = None
            self._move_to(row, col)
