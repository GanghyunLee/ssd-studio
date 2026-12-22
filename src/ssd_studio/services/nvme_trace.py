"""외부 NVMe 관리 큐 기록을 장치 접근 없이 정적 응답 규칙으로 변환한다."""

import struct

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ssd_studio.errors import InvalidRequestError
from ssd_studio.services.freeze_dry import GET_LOG, IDENTIFY, RECEIVE, SEND, Hex, ProfileDraft, Rule


class TraceEntry(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    sqe: str = Field(pattern="^[0-9a-fA-F]{128}$")
    cqe: str = Field(pattern="^[0-9a-fA-F]{32}$")
    buffer: Hex

    def rule(self, index: int) -> Rule:
        opcode, cid, nsid, *cdw = struct.unpack("<BxHI32x6I", bytes.fromhex(self.sqe))
        sqid, completed, status = struct.unpack("<10x3H", bytes.fromhex(self.cqe))
        if sqid or completed != cid:
            raise InvalidRequestError(f"{index}번째 기록의 관리 큐 번호와 명령 ID를 확인하세요.")

        offset = length = 0
        if opcode == IDENTIFY:
            length = 4096
        elif opcode == GET_LOG:
            # NUMD는 CDW10 상위 16비트와 CDW11 하위 16비트에 나뉜 0 기준 값이다.
            numd = (cdw[0] >> 16) | ((cdw[1] & 0xFFFF) << 16)
            length = (numd + 1) * 4
            offset = cdw[2] | (cdw[3] << 32)
            cdw[0] &= 0xFFFF
            cdw[1] &= 0xFFFF0000
            cdw[2] = cdw[3] = 0
        elif opcode in (SEND, RECEIVE):
            length, cdw[1] = cdw[1], 0

        try:
            return Rule(
                opcode=opcode,
                nsid=nsid,
                cdw=cdw,
                offset=offset,
                length=length,
                payload=self.buffer if opcode == SEND else "",
                status=status >> 1,
                data="" if opcode == SEND else self.buffer,
                source="defined",
            )
        except ValidationError:
            raise InvalidRequestError(
                f"{index}번째 기록의 지원 명령, 전송 위치·길이와 버퍼를 확인하세요."
            ) from None


class TraceRules(BaseModel):
    rules: list[Rule]


class TraceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    entries: list[TraceEntry] = Field(min_length=1, max_length=128)

    def convert(self) -> TraceRules:
        rules = [entry.rule(i) for i, entry in enumerate(self.entries, start=1)]
        try:
            draft = ProfileDraft(name="trace", rules=rules)
        except ValidationError:
            raise InvalidRequestError(
                "같은 명령이 중복되었거나 전체 데이터가 1 MiB를 넘습니다."
            ) from None
        return TraceRules(rules=draft.rules)
