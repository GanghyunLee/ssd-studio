"""공유 터미널마다 에이전트가 보낸 입력 (docs 7).

셸은 입력 조각이 아니라 누적된 줄(이어 쓰기, 열린 따옴표 포함)을 실행한다. 그래서 명령 Tool은
터미널마다 그 터미널이 마지막으로 깨끗한 프롬프트였다고 아는 때 뒤로 에이전트가 보낸 글을 두고,
그 글 전체에 이번 입력을 붙여 분류한다. 비우는 때와 알 수 없는 상태로 두는 때는 Tool이 정한다
(에이전트 명령의 정상 종료, Ctrl-C, 제어 입력, 취소 등. `ssd_studio.agent.tools`).

메모리에만 둔다(서버를 다시 시작하면 터미널도 새로 열린다). 닫히거나 끝난 터미널의 상태는 Tool이
살아 있는 터미널을 알려 줄 때(`retain`) 지운다. 상태를 둔 터미널 수가 한도를 넘으면 어느 것도 골라
버릴 수 없으므로(버린 터미널을 깨끗한 줄로 잘못 보게 된다) 모두 버리고, 서버를 다시 시작할 때까지
모든 터미널의 줄을 알 수 없는 것으로 본다. 모든 메서드는 동기이고 이벤트 루프에서만 불린다(Tool의
승인 평가와 실행). 그래서 잠금을 두지 않는다.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from dataclasses import dataclass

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
