"""DB connection input is kept separate from public source metadata."""

import re
import ssl
from dataclasses import dataclass, field
from ipaddress import IPv6Address
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator, model_validator

DbEngine = Literal["mysql", "oracle"]
DbPassword = Annotated[SecretStr, Field(max_length=4096)]


class DbParameter(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    type: Literal["text", "number", "date"]
    value: str = Field(min_length=1, max_length=2000, repr=False)


OracleName = Annotated[str, Field(min_length=1, max_length=128, pattern=r"^[^.\x00-\x1f]+$")]


class OracleSelection(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    owner: OracleName
    tables: tuple[OracleName, ...] | None = Field(min_length=1, max_length=1000)

    @field_validator("tables")
    @classmethod
    def _unique_tables(cls, tables: tuple[str, ...] | None) -> tuple[str, ...] | None:
        return None if tables is None else tuple(dict.fromkeys(tables))


type OracleScope = tuple[OracleSelection, ...] | None


class DbCatalog(BaseModel):
    names: list[str]
    truncated: bool
    own_schema: bool = Field(default=False, exclude_if=lambda value: not value)


class DbSourceSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    name: str = Field(min_length=1, max_length=128)
    engine: DbEngine
    host: str = Field(min_length=1, max_length=253, repr=False)
    port: int = Field(ge=1, le=65535, strict=True)
    database: str = Field(min_length=1, max_length=255, repr=False)
    username: str = Field(min_length=1, max_length=255, repr=False)
    tls: bool = Field(default=True, strict=True)
    oracle_sid: bool = Field(default=False, strict=True, exclude_if=lambda value: not value)
    oracle_scope: OracleScope = Field(
        default=None, max_length=128, exclude_if=lambda value: value is None
    )

    def scope_members(self) -> dict[str, set[str] | None] | None:
        if self.oracle_scope is None:
            return None
        return {
            item.owner: None if item.tables is None else set(item.tables)
            for item in self.oracle_scope
        }

    @field_validator("name", "username", "database")
    @classmethod
    def _nonempty(cls, value: str) -> str:
        if not value.strip() or not value.isprintable():
            raise ValueError("이름과 접속 정보를 확인하세요.")
        return value.strip()

    @field_validator("host")
    @classmethod
    def _host(cls, value: str) -> str:
        # Used as an HTTP CONNECT authority and as a separate driver parameter.
        if ":" in value and "%" not in value:
            try:
                return str(IPv6Address(value))
            except ValueError:
                raise ValueError("호스트 이름 또는 IP 주소를 입력하세요.") from None
        if not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]*", value):
            raise ValueError("호스트 이름 또는 IP 주소를 입력하세요.")
        return value

    @model_validator(mode="after")
    def _oracle_target(self) -> Self:
        if self.oracle_scope is not None:
            if self.engine != "oracle" or len({s.owner for s in self.oracle_scope}) != len(
                self.oracle_scope
            ):
                raise ValueError("Oracle 스키마를 확인하세요.")
            if sum(len(s.tables or ()) for s in self.oracle_scope) > 1000:
                raise ValueError("개별 테이블은 최대 1,000개까지 선택하세요.")
        if self.oracle_sid and self.engine != "oracle":
            raise ValueError("SID는 Oracle에서만 사용할 수 있습니다.")
        if self.engine == "oracle" and not re.fullmatch(r"[\w.$#-]+", self.database):
            raise ValueError("Oracle 서비스 이름 또는 SID를 입력하세요.")
        return self


class StoredDbSource(DbSourceSettings):
    id: str = Field(min_length=1)
    revision: int = Field(ge=1, strict=True)

    @property
    def key(self) -> str:
        return f"{self.id}-{self.revision}"


class DbTabSnapshot(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    sql: tuple[Annotated[str, Field(max_length=16000)], ...] = Field(
        min_length=1, max_length=8, repr=False
    )
    selected: int = Field(ge=0, strict=True)

    @model_validator(mode="after")
    def _selection(self) -> Self:
        if self.selected >= len(self.sql):
            raise ValueError("선택한 SQL 탭을 확인하세요.")
        return self


class StoredDbTabs(BaseModel):
    generation: int = Field(ge=1, strict=True)
    source_id: str
    tabs: DbTabSnapshot | None


class DbFavoriteInput(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    name: str = Field(min_length=1, max_length=128)
    folder: str = Field(max_length=128)
    sql: str = Field(min_length=1, max_length=16000, repr=False)

    @field_validator("name", "folder")
    @classmethod
    def _label(cls, value: str) -> str:
        if value and (not value.isprintable() or not value.strip()):
            raise ValueError("이름과 폴더를 확인하세요.")
        return value.strip()

    @field_validator("sql")
    @classmethod
    def _sql(cls, value: str) -> str:
        if not value.strip() or "\0" in value:
            raise ValueError("SQL을 확인하세요.")
        return value


class DbFavorite(DbFavoriteInput):
    id: str = Field(min_length=1)


class StoredDbFavorite(BaseModel):
    source_id: str = Field(min_length=1)
    favorite: DbFavorite


class DbSourceInput(DbSourceSettings):
    # Only new connections default to TCP. Legacy saved settings keep their TLS default.
    tls: bool = Field(default=False, strict=True)
    password: DbPassword = Field(repr=False)


class DbSourceEdit(DbSourceSettings):
    password: DbPassword | None = Field(default=None, repr=False)


@dataclass(frozen=True, slots=True)
class DbNetwork:
    proxy: str | None = field(repr=False)
    ssl_context: ssl.SSLContext


class DbColumn(BaseModel):
    name: str
    type: str
    nullable: bool | None = None
    comment: str | None = None


class DbSchema(BaseModel):
    engine: DbEngine
    tables: list[str] = Field(default_factory=list)
    table_comment: str | None = None
    columns: list[DbColumn] = Field(default_factory=list)
    truncated: bool = False


class DbColumnMatch(BaseModel):
    table: str
    column: str
    type: str
    comment: str | None = None


class DbColumns(BaseModel):
    engine: DbEngine
    columns: list[DbColumnMatch]
    truncated: bool = False


class DbKey(BaseModel):
    name: str
    columns: list[str]
    index_name: str | None = None


class DbIndexColumn(BaseModel):
    column: str
    direction: Literal["ASC", "DESC"] | None = None


class DbIndex(BaseModel):
    name: str
    unique: bool | None
    columns: list[DbIndexColumn]


class DbIndexes(BaseModel):
    engine: DbEngine
    table: str
    primary_key: DbKey | None = None
    unique_keys: list[DbKey] = Field(default_factory=list)
    indexes: list[DbIndex] = Field(default_factory=list)
    truncated: bool = False


class DbGrid(BaseModel):
    columns: list[str]
    rows: list[list[str | None]]
    truncated: bool = False


class DbResult(DbGrid):
    plan: DbGrid | None = None
    plan_error: str | None = None


class DbRelation(BaseModel):
    table: str
    column: str
    referenced_table: str
    referenced_column: str
    # Internal grouping metadata. The ERD API returns only the four names above.
    constraint_name: str = Field(exclude=True)

    @property
    def constraint_key(self) -> tuple[str, str, str]:
        return self.table, self.constraint_name, self.referenced_table


class DbRelations(BaseModel):
    relations: list[DbRelation]
    truncated: bool = False
