"""Linux ssd_capture 스냅샷 판독. 독립 변환기에서도 표준 라이브러리만 사용한다."""

import struct
from typing import TypedDict

LEGACY_HEADER = struct.Struct("<8s6QI")
HEADER = struct.Struct("<8s6QI16s")
RECORD = struct.Struct("<64s16sI")
MAX_COUNT = 16384
MAX_DATA = 32 * 1024**2
MAX_COMMAND_BYTES = 1024**2
MAX_BYTES = HEADER.size + RECORD.size * MAX_COUNT + MAX_DATA
OBSERVATION = 1 << 31


class IncompleteSnapshot(ValueError):
    def __init__(self, dropped: int, missed: int) -> None:
        self.dropped = dropped
        self.missed = missed
        super().__init__(f"수집 기록 누락 (dropped={dropped} missed={missed})")


class Observation(TypedDict):
    opcode: int
    nsid: int
    cdw: list[int]
    status: int
    result: int
    count: int


class Snapshot(TypedDict):
    session_id: str
    entries: list[dict[str, str | int]]
    observations: list[Observation]
    reads: int
    writes: int
    other_io: int
    skipped: int
    captured: int
    dropped: int
    missed: int


def decode(blob: bytes, allow_incomplete: bool = False, *, include_vendor: bool = True) -> Snapshot:
    if len(blob) < LEGACY_HEADER.size:
        raise ValueError("잘린 수집 헤더")
    magic, reads, writes, other, skipped, dropped, missed, count = LEGACY_HEADER.unpack_from(blob)
    has_session = magic in (b"SSDTRC03", b"SSDTRC04")
    pos = HEADER.size if has_session else LEGACY_HEADER.size
    session_id = blob[LEGACY_HEADER.size : pos].hex()
    data_size = len(blob) - pos - count * RECORD.size
    if (
        (not has_session and magic not in (b"SSDTRC01", b"SSDTRC02"))
        or count > MAX_COUNT
        or not 0 <= data_size <= MAX_DATA
    ):
        raise ValueError("잘못된 수집 형식 또는 용량 초과")
    if (dropped or missed) and not allow_incomplete:
        raise IncompleteSnapshot(dropped, missed)
    if not count:
        raise ValueError("변환할 관리 명령이 없습니다.")

    entries: list[dict[str, str | int]] = []
    observations: dict[tuple[int, int, tuple[int, ...]], Observation] = {}
    for _ in range(count):
        if pos + RECORD.size > len(blob):
            raise ValueError("잘린 수집 기록")
        sqe, cqe, length = RECORD.unpack_from(blob, pos)
        pos += RECORD.size
        opcode = sqe[0]
        selector = sqe[40]
        direction = opcode & 3
        telemetry = opcode == 2 and selector in (7, 8)
        vendor = telemetry or opcode >= 0xC0 or (opcode in (2, 9, 10) and selector >= 0xC0)
        if (
            any(sqe[8:40])
            or any(cqe[8:12])
            or cqe[12:14] != sqe[2:4]
            or opcode in (0x81, 0x82)
            or (vendor and not include_vendor)
        ):
            raise ValueError("수집 범위를 벗어난 관리 명령")
        status = int.from_bytes(cqe[14:16], "little") >> 1
        # Legacy vendor Send buffers were sampled after completion. Discard them.
        send = opcode >= 0xC0 and direction == 1
        legacy_send = not has_session and send and length <= 65536
        if legacy_send or (magic != b"SSDTRC01" and length == OBSERVATION):
            if legacy_send:
                pos += length
            nsid = int.from_bytes(sqe[4:8], "little")
            cdw = struct.unpack_from("<6I", sqe, 40)
            key = (opcode, nsid, cdw)
            observations[key] = Observation(
                opcode=opcode,
                nsid=nsid,
                cdw=list(cdw),
                status=status,
                result=int.from_bytes(cqe[:4], "little"),
                count=observations[key]["count"] + 1 if key in observations else 1,
            )
            continue

        if (
            length > MAX_COMMAND_BYTES
            or sqe[1] & 3
            or (direction == 0 and length)
            or not (
                (opcode == 6 and selector <= 3 and length == 4096)
                or (opcode == 2 and (selector in (2, 3) or telemetry or selector >= 0xC0))
                or (opcode >= 0xC0 and direction in (0, 2))
                or (send and magic == b"SSDTRC04")
            )
        ):
            raise ValueError("지원하지 않는 재생 기록")
        # A failed Send still needs its original input to identify the rule.
        size = 0 if status and direction == 2 else length
        if pos + size > len(blob):
            raise ValueError("잘린 수집 버퍼")
        entries.append(
            {
                "sqe": sqe.hex(),
                "cqe": cqe.hex(),
                "length": length,
                "buffer": blob[pos : pos + size].hex(),
            }
        )
        pos += size
    if pos != len(blob):
        raise ValueError("기록 끝에 예상하지 않은 데이터가 있습니다.")
    return Snapshot(
        session_id=session_id,
        entries=entries,
        observations=list(observations.values()),
        reads=reads,
        writes=writes,
        other_io=other,
        skipped=skipped,
        captured=len(entries),
        dropped=dropped,
        missed=missed,
    )
