"""STA-owned Excel header handles and immutable per-run input selections."""

from collections import OrderedDict
from dataclasses import dataclass
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

from ssd_studio.errors import ConflictError, InvalidRequestError, NotFoundError
from ssd_studio.services.excel_columns import MAX_COLUMN, Address, column_number
from ssd_studio.services.excel_port import ExcelLayout, ExcelPort


def scope_indices(layout: ExcelLayout, addresses: list[str]) -> list[int]:
    try:
        indices = sorted(column_number(address) - layout.left for address in addresses)
    except ValueError:
        raise InvalidRequestError("선택한 열 주소를 확인하세요.") from None
    if indices[0] < 0 or indices[-1] >= len(layout.headers) or len(set(indices)) != len(indices):
        raise InvalidRequestError("선택한 열이 원본 범위를 벗어나거나 중복됩니다.")
    return indices


class SheetPick(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    sheet: str = Field(min_length=1, max_length=255)
    catalog_id: str | None = Field(default=None, min_length=1, max_length=128)
    header_id: str | None = Field(min_length=1, max_length=128)
    columns: list[Address] | None = Field(min_length=1, max_length=MAX_COLUMN)


@dataclass(frozen=True)
class Binding:
    book_id: str
    sheet: str
    identity: object
    layout: ExcelLayout
    indices: list[int] | None = None

    def verify(self, port: ExcelPort, *, headers: bool = False) -> None:
        if port.sheet_identity(self.book_id, self.sheet) != self.identity:
            raise ConflictError("선택한 시트가 교체됐습니다. 다시 선택하세요.")
        if (
            headers
            and port.headers(
                self.book_id,
                self.sheet,
                header_row=self.layout.header_row,
                selection=self.layout.selection,
            )
            != self.layout
        ):
            raise ConflictError("선택한 헤더나 범위가 변경됐습니다. 다시 확인하세요.")


type Scope = dict[str, Binding]


class ExcelScopes:
    def __init__(self) -> None:
        # Retain only layouts, never a second copy of the column preview rows.
        self.headers: OrderedDict[str, Binding] = OrderedDict()
        self.catalogs: OrderedDict[str, tuple[str, dict[str, object]]] = OrderedDict()
        self.applied: OrderedDict[str, Scope] = OrderedDict()

    def remember_catalog(self, token: str, book_id: str, identities: dict[str, object]) -> None:
        self.catalogs[token] = book_id, identities
        if len(self.catalogs) > 128:
            self.catalogs.popitem(last=False)

    def remember(self, header_id: str, binding: Binding) -> None:
        self.headers[header_id] = binding
        if len(self.headers) > 4096:
            self.headers.popitem(last=False)

    def header(self, book_id: str, sheet: str, header_id: str) -> Binding:
        binding = self.headers.get(header_id)
        if not binding or binding.book_id != book_id or binding.sheet != sheet:
            raise ConflictError("선택한 헤더가 만료됐거나 대상이 다릅니다. 다시 확인하세요.")
        self.headers.move_to_end(header_id)
        return binding

    def bind(self, port: ExcelPort, book_id: str, pick: SheetPick) -> Binding:
        if pick.catalog_id is not None:
            snapshot = self.catalogs.get(pick.catalog_id)
            if not snapshot or snapshot[0] != book_id or pick.sheet not in snapshot[1]:
                raise ConflictError("시트 목록이 만료됐거나 대상이 다릅니다. 다시 선택하세요.")
            self.catalogs.move_to_end(pick.catalog_id)
            expected = snapshot[1][pick.sheet]
        else:
            expected = None
        if pick.header_id is None:
            if expected is None:
                raise InvalidRequestError("시트 목록을 다시 확인하세요.")
            if pick.columns is not None:
                raise InvalidRequestError("열을 제한하려면 헤더를 먼저 확인하세요.")
            if port.sheet_identity(book_id, pick.sheet) != expected:
                raise ConflictError("선택한 시트가 교체됐습니다. 다시 선택하세요.")
            layout = port.headers(book_id, pick.sheet)
            binding = Binding(book_id, pick.sheet, expected, layout)
            binding.verify(port)
            return binding
        header = self.header(book_id, pick.sheet, pick.header_id)
        if expected is not None and header.identity != expected:
            raise ConflictError("시트 목록과 헤더의 대상이 다릅니다. 다시 선택하세요.")
        header.verify(port, headers=True)
        if pick.columns is None:
            return header
        indices = scope_indices(header.layout, pick.columns)
        return Binding(book_id, pick.sheet, header.identity, header.layout, indices)

    def save(self, scope: Scope) -> str:
        if not scope:
            raise InvalidRequestError("시트를 선택하세요.")
        token = uuid4().hex
        self.applied[token] = scope
        if len(self.applied) > 32:
            self.applied.popitem(last=False)
        return token

    def get(self, book_id: str, token: str) -> Scope:
        scope = self.applied.get(token)
        if not scope or next(iter(scope.values())).book_id != book_id:
            raise NotFoundError("조회 범위가 만료됐거나 대상이 다릅니다. 범위를 다시 적용하세요.")
        self.applied.move_to_end(token)
        return scope
