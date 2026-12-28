"""In-memory Excel result snapshots. Decode only blocks intersecting a requested page."""

import json
import zlib
from bisect import bisect_right
from collections.abc import Iterable, Iterator
from threading import Event

from ssd_studio.errors import UnavailableError

type Cell = str | float | int | bool | None
MAX_ROWS = 500
MAX_TEXT = 500_000


class TableRows:
    def __init__(self, rows: Iterable[list[Cell]], width: int) -> None:
        self.total = 0
        self.page_size = max(1, min(MAX_ROWS, 10_000 // width))
        self.text_size = 0
        self._starts: list[int] = []
        self._blocks: list[bytes] = []
        block: list[list[Cell]] = []
        block_text = longest = 0
        for row in rows:
            size = sum(len(v) for v in row if isinstance(v, str))
            if block and (len(block) == self.page_size or block_text + size > MAX_TEXT):
                self._append(block)
                block = []
                block_text = 0
            block.append(row)
            block_text += size
            longest = max(longest, size)
            self.text_size += size
        if block:
            self._append(block)
        if self.text_size > MAX_TEXT:
            self.page_size = min(self.page_size, max(1, MAX_TEXT // longest))

    def _append(self, block: list[list[Cell]]) -> None:
        self._starts.append(self.total)
        self._blocks.append(zlib.compress(json.dumps(block, separators=(",", ":")).encode(), 1))
        self.total += len(block)

    def read(
        self, offset: int = 0, limit: int | None = None, *, cancelled: Event | None = None
    ) -> Iterator[list[Cell]]:
        stop = self.total if limit is None else min(self.total, offset + limit)
        if offset >= stop:
            return
        index = bisect_right(self._starts, offset) - 1
        while index < len(self._blocks) and (start := self._starts[index]) < stop:
            if cancelled is not None and cancelled.is_set():
                raise UnavailableError("Excel 조회를 취소했습니다.")
            rows = json.loads(zlib.decompress(self._blocks[index]))
            yield from rows[max(0, offset - start) : stop - start]
            index += 1
