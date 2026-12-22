"""사용자 전용 NVMe 관리 명령 프로파일. QEMU와 공유하는 형식은 아키텍처 §5.5.6."""

from __future__ import annotations

import hashlib
import sqlite3
import struct
import uuid
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from ssd_studio.errors import ConflictError, NotFoundError, UnavailableError

ProfileId = Annotated[str, Field(pattern="^[0-9a-f]{32}$")]
Revision = Annotated[str, Field(pattern="^[0-9a-f]{64}$")]
ProfileName = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=64, pattern=r"^[^\p{C}]+$"),
]
Word = Annotated[int, Field(ge=0, le=0xFFFFFFFF)]
Hex = Annotated[
    str, StringConstraints(max_length=131072, pattern="^([0-9a-fA-F]{2})*$", to_lower=True)
]
Source = Literal["captured", "defined"]
IDENTIFY, GET_LOG, SEND, RECEIVE = 6, 2, 129, 130
# Queue management, Identify, Abort, Set/Get Features, Asynchronous Event Request.
EMULATED = {0, 1, 4, 5, IDENTIFY, 8, 9, 10, 12}


class Command(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    opcode: int = Field(ge=0, le=255)
    nsid: Word
    cdw: list[Word] = Field(min_length=6, max_length=6)
    offset: int = Field(ge=0, le=2**53 - 1)
    length: int = Field(ge=0, le=65536)
    payload: Hex

    @model_validator(mode="after")
    def validate_command(self) -> Self:
        if self.opcode == GET_LOG:
            if not self.length or self.length % 4 or self.offset % 4:
                raise ValueError("로그 길이는 양수이며 길이와 위치는 4바이트 단위여야 합니다.")
            if self.cdw[0] >> 16 or self.cdw[1] & 0xFFFF or any(self.cdw[2:4]):
                raise ValueError("로그 NUMD와 CDW12~13은 0으로 입력하세요.")
        elif self.offset:
            raise ValueError("로그에만 위치를 지정할 수 있습니다.")
        if self.opcode == IDENTIFY and self.length != 4096:
            raise ValueError("Identify 응답은 4096바이트입니다.")
        if self.opcode in (SEND, RECEIVE) and self.cdw[1]:
            raise ValueError("Security 명령의 CDW11은 0으로 입력하세요.")
        if len(self.payload) != (self.length * 2 if self.opcode == SEND else 0):
            raise ValueError("Security Send 입력 길이를 확인하세요. 다른 명령은 입력이 없습니다.")
        return self

    def key(self) -> tuple:
        return self.opcode, self.nsid, tuple(self.cdw), self.offset, self.length, self.payload


class Rule(Command):
    status: int = Field(ge=0, le=0x7FFF)
    data: Hex
    source: Source = "defined"

    @model_validator(mode="after")
    def validate_response(self) -> Self:
        if self.opcode not in (IDENTIFY, GET_LOG, SEND, RECEIVE):
            raise ValueError("지원하지 않는 규칙 opcode입니다.")
        size = 0 if self.status or self.opcode == SEND else self.length
        if len(self.data) != size * 2:
            raise ValueError("응답 길이가 요청과 다릅니다. 실패 또는 Send 응답은 비워 두세요.")
        return self


class Replay(BaseModel):
    action: Literal["respond", "emulate", "abort"]
    status: int | None
    data: str = ""
    source: Source | None = None


class ProfileDraft(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    name: ProfileName
    rules: list[Rule] = Field(min_length=1, max_length=128)

    @model_validator(mode="after")
    def validate_rules(self) -> Self:
        if sum(len(r.payload) + len(r.data) for r in self.rules) > 2 * 1024**2:
            raise ValueError("프로파일 데이터는 1 MiB 이하여야 합니다.")
        if len({r.key() for r in self.rules}) != len(self.rules):
            raise ValueError("같은 명령을 두 번 정의할 수 없습니다.")
        return self


class ProfileUpdate(ProfileDraft):
    revision: Revision


class ProfileRef(BaseModel):
    id: ProfileId
    name: ProfileName
    revision: Revision


class ProfileSummary(ProfileRef):
    rule_count: int
    captured_count: int


class ProfileList(BaseModel):
    profiles: list[ProfileSummary]


class Profile(ProfileUpdate):
    id: ProfileId

    def replay(self, command: Command) -> Replay:
        key = command.key()
        for rule in self.rules:
            if rule.key() == key:
                return Replay(
                    action="respond", status=rule.status, data=rule.data, source=rule.source
                )
        if command.opcode in EMULATED:
            return Replay(action="emulate", status=None)
        return Replay(action="abort", status=7)

    def binary(self) -> bytes:
        data = bytearray(struct.pack("<8sI", b"SSDFDR01", len(self.rules)))
        for rule in self.rules:
            payload = bytes.fromhex(rule.payload)
            response = bytes.fromhex(rule.data)
            data.extend(
                struct.pack(
                    "<8IQ4I",
                    rule.opcode,
                    rule.nsid,
                    *rule.cdw,
                    rule.offset,
                    rule.length,
                    rule.status,
                    len(payload),
                    len(response),
                )
            )
            data.extend(payload)
            data.extend(response)
        return bytes(data)


class ProfileService:
    """한 트랜잭션 안에서 이전 출처와 revision을 확인한다. 목록에는 원문을 싣지 않는다."""

    def __init__(self, data_dir: Path) -> None:
        self._path = data_dir / "ssd-profiles.sqlite3"

    @contextmanager
    def _database(self) -> Iterator[sqlite3.Connection]:
        try:
            with closing(sqlite3.connect(self._path)) as db, db:
                db.row_factory = sqlite3.Row
                db.execute("""CREATE TABLE IF NOT EXISTS profiles (
                    id TEXT PRIMARY KEY, name TEXT NOT NULL, revision TEXT NOT NULL,
                    rule_count INTEGER NOT NULL, captured_count INTEGER NOT NULL, body TEXT NOT NULL
                )""")
                yield db
        except (sqlite3.Error, ValueError) as exc:
            raise UnavailableError("SSD 프로파일 저장소를 읽거나 쓸 수 없습니다.") from exc

    def summaries(self) -> ProfileList:
        with self._database() as db:
            rows = db.execute(
                "SELECT id,name,revision,rule_count,captured_count FROM profiles ORDER BY name,id"
            )
            return ProfileList(profiles=[ProfileSummary(**dict(row)) for row in rows])

    @staticmethod
    def _read(db: sqlite3.Connection, profile_id: str, revision: str | None) -> Profile:
        row = db.execute("SELECT body,revision FROM profiles WHERE id=?", (profile_id,)).fetchone()
        if not row:
            raise NotFoundError("SSD 프로파일을 찾을 수 없습니다.")
        if hashlib.sha256(row["body"].encode()).hexdigest() != row["revision"]:
            raise UnavailableError("SSD 프로파일 내용이 손상되었습니다.")
        if revision is not None and revision != row["revision"]:
            raise ConflictError("SSD 프로파일이 변경되었습니다. 다시 조회하세요.")
        draft = ProfileDraft.model_validate_json(row["body"])
        return Profile(id=profile_id, revision=row["revision"], name=draft.name, rules=draft.rules)

    def get(self, profile_id: str, revision: str | None = None) -> Profile:
        with self._database() as db:
            return self._read(db, profile_id, revision)

    @staticmethod
    def _write(db: sqlite3.Connection, profile_id: str, name: str, rules: list[Rule]) -> Profile:
        body = ProfileDraft(name=name, rules=rules).model_dump_json()
        revision = hashlib.sha256(body.encode()).hexdigest()
        db.execute(
            "INSERT OR REPLACE INTO profiles VALUES(?,?,?,?,?,?)",
            (
                profile_id,
                name,
                revision,
                len(rules),
                sum(rule.source == "captured" for rule in rules),
                body,
            ),
        )
        return Profile(id=profile_id, revision=revision, name=name, rules=rules)

    def create(self, draft: ProfileDraft, *, captured: bool = False) -> Profile:
        rules = [
            r.model_copy(update={"source": "captured" if captured else "defined"})
            for r in draft.rules
        ]
        with self._database() as db:
            return self._write(db, uuid.uuid4().hex, draft.name, rules)

    def update(self, profile_id: str, change: ProfileUpdate) -> Profile:
        with self._database() as db:
            db.execute("BEGIN IMMEDIATE")
            old = self._read(db, profile_id, change.revision)
            originals = {r.key(): r for r in old.rules if r.source == "captured"}
            rules = []
            for rule in change.rules:
                original = originals.get(rule.key())
                if original and (original.status, original.data) == (rule.status, rule.data):
                    rules.append(original)
                else:
                    rules.append(rule.model_copy(update={"source": "defined"}))
            return self._write(db, profile_id, change.name, rules)

    def delete(self, profile_id: str, revision: str) -> None:
        with self._database() as db:
            db.execute("BEGIN IMMEDIATE")
            self._read(db, profile_id, revision)
            db.execute("DELETE FROM profiles WHERE id=?", (profile_id,))
