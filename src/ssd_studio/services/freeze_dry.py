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

from ssd_studio.errors import ConflictError, InvalidRequestError, NotFoundError, UnavailableError
from ssd_studio.services.nvme_snapshot import MAX_COMMAND_BYTES

ProfileId = Annotated[str, Field(pattern="^[0-9a-f]{32}$")]
Revision = Annotated[str, Field(pattern="^[0-9a-f]{64}$")]
ProfileName = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=64, pattern=r"^[^\p{C}]+$"),
]
MAX_RULES = 16_384
MAX_PROFILE_BYTES = 64 * 1024**2
VendorState = Annotated[int, Field(ge=0, le=65535)]
Word = Annotated[int, Field(ge=0, le=0xFFFFFFFF)]
Hex = Annotated[
    str,
    StringConstraints(
        max_length=2 * MAX_COMMAND_BYTES, pattern="^([0-9a-fA-F]{2})*$", to_lower=True
    ),
]
Source = Literal["captured", "defined"]
IDENTIFY, GET_LOG, SEND, RECEIVE = 6, 2, 129, 130
# Queue management, Identify, Abort, Features, AER, namespace commands and Format.
EMULATED = {0, 1, 4, 5, IDENTIFY, 8, 9, 10, 12, 0x0D, 0x15, 0x80}
Serial = Annotated[str, StringConstraints(min_length=1, max_length=20, pattern=r"^ *[!-~][ -~]*$")]


def is_send(opcode: int) -> bool:
    return opcode == SEND or (opcode >= 0xC0 and opcode & 3 == 1)


class Command(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    opcode: int = Field(ge=0, le=255)
    nsid: Word
    cdw: list[Word] = Field(min_length=6, max_length=6)
    offset: int = Field(ge=0, le=2**53 - 1)
    length: int = Field(ge=0, le=MAX_COMMAND_BYTES)
    payload: Hex
    state: VendorState | None = None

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
        if self.opcode >= 0xC0 and self.opcode & 3 == 0 and self.length:
            raise ValueError("전송 없는 Vendor 명령의 길이는 0이어야 합니다.")
        if len(self.payload) != (self.length * 2 if is_send(self.opcode) else 0):
            raise ValueError("Send 입력 길이를 확인하세요. 다른 명령은 입력이 없습니다.")
        return self

    def request_key(self) -> tuple:
        return self.opcode, self.nsid, tuple(self.cdw), self.offset, self.length, self.payload

    def key(self) -> tuple:
        key = self.request_key()
        return key if self.state is None else (*key, self.state)


class Rule(Command):
    smart_base: Hex = ""
    next_state: VendorState | None = None
    result: Word = 0
    status: int = Field(ge=0, le=0x7FFF)
    data: Hex
    source: Source = "defined"

    @model_validator(mode="after")
    def validate_response(self) -> Self:
        if self.smart_base and not (
            self.status and self.full_smart() and len(self.smart_base) == 1024
        ):
            raise ValueError("SMART 기준값은 실패한 전체 조회의 이전 512바이트 응답만 허용합니다.")
        if self.opcode not in (IDENTIFY, GET_LOG, SEND, RECEIVE) and (
            self.opcode < 0xC0 or self.opcode & 3 == 3
        ):
            raise ValueError("지원하지 않는 규칙 opcode입니다.")
        if self.opcode < 0xC0 and (self.state is not None or self.next_state is not None):
            raise ValueError("상태 조건과 전이는 Vendor 명령에만 지정할 수 있습니다.")
        if self.status and self.next_state is not None:
            raise ValueError("오류 응답에는 상태 변경을 지정할 수 없습니다.")
        size = 0 if self.status or is_send(self.opcode) else self.length
        if len(self.data) != size * 2:
            raise ValueError("응답 길이가 요청과 다릅니다. 실패 또는 Send 응답은 비워 두세요.")
        return self

    def full_smart(self) -> bool:
        return (
            self.opcode == GET_LOG
            and self.cdw[0] & 255 == 2
            and not self.offset
            and self.length == 512
        )


class Replay(BaseModel):
    next_state: VendorState = 0
    result: Word = 0
    action: Literal["respond", "emulate", "abort"]
    status: int | None
    data: str = ""
    source: Source | None = None


class ProfileDraft(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    name: ProfileName
    serial: Serial | None = None
    rules: list[Rule] = Field(min_length=1, max_length=MAX_RULES)

    @model_validator(mode="after")
    def validate_rules(self) -> Self:
        if (
            sum(len(r.payload) + len(r.data) + len(r.smart_base) for r in self.rules)
            > 2 * MAX_PROFILE_BYTES
        ):
            raise ValueError("프로파일 데이터는 64 MiB 이하여야 합니다.")
        if len({r.key() for r in self.rules}) != len(self.rules):
            raise ValueError("같은 명령을 두 번 정의할 수 없습니다.")
        unconditional = {r.request_key() for r in self.rules if r.state is None}
        lengths = {}
        for rule in self.rules:
            if rule.opcode >= 0xC0:
                if rule.state is not None and rule.request_key() in unconditional:
                    raise ValueError("같은 Vendor 요청에 조건부와 무조건 규칙을 섞을 수 없습니다.")
                key = (rule.opcode, rule.nsid, tuple(rule.cdw))
                if lengths.setdefault(key, rule.length) != rule.length:
                    raise ValueError("같은 Vendor 명령에 서로 다른 길이를 지정할 수 없습니다.")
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
    storage_path: str
    profiles: list[ProfileSummary]


class Profile(ProfileUpdate):
    id: ProfileId

    def replay(self, command: Command) -> Replay:
        state = command.state or 0
        key = command.request_key()
        for rule in self.rules:
            if rule.request_key() == key and rule.state in (None, state):
                data = rule.data
                if not rule.status:
                    if rule.opcode == IDENTIFY:
                        if rule.cdw[0] & 255 != 1:
                            break
                        if self.serial:
                            data = (
                                data[:8] + self.serial.ljust(20).encode("ascii").hex() + data[48:]
                            )
                    if rule.opcode == GET_LOG:
                        lid = rule.cdw[0] & 255
                        if lid == 4 or (
                            lid == 5
                            and any(
                                rule.offset <= 4 * op < rule.offset + rule.length
                                for op in (0x0D, 0x15, 0x7C, 0x80)
                            )
                        ):
                            break
                return Replay(
                    next_state=state if rule.next_state is None else rule.next_state,
                    action="respond",
                    status=rule.status,
                    result=rule.result,
                    data=data,
                    source=rule.source,
                )
        dynamic_log = command.opcode == GET_LOG and (
            command.cdw[0] & 255 in (4, 5)
            or (
                command.cdw[0] in (2, 0x8002)
                and not any(command.cdw[1:])
                and command.offset + command.length <= 512
            )
        )
        if command.opcode in EMULATED or dynamic_log:
            return Replay(action="emulate", status=None, next_state=state)
        return Replay(action="abort", status=7, next_state=state)

    def binary(self) -> bytes:
        extended = (
            self.serial is not None
            or len(self.rules) > 128
            or sum(len(r.payload) + len(r.data) for r in self.rules) > 2 * 1024**2
            or any(
                rule.opcode >= 0xC0 or rule.result or rule.length > 65536 or rule.smart_base
                for rule in self.rules
            )
        )
        magic = b"SSDFDR03" if self.serial else b"SSDFDR02" if extended else b"SSDFDR01"
        data = bytearray(struct.pack("<8sI", magic, len(self.rules)))
        if self.serial:
            data.extend(self.serial.ljust(20).encode("ascii"))
        for rule in self.rules:
            offset = rule.offset
            if rule.opcode >= 0xC0:
                # Vendor commands have no log offset. Zero encodes an absent state.
                if rule.state is not None:
                    offset |= rule.state + 1
                if rule.next_state is not None:
                    offset |= (rule.next_state + 1) << 32
            payload = bytes.fromhex(rule.payload or rule.smart_base)
            response = bytes.fromhex(rule.data)
            data.extend(
                struct.pack(
                    "<8IQ4I",
                    rule.opcode,
                    rule.nsid,
                    *rule.cdw,
                    offset,
                    rule.length,
                    rule.status,
                    len(payload),
                    len(response),
                )
            )
            if extended:
                data.extend(struct.pack("<I", rule.result))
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
            return ProfileList(
                storage_path=str(self._path.absolute()),
                profiles=[ProfileSummary(**dict(row)) for row in rows],
            )

    @staticmethod
    def _read(db: sqlite3.Connection, profile_id: str, revision: str | None) -> Profile:
        row = db.execute("SELECT body,revision FROM profiles WHERE id=?", (profile_id,)).fetchone()
        if not row:
            raise NotFoundError("SSD 프로파일을 찾을 수 없습니다.")
        if hashlib.sha256(row["body"].encode()).hexdigest() != row["revision"]:
            raise UnavailableError("SSD 프로파일 내용이 손상되었습니다.")
        if revision is not None and revision != row["revision"]:
            raise ConflictError(
                "SSD 프로파일이 변경되었습니다. 다시 조회하세요.", code="profile_revision_conflict"
            )
        draft = ProfileDraft.model_validate_json(row["body"])
        return Profile(
            id=profile_id,
            revision=row["revision"],
            name=draft.name,
            serial=draft.serial,
            rules=draft.rules,
        )

    def get(self, profile_id: str, revision: str | None = None) -> Profile:
        with self._database() as db:
            return self._read(db, profile_id, revision)

    @staticmethod
    def _write(
        db: sqlite3.Connection, profile_id: str, draft: ProfileDraft, rules: list[Rule]
    ) -> Profile:
        name, serial = draft.name, draft.serial
        body = ProfileDraft(name=name, serial=serial, rules=rules).model_dump_json()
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
        return Profile(id=profile_id, revision=revision, name=name, serial=serial, rules=rules)

    def create(self, draft: ProfileDraft, *, captured: bool = False) -> Profile:
        rules = [
            r.model_copy(update={"source": "captured" if captured else "defined"})
            for r in draft.rules
        ]
        with self._database() as db:
            return self._write(db, uuid.uuid4().hex, draft, rules)

    def update(self, profile_id: str, change: ProfileUpdate) -> Profile:
        with self._database() as db:
            db.execute("BEGIN IMMEDIATE")
            old = self._read(db, profile_id, change.revision)
            originals = {r.key(): r for r in old.rules if r.source == "captured"}
            rules = []
            for rule in change.rules:
                original = originals.get(rule.key())
                if original and original == rule.model_copy(update={"source": "captured"}):
                    rules.append(original)
                else:
                    rules.append(rule.model_copy(update={"source": "defined"}))
            return self._write(db, profile_id, change, rules)

    def merge_capture(self, profile_id: str, revision: str, captured: list[Rule]) -> Profile:
        with self._database() as db:
            db.execute("BEGIN IMMEDIATE")
            old = self._read(db, profile_id, revision)
            merged = {rule.key(): rule for rule in old.rules}
            for rule in captured:
                merged[rule.key()] = rule.model_copy(update={"source": "captured"})
            try:
                draft = ProfileDraft(name=old.name, serial=old.serial, rules=list(merged.values()))
            except ValueError as exc:
                raise InvalidRequestError(
                    "수집 결과를 합치면 SSD 프로파일의 규칙 또는 용량 제한을 초과합니다."
                ) from exc
            return self._write(db, profile_id, draft, draft.rules)

    def delete(self, profile_id: str, revision: str) -> None:
        with self._database() as db:
            db.execute("BEGIN IMMEDIATE")
            self._read(db, profile_id, revision)
            db.execute("DELETE FROM profiles WHERE id=?", (profile_id,))
