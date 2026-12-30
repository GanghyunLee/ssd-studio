"""Workbook access confined to the Excel worker thread."""

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from threading import Event
from typing import Protocol


@dataclass(frozen=True)
class ExcelLayout:
    top: int
    left: int
    bottom: int
    header_row: int
    headers: tuple[str, ...]
    selection: str | None = None


@dataclass(frozen=True)
class ExcelGrid:
    layout: ExcelLayout
    rows: Iterable[list[object]]
    read_columns: Callable[[list[int], bool], Iterable[list[object]]] | None = None


class ExcelPort(Protocol):
    def books(self) -> list[dict[str, str]]: ...
    def sheets(self, book_id: str) -> list[str]: ...
    def sheet_identity(self, book_id: str, sheet: str) -> object: ...
    def sheet_identities(
        self, book_id: str, names: list[str], cancelled: Event
    ) -> list[object]: ...
    def selection(self, book_id: str, header_index: int) -> tuple[str, object, ExcelLayout]: ...
    def headers(
        self,
        book_id: str,
        sheet: str,
        *,
        header_row: int | None = None,
        selection: str | None = None,
        header_index: int | None = None,
    ) -> ExcelLayout: ...
    def read(
        self,
        book_id: str,
        sheet: str,
        *,
        header_row: int | None = None,
        selection: str | None = None,
        restricted: bool = False,
        cancelled: Event | None = None,
    ) -> ExcelGrid: ...
    def filter(
        self,
        book_id: str,
        sheet: str,
        criteria: dict[int, str],
        *,
        expected_sheet: object,
        expected_layout: ExcelLayout,
    ) -> object: ...
    def insert(
        self,
        book_id: str,
        sheet: str,
        kind: str,
        labels: list[str],
        values: list[float],
        *,
        expected_sheet: object,
        expected_layout: ExcelLayout,
    ) -> object: ...
    def undo(self, book_id: str, sheet: str, change: object, *, expected_sheet: object) -> None: ...
    def close(self) -> None: ...
