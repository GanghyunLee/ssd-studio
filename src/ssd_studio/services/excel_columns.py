"""Resolve names and Excel column letters without ever treating a name as an address."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Annotated

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

from ssd_studio.errors import InvalidRequestError
from ssd_studio.services.data_plan import column_error

MAX_COLUMN = 16_384
MAX_RESULT_COLUMNS = 1_000
MAX_FILTER_COLUMNS = 1_000


def column_number(address: str) -> int:
    if not re.fullmatch("[A-Za-z]{1,3}", address):
        raise ValueError("Expected an Excel column letter, A to XFD")
    number = 0
    for char in address.upper():
        number = number * 26 + ord(char) - ord("A") + 1
    if number > MAX_COLUMN:
        raise ValueError("Column exceeds XFD")
    return number


def column_letter(number: int) -> str:
    if not 1 <= number <= MAX_COLUMN:
        raise ValueError("Column outside A to XFD")
    letters = ""
    while number:
        number, digit = divmod(number - 1, 26)
        letters = chr(ord("A") + digit) + letters
    return letters


def _normalize(address: str) -> str:
    return column_letter(column_number(address.strip()))


def _spans(value: str) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    for part in value.split(","):
        start, separator, end = part.partition(":")
        left = column_number(start.strip())
        right = column_number(end.strip()) if separator else left
        if right < left or any(a <= right and b >= left for a, b in spans):
            raise ValueError("Reversed or overlapping Excel column ranges")
        spans.append((left, right))
    return spans


def _validate_range(value: str) -> str:
    _spans(value)
    return value


type Address = Annotated[str, AfterValidator(_normalize)]
type ProjectionRange = Annotated[
    str, Field(min_length=1, max_length=1024), AfterValidator(_validate_range)
]


class ColumnAddress(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    address: Address


type ColumnRef = Annotated[str, Field(min_length=1, max_length=255)] | ColumnAddress


@dataclass(frozen=True)
class Column:
    name: str
    address: str | None


def resolve(columns: list[Column], ref: ColumnRef) -> int:
    if isinstance(ref, ColumnAddress):
        for index, col in enumerate(columns):
            if col.address == ref.address:
                return index
        raise InvalidRequestError("선택한 데이터에 해당 열 주소가 없습니다.")
    name = ref.strip()
    if not name:
        raise InvalidRequestError("빈 이름 대신 원본 열 주소를 지정하세요.", code="unknown_column")
    matches = [i for i, col in enumerate(columns) if col.name == name]
    if len(matches) != 1:
        raise column_error(name, [col.name for col in columns if col.name])
    return matches[0]


def project_indices(columns: list[Column], ranges: str | None, refs: list[ColumnRef]) -> list[int]:
    if not ranges and not refs:
        return list(range(len(columns)))
    indices: list[int] = []
    if ranges:
        # Results may already be projected, reordered or aggregated. Only use
        # addresses still present in this table. Never fetch missing columns.
        available = sorted(
            (column_number(col.address), i)
            for i, col in enumerate(columns)
            if col.address is not None
        )
        for left, right in _spans(ranges):
            selected = [i for number, i in available if left <= number <= right]
            if not selected:
                raise InvalidRequestError("지정한 열 범위에 표시할 열이 없습니다.")
            indices.extend(selected)
    indices.extend(resolve(columns, ref) for ref in refs)
    if len(indices) != len(set(indices)):
        raise InvalidRequestError("같은 열을 두 번 선택했습니다. 주소와 이름을 확인하세요.")
    return indices
