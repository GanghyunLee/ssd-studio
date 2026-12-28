"""Small shared vocabulary. References and actual data types belong to each engine."""

import re
from collections.abc import Sequence
from typing import Annotated, Literal

from pydantic import Field

from ssd_studio.errors import InvalidRequestError

type Name = Annotated[str, Field(min_length=1, max_length=255)]
type Operator = Literal["eq", "ne", "gt", "gte", "lt", "lte", "contains"]
type Operand = Annotated[str, Field(max_length=240)] | float | int
type Aggregate = Literal["count", "sum", "avg", "min", "max"]
type Order = Literal["asc", "desc"]
type Limit = Annotated[int, Field(strict=True, ge=1, le=1000)]
type Terms = Annotated[
    list[Annotated[str, Field(min_length=1, max_length=128, pattern=r"\S")]],
    Field(min_length=1, max_length=12),
]


def validate_operand(op: Operator, value: Operand, *, dates: bool = False) -> None:
    if op == "contains" and (not isinstance(value, str) or not value):
        raise ValueError("contains needs nonempty text")
    if op in {"gt", "gte", "lt", "lte"} and isinstance(value, str) and not dates:
        raise ValueError("Ordering requires a number")


def validate_query(
    *,
    columns: Sequence[object],
    conditions: Sequence[object],
    any_of: Sequence[Sequence[object]],
    aggregate: Aggregate | None,
    measure: object | None,
    group_by: object | None,
    order_by: object | None,
    order: Order | None,
    limit: int | None,
) -> None:
    if len(conditions) + sum(map(len, any_of)) > 12:
        raise ValueError("Supply at most 12 conditions in total")
    if len(set(columns)) != len(columns):
        raise ValueError("Duplicate projection")
    if aggregate:
        if columns or (aggregate != "count") != (measure is not None):
            raise ValueError("Omit columns. Supply measure except for row count")
        if order_by is not None and order_by != group_by:
            raise ValueError("Sort by group_by or omit order_by to sort by aggregate")
    elif group_by is not None or measure is not None:
        raise ValueError("group_by and measure require aggregate")
    elif order and order_by is None:
        raise ValueError("Specify order_by for raw rows")
    if limit is not None and not 1 <= limit <= 1000:
        raise ValueError("limit must be 1..1000")


def name_rank(name: str, terms: list[str]) -> int | None:
    """Search suggestions only. Never use this ranking to authorize a reference."""
    folded = name.casefold()
    compact = re.sub(r"[\s_-]", "", folded)
    words = re.split(r"[\s_-]+", folded)
    ranks: list[int] = []
    for term in terms:
        token = term.casefold()
        key = re.sub(r"[\s_-]", "", token)
        if folded == token:
            return 0
        if key and key == compact:
            ranks.append(1)
        elif token in words:
            ranks.append(2)
        elif token in folded or (key and key in compact):
            ranks.append(3)
    return min(ranks, default=None)


class ColumnError(InvalidRequestError):
    def __init__(self, message: str, code: str, candidates: list[str]):
        super().__init__(message, code=code)
        self.candidates = candidates


def column_error(name: str, names: list[str]) -> InvalidRequestError:
    if names.count(name) > 1:
        return ColumnError(
            "중복된 열 이름입니다. 원본 열 주소를 지정하세요.", "ambiguous_column", []
        )
    matches = sorted(
        (rank, index, field)
        for index, field in enumerate(dict.fromkeys(names))
        if (rank := name_rank(field, [name])) is not None
    )
    return ColumnError(
        "열 이름을 확인하세요. 후보가 여러 개면 사용자에게 확인하세요.",
        "unknown_column",
        [field for _, _, field in matches[:5]],
    )
