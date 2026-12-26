"""Studio 명령 하나의 실행 상태와 화면 표식 추적, 결과 수집."""

from __future__ import annotations

import asyncio
from collections.abc import Callable

from ssd_studio.terminal.screen import ScreenText
from ssd_studio.terminal.sentinel import END_ABRUPT, CommandScript

_HEAD_CAPTURE_LINES = 400
_OMITTED = "\n… [출력 {count}자 생략] …\n"


class TrackedCommand:
    """터미널에 전송한 Studio 명령 하나의 추적 상태."""

    def __init__(
        self,
        script: CommandScript,
        mark: int,
        done: asyncio.Future[None],
        *,
        nonce: str,
        prompt_id: int | None,
        artifact: bool = False,
    ) -> None:
        self.script = script
        self.mark = mark  # 명령을 입력한 시점의 커서 줄
        self.scan_from = mark
        self.out_start: int | None = None  # START 표식 다음 줄
        self.end: tuple[int, int] | None = None  # END 표식의 (줄, 열)
        self.exit_code: int | None = None
        self.abrupt = False  # END는 나왔지만 exit code가 없다
        self.typed = False  # 명령을 터미널에 쓰기 시작했다(`_write`가 쓰기 직전에 켠다)
        self.interrupted = False
        self.head: str | None = None  # 출력이 히스토리 한도를 넘을 때를 대비한 앞부분
        self.done = done
        self.handoff: asyncio.Future[None] | None = None
        self.sudo_prompt = False
        self.prompt_timer: asyncio.TimerHandle | None = None
        self.prompt_seen = asyncio.Event()
        self.nonce = nonce
        self.prompt_id = prompt_id
        self.artifact = artifact
        self.cancel_requested = False
        self.osc_started = False
        self.osc_code: int | None = None
        self.osc_end: tuple[int, int] | None = None
        self.returned = False
        self.sentinel_completed = False

    @property
    def handed_off(self) -> bool:
        return self.handoff is not None and self.handoff.done()

    def finish(self) -> None:
        if self.prompt_timer is not None:
            self.prompt_timer.cancel()
            self.prompt_timer = None
        self.sudo_prompt = False
        if not self.done.done():
            self.done.set_result(None)

    def rebase(self, screen_top: int) -> None:
        """화면의 줄이 다시 나뉘었다(reflow). 화면에 있던 줄 번호는 버리고 다시 찾게 한다."""
        self.mark = min(self.mark, screen_top)
        self.scan_from = min(self.scan_from, screen_top)
        if self.out_start is not None and self.out_start > screen_top:
            self.out_start = None

    def scan(
        self, screen: ScreenText, on_started: Callable[[TrackedCommand], None], max_chars: int
    ) -> bool:
        """새로 그려진 줄에서 표식을 찾는다. END를 찾으면 True."""
        lines = screen.logical_lines(self.scan_from)
        if self.out_start is None:
            for _, end, text in lines:
                if self.script.start.search(text):
                    self.out_start = end
                    on_started(self)
                    break
        # END는 START 아래쪽에서만, START를 본 뒤에만 찾지 않는다. 명령이 커서를 화면 위로 옮겨
        # 다시 그리면 END가 START보다 위에 찍히거나 START 줄이 덮어쓰인다. 숫자까지 채워진 END는
        # 이 명령의 실제 출력에만 있으므로(되울림에는 없다) 어디에 있든 명령이 끝난 것이다.
        for begin, _, text in lines:
            found = self.script.end.search(text)
            if found:
                self.end = (begin, found.start())
                if found.group(1) == END_ABRUPT:
                    self.abrupt = True
                else:
                    if self.osc_code is None:
                        self.exit_code = int(found.group(1))
                    self.sentinel_completed = True
                return True
        # 화면에 있는 줄은 아직 쓰이는 중이거나 다시 그려질 수 있어 다음에 다시 본다. 화면 위로 걸친
        # 줄의 앞부분은 logical_lines가 거슬러 올라가 붙여 준다.
        self.scan_from = screen.screen_line
        if (
            self.head is None
            and self.out_start is not None
            and screen.cursor_line - self.out_start >= _HEAD_CAPTURE_LINES
        ):
            head_lines = screen.logical_lines(self.out_start, limit=_HEAD_CAPTURE_LINES)
            self.head = "\n".join(text for _, _, text in head_lines)[: max_chars // 4]
        return False

    def collect_output(self, screen: ScreenText, max_chars: int) -> tuple[str, bool]:
        texts: list[str] = []
        start = self.out_start
        end = self.end
        if end is not None and (start is None or end[0] < start):
            # START 줄이 덮어쓰였거나 END가 그 위에 찍혔다. 명령이 화면을 위에서부터 다시 그린
            # 경우다. 지금 화면에서 END 위쪽이 남은 출력이다.
            start = min(screen.screen_line, end[0])
        if start is None:
            # START도 END도 나오지 않았다(셸이 다른 프로그램을 실행 중이거나 아직 준비되지 않음).
            # 원인을 알 수 있게 명령을 입력한 뒤의 화면을 그대로 돌려준다.
            texts = [text for _, _, text in screen.logical_lines(self.mark)]
        else:
            for begin, _, text in screen.logical_lines(start):
                if begin < start:
                    continue
                if end is not None and begin >= end[0]:
                    if begin == end[0]:
                        texts.append(text[: end[1]])
                    break
                texts.append(text)
        while texts and not texts[-1].strip():
            texts.pop()
        first = 0
        while first < len(texts) and not texts[first].strip():
            first += 1
        del texts[:first]
        output = "\n".join(texts)
        truncated = False
        if self.out_start is not None and self.out_start < screen.first_line:
            # 출력이 히스토리 한도를 넘어 앞부분이 밀려났다.
            truncated = True
            if self.head:
                output = self.head + "\n… [중간 출력 생략] …\n" + output
        if len(output) > max_chars:
            head = max_chars // 4
            tail = max_chars - head
            omitted = len(output) - max_chars
            output = output[:head] + _OMITTED.format(count=omitted) + output[-tail:]
            truncated = True
        return output, truncated
