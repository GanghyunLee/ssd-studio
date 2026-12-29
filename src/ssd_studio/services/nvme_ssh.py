"""고정 Linux NVMe 수집기를 인증된 SSH 채널에서 실행한다."""

import asyncio
import hashlib
import re
import shlex
from dataclasses import replace
from importlib.resources import files
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ssd_studio.errors import ConflictError, InvalidRequestError, UnavailableError
from ssd_studio.models import LaunchSpec
from ssd_studio.services import nvme_capture, nvme_linux
from ssd_studio.services.environments import EnvironmentService
from ssd_studio.services.exec import ExecService
from ssd_studio.services.freeze_dry import MAX_RULES, ProfileDraft, Rule, Word
from ssd_studio.services.nvme_snapshot import MAX_BYTES, IncompleteSnapshot, decode
from ssd_studio.services.nvme_trace import TraceRequest

_CHANGED = "NVMe 장치가 변경되었거나 사라졌습니다. 목록을 다시 조회하세요."
_INVALID = "SSH 대상에서 올바른 NVMe 수집 응답을 받지 못했습니다."

_SESSION = b"""
import json
from pathlib import Path
root = Path('/sys/module/ssd_capture/parameters')
def field(name):
    return (root / name).read_text('ascii').strip()
session = field('session_id')
vendor, stopped = field('vendor'), field('stopped')
bdf = field('bdf')
peak = int(field('max_payload_bytes'))
oversize = int(field('oversize_count'))
if session != field('session_id') or vendor not in ('Y','N') or stopped not in ('Y','N'):
    raise SystemExit(22)
info = dict(session_id=session, bdf=bdf, stopped=stopped=='Y', include_vendor=vendor=='Y')
print(json.dumps(dict(info, max_payload_bytes=peak, oversize_count=oversize)))
"""

# Hold the debugfs file before reading module parameters. Opening alone does
# not stop capture. Only a verified target may perform the first read.
_READ_SNAPSHOT = b"""
import os, stat, sys
from pathlib import Path
if sys.platform != 'linux':
    sys.exit(1)
_, bdf, vendor, session, stopped, limit = sys.argv
params = Path('/sys/module/ssd_capture/parameters')
snapshot = '/sys/kernel/debug/ssd_capture'
with os.fdopen(os.open(snapshot, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as stream:
    info = os.fstat(stream.fileno())
    if not stat.S_ISREG(info.st_mode):
        sys.exit(1)
    def matches():
        return (
            (params / 'bdf').read_text('ascii').rstrip('\\n') == bdf
            and (params / 'vendor').read_text('ascii').rstrip('\\n') == vendor
            and (params / 'session_id').read_text('ascii').strip() == session
            and os.path.samestat(info, os.stat(snapshot, follow_symlinks=False))
        )
    if not matches() or (params / 'stopped').read_text('ascii').strip() != stopped:
        sys.exit(22)
    if int((params / 'oversize_count').read_text('ascii').strip()) != 0:
        sys.exit(24)
    data = stream.read(int(limit) + 1)
    if len(data) > int(limit) or not matches():
        sys.exit(23)
    sys.stdout.buffer.write(data)
"""


class _Reply(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", hide_input_in_errors=True)


class _Inventory(_Reply):
    devices: list[nvme_linux.Controller] = Field(max_length=4096)
    omitted: bool


class _Capture(_Reply):
    device: nvme_linux.Controller
    buffers: list[Annotated[str, Field(pattern="^[0-9a-f]{1,8192}$")]] = Field(
        min_length=2, max_length=3
    )


class CollectorSession(_Reply):
    session_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    stopped: bool
    bdf: str = Field(pattern=r"^[0-9a-f]{4}:[0-9a-f]{2}:[01][0-9a-f]\.[0-7]$")
    include_vendor: bool


class CollectorStatus(CollectorSession):
    max_payload_bytes: Word
    oversize_count: int = Field(ge=0)


class CollectorRequest(CollectorSession):
    environment_id: str
    connection_version: str
    confirmed: bool
    base: list[Rule] = Field(max_length=MAX_RULES)

    @model_validator(mode="after")
    def validate_selection(self) -> "CollectorRequest":
        if not self.confirmed:
            raise ValueError("수집 종료와 응답 가져오기를 확인하세요.")
        if self.base:
            ProfileDraft(name="existing", rules=self.base)
        return self


class Observation(_Reply):
    opcode: int = Field(ge=0, le=255)
    nsid: Word
    cdw: list[Word] = Field(min_length=6, max_length=6)
    status: int = Field(ge=0, le=0x7FFF)
    result: Word
    count: int = Field(gt=0)


class CollectorPreview(_Reply):
    preserved: int = 0
    rules: list[Rule]
    reads: int
    writes: int
    other_io: int
    skipped: int
    captured: int
    observations: list[Observation]


def _preview(blob: bytes, request: CollectorRequest) -> CollectorPreview:
    try:
        snapshot = decode(blob, include_vendor=request.include_vendor)
        if snapshot["session_id"] != request.session_id:
            raise ConflictError("수집 세션이 변경되었습니다. 다시 조회하세요.")
        rules = request.base
        preserved = 0
        if snapshot["entries"]:
            trace = TraceRequest.model_validate(
                dict(entries=snapshot["entries"], latest=True, base=request.base)
            )
            preview = trace.convert()
            rules = preview.rules
            preserved = preview.preserved
        return CollectorPreview.model_validate(
            dict(
                rules=rules,
                preserved=preserved,
                reads=snapshot["reads"],
                writes=snapshot["writes"],
                other_io=snapshot["other_io"],
                skipped=snapshot["skipped"],
                captured=snapshot["captured"],
                observations=snapshot["observations"],
            )
        )
    except IncompleteSnapshot as exc:
        raise InvalidRequestError(
            f"수집 기록 누락 {exc.dropped}건, 호스트 추적 누락 {exc.missed}건입니다. "
            "세션을 새로고침해 최대 요청 크기와 한도 초과 건수를 확인하세요."
        ) from None
    except ValueError:
        raise InvalidRequestError(
            "수집 기록이 비어 있거나 손상·누락 또는 설정 불일치가 있어 가져올 수 없습니다."
        ) from None


class SshCapture:
    def __init__(
        self,
        environments: EnvironmentService,
        executor: ExecService,
        environment_id: str | None,
        connection_version: str | None,
    ) -> None:
        if not environment_id or not environment_id.startswith("ssh:") or not connection_version:
            raise InvalidRequestError("SSH 호스트와 접속 설정 버전을 함께 선택하세요.")
        self._environments = environments
        self._exec = executor
        self._id = environment_id
        self._version = connection_version
        self._scope = hashlib.sha256(f"{environment_id}\0{connection_version}".encode()).hexdigest()

    def _check_version(self, actual: str | None) -> None:
        if actual != self._version:
            raise ConflictError(
                "SSH 접속 설정이 바뀌었습니다. 대상을 다시 선택하세요.", code="environment_changed"
            )

    def _launch(self, command: str, source: bytes) -> LaunchSpec:
        env = self._environments.get(self._id)
        self._check_version(env.connection_version)
        if self._environments.shell_family(self._id) != "posix":
            raise InvalidRequestError("원격 NVMe 수집은 Linux SSH에서만 지원합니다.")
        target, spec = self._environments.deployment_launch(self._id, command)
        self._check_version(target.connection_version)
        return replace(spec, stdin_prefix=source)

    async def _run(self, device_id: str | None = None) -> str:
        # stdin에는 설치본의 고정 소스만, 명령줄에는 두 개의 hex 지문만 전달한다.
        command = f"exec python3 -I - {self._scope}"
        if device_id is not None:
            if not re.fullmatch("[0-9a-f]{64}", device_id):
                raise InvalidRequestError("NVMe 장치 ID를 확인하세요.")
            command += f" {device_id}"
        source = files("ssd_studio.services").joinpath("nvme_linux.py").read_bytes()
        result = await self._exec.run_spec(self._launch(command, source), timeout=30)
        self._check_version(self._environments.get(self._id).connection_version)
        if result.timed_out or result.truncated:
            raise UnavailableError("SSH 수집 시간이 초과되었거나 응답이 잘렸습니다.")
        if result.exit_code == 20:
            raise ConflictError(_CHANGED)
        if result.exit_code == 21:
            raise UnavailableError("원격 NVMe 장치의 연결과 SSH 계정의 조회 권한을 확인하세요.")
        if result.exit_code == 255:
            raise UnavailableError("SSH 호스트 키와 로그인을 확인하세요.", code="ssh_connection")
        if result.exit_code != 0:
            raise UnavailableError("SSH 대상의 Linux 환경과 Python 3 설치를 확인하세요.")
        return result.stdout

    async def list_devices(self) -> nvme_capture.CaptureDevices:
        raw = await self._run()
        try:
            inventory = _Inventory.model_validate_json(raw)
            if len({d.path for d in inventory.devices}) != len(inventory.devices):
                raise ValueError
            return nvme_capture.linux_devices(self._scope, inventory.devices, inventory.omitted)
        except ValueError:
            raise UnavailableError(_INVALID) from None

    async def capture(self, device_id: str) -> list[Rule]:
        raw = await self._run(device_id)
        try:
            reply = _Capture.model_validate_json(raw)
            if reply.device.key(self._scope) != device_id:
                raise nvme_linux.DeviceChanged
            return nvme_capture.linux_rules(reply.device, [bytes.fromhex(b) for b in reply.buffers])
        except nvme_linux.DeviceChanged:
            raise ConflictError(_CHANGED) from None
        except ValueError:
            raise UnavailableError(_INVALID) from None

    async def session(self) -> CollectorStatus:
        spec = self._launch("exec python3 -I -", _SESSION)
        result = await self._exec.run_spec(spec, timeout=15)
        self._check_version(self._environments.get(self._id).connection_version)
        if result.exit_code != 0 or result.truncated or result.timed_out:
            raise UnavailableError("SSH 로그인, ssd_capture 모듈과 세션 조회 권한을 확인하세요.")
        try:
            return CollectorStatus.model_validate_json(result.stdout)
        except ValueError:
            raise UnavailableError(_INVALID) from None

    async def collector(self, request: CollectorRequest) -> CollectorPreview:
        if (request.environment_id, request.connection_version) != (self._id, self._version):
            raise ConflictError("SSH 수집 대상이 다릅니다.", code="environment_changed")
        # Linux bool module parameters are exported as Y/N in sysfs.
        args = [
            request.bdf,
            "Y" if request.include_vendor else "N",
            request.session_id,
            "Y" if request.stopped else "N",
            str(MAX_BYTES),
        ]
        spec = self._launch("exec python3 -I - " + shlex.join(args), b"")
        data = bytearray()
        try:
            async with asyncio.timeout(45), self._exec.open_pipe(spec) as pipe:
                self._check_version(self._environments.get(self._id).connection_version)
                await pipe.write(_READ_SNAPSHOT)
                pipe.finish_input()
                while chunk := await pipe.read():
                    if len(data) + len(chunk) > MAX_BYTES:
                        raise UnavailableError(_INVALID)
                    data.extend(chunk)
                code = await pipe.wait()
        except (OSError, TimeoutError):
            raise UnavailableError(
                "SSH 전송이 중단됐습니다. 수집 종료 여부를 확인하세요."
            ) from None
        self._check_version(self._environments.get(self._id).connection_version)
        if code == 22:
            raise ConflictError("수집 세션이나 설정이 변경되었습니다. 다시 조회하세요.")
        if code == 24:
            raise ConflictError(
                "페이로드 한도 초과로 수집 기록을 읽지 않았습니다. "
                "수집기에서 --allow-incomplete로 변환한 파일을 가져오세요."
            )
        if code != 0:
            raise UnavailableError(
                "SSH 대상에서 수집 기록을 읽지 못했습니다. Linux 수집기와 읽기 권한을 확인하세요."
            )
        return await asyncio.to_thread(_preview, bytes(data), request)
