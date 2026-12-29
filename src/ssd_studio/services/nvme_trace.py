"""외부 NVMe 관리 큐 기록을 장치 접근 없이 정적 응답 규칙으로 변환한다."""

import struct

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from ssd_studio.errors import InvalidRequestError
from ssd_studio.services.freeze_dry import (
    GET_LOG,
    IDENTIFY,
    MAX_RULES,
    RECEIVE,
    SEND,
    Hex,
    ProfileDraft,
    Rule,
    is_send,
)
from ssd_studio.services.nvme_snapshot import MAX_COMMAND_BYTES, MAX_COUNT, MAX_DATA


class TraceEntry(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    sqe: str = Field(pattern="^[0-9a-fA-F]{128}$")
    cqe: str = Field(pattern="^[0-9a-fA-F]{32}$")
    buffer: Hex
    length: int | None = Field(default=None, ge=0, le=MAX_COMMAND_BYTES)

    def rule(self, index: int) -> Rule:
        opcode, flags, cid, nsid, *cdw = struct.unpack("<BBHI32x6I", bytes.fromhex(self.sqe))
        if flags & 3:
            raise InvalidRequestError(f"{index}번째 기록의 결합 명령은 지원하지 않습니다.")
        result, sqid, completed, status = struct.unpack("<I6x3H", bytes.fromhex(self.cqe))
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

        elif opcode >= 0xC0:
            if opcode & 3 == 2 and status >> 1 and self.length is None:
                raise InvalidRequestError(f"{index}번째 실패한 Vendor 읽기에 length가 필요합니다.")
            length = len(self.buffer) // 2 if self.length is None else self.length
        if self.length is not None and self.length != length:
            raise InvalidRequestError(f"{index}번째 기록의 명령과 전송 길이가 다릅니다.")

        try:
            return Rule(
                result=result,
                opcode=opcode,
                nsid=nsid,
                cdw=cdw,
                offset=offset,
                length=length,
                payload=self.buffer if is_send(opcode) else "",
                status=status >> 1,
                data="" if is_send(opcode) else self.buffer,
                source="defined",
            )
        except ValidationError:
            raise InvalidRequestError(
                f"{index}번째 기록의 지원 명령, 전송 위치·길이와 버퍼를 확인하세요."
            ) from None


class TraceRules(BaseModel):
    rules: list[Rule]
    preserved: int = 0


class TraceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    entries: list[TraceEntry] = Field(min_length=1, max_length=MAX_COUNT)
    latest: bool = False
    dropped: int = Field(default=0, ge=0, le=0xFFFFFFFFFFFFFFFF)
    missed: int = Field(default=0, ge=0, le=0xFFFFFFFFFFFFFFFF)
    accept_incomplete: bool = False
    base: list[Rule] = Field(default_factory=list, max_length=MAX_RULES)

    @model_validator(mode="after")
    def validate_size(self) -> "TraceRequest":
        if (self.dropped or self.missed) and not self.accept_incomplete:
            raise ValueError("누락된 수집 기록을 확인하고 불완전한 기록 가져오기에 동의하세요.")
        if not self.latest and (self.base or len(self.entries) > 128):
            raise ValueError("기존 규칙 병합과 대량 수집은 최신 응답 모드에서만 지원합니다.")
        if sum(len(entry.buffer) for entry in self.entries) > 2 * MAX_DATA:
            raise ValueError("수집 기록 버퍼 합계는 32 MiB 이하여야 합니다.")
        return self

    def convert(self) -> TraceRules:
        rules = [entry.rule(i) for i, entry in enumerate(self.entries, start=1)]
        preserved = set()
        if self.latest:
            annotated = {
                r.request_key()
                for r in self.base
                if r.state is not None or r.next_state is not None
            }
            merged = {rule.key(): rule for rule in self.base}
            if len(merged) != len(self.base):
                raise InvalidRequestError("편집 중인 규칙에 같은 명령이 중복되어 있습니다.")
            for rule in rules:
                if rule.request_key() in annotated:
                    preserved.add(rule.request_key())
                    continue
                # Keep failures exact without moving the last successful baseline
                # past a more recent success for the other RAE setting.
                key = rule.key()
                previous = merged.get(key)
                if rule.status and rule.full_smart() and previous:
                    baseline = previous.data or previous.smart_base
                    if baseline:
                        merged[key] = rule.model_copy(update={"smart_base": baseline})
                        continue
                merged.pop(key, None)
                merged[key] = rule
            rules = list(merged.values())
        try:
            draft = ProfileDraft(name="trace", rules=rules)
        except ValidationError:
            raise InvalidRequestError(
                "중복 명령, Vendor 길이 충돌 또는 한도 초과입니다(16384개, 64 MiB)."
            ) from None
        return TraceRules(rules=draft.rules, preserved=len(preserved))
