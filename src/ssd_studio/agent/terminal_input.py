"""공유 터미널마다 에이전트가 보낸 입력 (docs 7).

셸은 입력 조각이 아니라 누적된 줄(이어 쓰기, 열린 따옴표 포함)을 실행한다. 그래서 명령 Tool은
터미널마다 그 터미널이 마지막으로 깨끗한 프롬프트였다고 아는 때 뒤로 에이전트가 보낸 글을 두고,
그 글 전체에 이번 입력을 붙여 분류한다. `compose_input`이 제어 키와 줄 끝을 반영하고
`agent.tools`가 명령의 정상 종료나 취소에 따라 입력 상태를 갱신한다.

메모리에만 둔다(서버를 다시 시작하면 터미널도 새로 열린다). 닫히거나 끝난 터미널의 상태는 Tool이
살아 있는 터미널을 알려 줄 때(`retain`) 지운다. 상태를 둔 터미널 수가 한도를 넘으면 어느 것도 골라
버릴 수 없으므로(버린 터미널을 깨끗한 줄로 잘못 보게 된다) 모두 버리고, 서버를 다시 시작할 때까지
모든 터미널의 줄을 알 수 없는 것으로 본다. 모든 메서드는 동기이고 이벤트 루프에서만 불린다(Tool의
승인 평가와 실행). 그래서 잠금을 두지 않는다.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Literal

logger = logging.getLogger(__name__)

# 줄에 입력이 남은 터미널 수보다 넉넉히 크다(닫힌 터미널은 `retain`이 지운다).
MAX_TERMINALS = 1024

_FORGOTTEN = "터미널 입력 기억이 한도를 넘어 이 터미널에 보낸 입력을 알 수 없음"


@dataclass(frozen=True)
class TerminalLine:
    """터미널이 마지막으로 깨끗한 프롬프트였다고 아는 때 뒤로 에이전트가 보낸 글.

    줄 끝은 `"\\n"`으로 넣는다(여러 줄 글). `unknown`이 있으면 셸이 실행할 글을 알 수 없고 `text`는
    아는 만큼이다(파괴적 근거를 찾는 데만 쓴다).
    """

    text: str = ""
    unknown: str | None = None
    """셸이 실행할 글을 알 수 없는 까닭. None이면 `text`가 보낸 글 전부다."""

    @property
    def clean(self) -> bool:
        return not self.text and self.unknown is None


CLEAN_LINE = TerminalLine()


class TerminalInputs:
    """터미널 id → 그 터미널에 에이전트가 보낸 글. 깨끗한 줄은 두지 않는다.

    `AgentHub`가 하나를 만들어 모든 앱의 `WorkspaceScope`에 넣는다. 앱을 닫거나 다시 만들어도
    터미널은 남으므로 이것도 남는다. 터미널 id는 무작위 값이라 닫힌 터미널의 상태가 다른 터미널에
    쓰이지 않는다.
    """

    def __init__(self, *, max_terminals: int = MAX_TERMINALS) -> None:
        self._max_terminals = max_terminals
        self._lines: dict[str, TerminalLine] = {}
        self._saturated = False

    @property
    def has_lines(self) -> bool:
        """정리할 수 있는 개별 기록이 있는가. 한도 초과 시에는 기록 없이 모든 줄을 불신한다."""
        return bool(self._lines)

    def line(self, terminal_id: str) -> TerminalLine:
        if self._saturated:
            return TerminalLine(unknown=_FORGOTTEN)
        return self._lines.get(terminal_id, CLEAN_LINE)

    def set_line(self, terminal_id: str, line: TerminalLine) -> None:
        if self._saturated:
            return
        if line.clean:
            self._lines.pop(terminal_id, None)
            return
        self._lines[terminal_id] = line
        if len(self._lines) > self._max_terminals:
            logger.warning(
                "터미널 입력 기억이 한도(%d)를 넘었다. 서버를 다시 시작할 때까지 모든 터미널의 "
                "줄을 알 수 없는 것으로 본다",
                self._max_terminals,
            )
            self._saturated = True
            self._lines.clear()

    def retain(self, terminal_ids: Iterable[str]) -> None:
        """`terminal_ids`(살아 있는 터미널) 밖의 상태를 버린다."""
        live = frozenset(terminal_ids)
        for terminal_id in [t for t in self._lines if t not in live]:
            del self._lines[terminal_id]


# --- 터미널 입력 줄 ---

# 터미널에 보낸 글을 이만큼까지 이어 붙여 분류한다. 넘으면 자르지 않고 알 수 없는 것으로 본다(끝
# 부분만 아는 만큼으로 남긴다).
_MAX_LINE_CHARS = 4096
_INTERRUPT = "\x03"
# 줄 끝(CR, LF)을 제외한 C0·DEL·C1 제어 문자. 없으면 글자별 분류가 필요 없다.
_EDIT_CONTROL = re.compile(r"[\x00-\x09\x0b\x0c\x0e-\x1f\x7f-\x9f]")
# 제어 입력 하나로 인정하는 ESC 시퀀스: 엄격한 CSI(`ESC [` + 매개변수 바이트 + 중간 바이트 + 최종
# 바이트 하나)와 SS3(`ESC O` + 글자 하나). 줄 끝은 들어갈 수 없다. 그 밖의 ESC는 ESC 하나만 제어
# 입력이고 뒤 글자는 보이는 글자로 남는다(OSC처럼 종결자까지 긴 시퀀스가 글자와 줄 끝을 삼키지
# 않게).
_ESCAPE_SEQUENCE = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|O[@-~])")
# 기본 키 바인딩에서 줄을 실행하지 않는 제어 입력: 탭, Ctrl-D, 백스페이스, 방향키, Home·End,
# Insert·Delete·PgUp·PgDn. 줄 내용은 바꿀 수 있다(완성, 히스토리 불러오기, 지우기).
_QUIET_CONTROLS = frozenset({"\t", "\x04", "\x08", "\x7f"})
_QUIET_SEQUENCE = re.compile(r"\x1b(?:\[(?:1;[0-9])?[A-DHF]|\[[1-6](?:;[0-9])?~|O[A-DHF])")

_LINE_MIXED = "줄 편집·제어 키가 보이는 글자와 섞여 있어 셸이 실행할 줄이 보낸 글과 다를 수 있음"
_LINE_AFTER_MIXED = (
    "앞서 보낸 입력에 줄 편집·제어 키가 섞여 있어 셸 줄에 무엇이 남았는지 알 수 없음"
)
_LINE_AFTER_CONTROL = (
    "방향키·편집 키 등 제어 키를 보낸 뒤라 이전 명령을 다시 실행하거나 편집된 줄을 실행할 수 있음"
)
LINE_USER = (
    "사용자가 이 터미널에 입력했거나 제어권을 가져간 뒤라 줄에 사용자의 글자가 남아 있을 수 있음"
)
_LINE_TOO_LONG = (
    f"이 터미널에 보낸 글이 {_MAX_LINE_CHARS}자를 넘어 셸이 실행할 글을 다 확인할 수 없음"
)
LINE_CANCELLED = "입력을 보내다 취소되어 터미널에 무엇이 전달됐는지 알 수 없음"

_UnitKind = Literal["visible", "end", "interrupt", "quiet", "control"]


def _input_units(text: str) -> list[str]:
    """입력을 줄 편집기가 받는 단위로 나눈다: 줄 끝("\\n"), 엄격한 ESC 시퀀스 하나, 글자 하나.

    `\\r\\n`, `\\r`, `\\n`은 줄 끝 하나다(서비스가 모두 Enter 하나로 보낸다).
    """
    units: list[str] = []
    index = 0
    while index < len(text):
        char = text[index]
        if char == "\x1b":
            match = _ESCAPE_SEQUENCE.match(text, index)
            end = match.end() if match else index + 1
            units.append(text[index:end])
            index = end
        elif text.startswith("\r\n", index):
            units.append("\n")
            index += 2
        else:
            units.append("\n" if char == "\r" else char)
            index += 1
    return units


def _unit_kind(unit: str) -> _UnitKind:
    """입력 단위의 종류. `control`은 줄을 실행할 수 있는 제어 입력이다(Ctrl-O, 알 수 없는 ESC
    시퀀스, 셸이 바꿔 묶은 키 등)."""
    if unit == "\n":
        return "end"
    if unit == _INTERRUPT:
        return "interrupt"
    if unit in _QUIET_CONTROLS or _QUIET_SEQUENCE.fullmatch(unit):
        return "quiet"
    if _EDIT_CONTROL.match(unit):
        return "control"
    return "visible"


@dataclass(frozen=True)
class ComposedInput:
    text: str
    """분류할 글: 터미널에 보낸 글 전체에 이번 입력의 보이는 글자와 줄 끝을 붙인 것."""
    unknown: str | None
    """셸이 실행할 글을 알 수 없는 까닭. 있으면 판정 불가다."""
    after: TerminalLine
    """보낸 뒤 그 터미널에 에이전트가 보낸 글."""


def compose_input(before: TerminalLine, text: str) -> ComposedInput:
    """터미널에 보낸 글 `before` 뒤에 `text`를 보낼 때 분류할 글과 보낸 뒤의 상태를 구한다.

    셸의 줄 편집을 흉내 내지 않는다. 보낸 글은 줄 끝(`\\n`)을 넣어 이어 붙이고(이어 쓰기·열린
    따옴표는 분류기가 여러 줄 글에서 처리한다), 분류기가 본 글과 셸이 실행할 글이 다를 수 있으면
    판정 불가 사유를 추가한다. 승인 여부는 허용 디스크 설정과 시스템 디스크 판정에 따른다.
    - Ctrl-C는 보낸 글을 비운다(셸은 이어 쓰기 상태도 취소한다). Ctrl-C만 보내면 사유가 없다.
      제어 입력만 있는 입력(`"\\x03\\r"` 등) 안의 Ctrl-C도 그 자리에서 비운다.
    - 보이는 글자와 제어 입력(Ctrl-C 포함)이 섞이면 판정 불가이며, 그 뒤로는 알 수 없는 상태다.
    - 제어 입력만 보내면 사유 추가 없이 알 수 없는 상태가 된다(방향키로 히스토리를 불러오는 등). 단
      줄을 실행할 수 있는 제어 입력(`control`)을 알 수 없는 상태에서 보내면 판정 불가다.
    - 알 수 없는 상태에서 보이는 글자나 줄 끝을 보내면 판정 불가다. 같은 입력 안의 줄 끝도 같다
      (`"\\x1b[A\\r"`).
    - 보낸 글이 `_MAX_LINE_CHARS`를 넘으면 판정 불가로 보고 알 수 없는 상태가 된다.
    알 수 없는 상태는 Ctrl-C만 보내거나 에이전트 명령이 정상 종료할 때까지 이어진다. 그동안에도
    분류할 글은 아는 만큼 만든다(파괴적 근거를 놓치지 않게).
    """
    if not _EDIT_CONTROL.search(text):
        sent = before.text + text.replace("\r\n", "\n").replace("\r", "\n")
        return _finish_input(sent, before.unknown if text else None, before.unknown)
    units = _input_units(text)
    kinds = [_unit_kind(unit) for unit in units]
    mixed = "visible" in kinds and any(kind not in ("visible", "end") for kind in kinds)
    reason = _LINE_MIXED if mixed else None
    sent, state = before.text, before.unknown
    for unit, kind in zip(units, kinds, strict=True):
        if kind in ("visible", "end"):
            if state is not None:
                reason = reason or state
            sent += "\n" if kind == "end" else unit
        elif mixed:
            continue
        elif kind == "interrupt":
            sent, state = "", None
        elif kind == "quiet":
            state = state or _LINE_AFTER_CONTROL
        else:  # 줄을 실행할 수 있는 제어 입력
            if state is not None:
                reason = reason or state
            state = _LINE_AFTER_CONTROL
    if mixed:
        state = _LINE_AFTER_MIXED
    return _finish_input(sent, reason, state)


def _finish_input(sent: str, reason: str | None, state: str | None) -> ComposedInput:
    if len(sent) > _MAX_LINE_CHARS:
        reason = reason or _LINE_TOO_LONG
        state = state or _LINE_TOO_LONG
    return ComposedInput(sent, reason, TerminalLine(sent[-_MAX_LINE_CHARS:], state))
