"""격리된 VM의 호스트 선택과 전송. 실행 상태는 대상 호스트에서 조회한다."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import re
import secrets
import shlex
import sys
import zlib
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import replace
from functools import cache
from importlib.resources import files
from typing import TYPE_CHECKING, Annotated, Literal, Self
from uuid import UUID

from pydantic import AfterValidator, BaseModel, Field, model_validator

from ssd_studio.errors import ConflictError, InvalidRequestError, UnavailableError
from ssd_studio.models import Environment, LaunchSpec, Terminal
from ssd_studio.services.environments import EnvironmentService
from ssd_studio.services.exec import ExecPipe, ExecService
from ssd_studio.services.freeze_dry import Profile, ProfileRef, ProfileService
from ssd_studio.services.state import StateStore, StudioState, VmDiskCheck

if TYPE_CHECKING:
    from ssd_studio.services.disks import DiskService
    from ssd_studio.terminal.service import TerminalService

MIN_ISO_BYTES = 512
MAX_ISO_BYTES = 64 * 1024**3
_UPLOAD_IDLE = 90.0
_MAX_UPLOAD_REPLY = 16_384
_MAX_WINDOWS_PREFIX = 256 * 1024
_WINDOWS_REQUEST_BYTES = 8192
_VERSIONED_ACTIONS = {
    "physical_disks",
    "nvme_controllers",
    "start",
    "create",
    "update",
    "delete",
    "machine_start",
    "power",
    "iso_delete",
    "upload",
    "graphics",
    "stop",
    "console",
}
VmPayload = dict[str, str | list[str] | int | bool | None]


def _iso_filename(name: str) -> str:
    if (
        not name.lower().endswith(".iso")
        or not name.isprintable()
        or name.startswith(".")
        or len(name.encode()) > 255
        or "/" in name
        or "\\" in name
    ):
        raise ValueError("전용 폴더의 .iso 파일 이름만 허용합니다.")
    return name


def _machine_name(name: str) -> str:
    if not name.isprintable() or not name.strip():
        raise ValueError("가상 머신 이름에는 표시 가능한 문자가 필요합니다.")
    return name


def _windows_iso_name(name: str) -> str:
    if name.isascii():
        return name
    # Windows QEMU 11.2 opens block files through narrow Win32 paths.
    stem = re.sub(r"[^a-zA-Z0-9_-]+", "-", name[:-4]).strip("-")[:96] or "media"
    suffix = hashlib.sha256(name.encode()).hexdigest()[:16]
    return f"{stem}-{suffix}.iso"


def _machine_id(value: str) -> str:
    if str(UUID(value)) != value:
        raise ValueError("가상 머신 ID가 올바르지 않습니다.")
    return value


IsoName = Annotated[str, Field(min_length=1, max_length=255), AfterValidator(_iso_filename)]
MachineId = Annotated[str, Field(min_length=36, max_length=36), AfterValidator(_machine_id)]
PhysicalDiskId = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
DiskGb = Annotated[int, Field(strict=True, ge=1, le=2048)]
VmGuest = Literal["linux", "windows-server-2025", "windows-10", "windows-11"]
VmPlatform = Literal["linux", "windows"]


class VmMachineParameters(BaseModel):
    name: Annotated[str, Field(min_length=1, max_length=64), AfterValidator(_machine_name)]
    boot: Literal["iso", "disk"]
    memory_mb: int = Field(strict=True, ge=256, le=65536)
    cpus: int = Field(strict=True, ge=1, le=32)
    force_tcg: bool = Field(default=False, strict=True)


class VmMachineSettings(VmMachineParameters):
    iso: IsoName | None

    @model_validator(mode="after")
    def _validate_boot(self) -> Self:
        if self.boot == "iso" and self.iso is None:
            raise ValueError("ISO로 부팅하려면 설치 미디어가 필요합니다.")
        return self


class VmMachine(VmMachineSettings):
    nvme_evidence: PhysicalDiskId | None = Field(default=None, exclude_if=lambda v: v is None)
    nvme_blocked_reason: str | None = Field(default=None, exclude_if=lambda v: v is None)
    machine_id: MachineId
    disk_gb: DiskGb
    guest: VmGuest = "linux"


class VmIsoUpload(BaseModel):
    name: IsoName
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class VmTarget(BaseModel):
    id: str
    label: str
    target_version: str | None
    platform: VmPlatform


class VmDiskPath(BaseModel):
    id: PhysicalDiskId
    path: str


class VmPhysicalDisk(BaseModel):
    controllers: list[VmDiskPath] = Field(default_factory=list, exclude_if=lambda v: not v)
    alternate_paths: list[VmDiskPath] = Field(default_factory=list, exclude_if=lambda v: not v)
    id: PhysicalDiskId
    path: str = Field(min_length=1)
    model: str
    serial: str
    size: int = Field(ge=0, strict=True)
    blocked_reason: str | None = None


class VmUnmappedController(BaseModel):
    path: str = Field(min_length=1)
    model: str
    serial: str
    blocked_reason: str = Field(min_length=1)


class VmPhysicalDisks(BaseModel):
    disks: list[VmPhysicalDisk]
    unmapped_controllers: list[VmUnmappedController] = Field(
        default_factory=list, exclude_if=lambda v: not v
    )


class VmNamespace(BaseModel):
    name: str
    nsid: int | None = None
    size: int = Field(ge=0, strict=True)


class VmNvmeController(BaseModel):
    subsysnqn: str | None = Field(default=None, exclude_if=lambda v: v is None)
    cntlid: int | None = Field(default=None, exclude_if=lambda v: v is None)
    controller: str | None = Field(default=None, exclude_if=lambda v: v is None)
    id: PhysicalDiskId
    bdf: str
    vendor: str
    device: str
    model: str
    serial: str
    driver: str
    group: str
    namespaces: list[VmNamespace]
    blocked_reason: str | None = None


class VmNvmeControllers(BaseModel):
    multi: bool = Field(default=False, strict=True, exclude_if=lambda v: not v)
    controllers: list[VmNvmeController]


def _device_paths(device: VmPhysicalDisk | VmNvmeController) -> frozenset[str]:
    if isinstance(device, VmPhysicalDisk):
        return frozenset(
            [
                device.path,
                *(p.path for p in device.alternate_paths),
                *(p.path for p in device.controllers),
            ]
        )
    paths = {"/dev/" + ns.name.removeprefix("/dev/") for ns in device.namespaces}
    if device.controller:
        paths.add("/dev/" + device.controller.removeprefix("/dev/"))
    return frozenset(paths)


class VmRun(BaseModel):
    ssd_profile: ProfileRef | None = None
    nvme_controller: VmNvmeController | None = None
    nvme_controllers: list[VmNvmeController] = Field(default_factory=list)
    nvme_recovery: Literal["restoring", "failed"] | None = None
    vm_id: str | None
    state: Literal["running", "unknown"]
    image: str | None = None
    machine_id: MachineId | None = None
    physical_disk: VmPhysicalDisk | None = None
    physical_disks: list[VmPhysicalDisk] = Field(default_factory=list)
    iso: IsoName | None = None
    accelerator: Literal["kvm", "tcg", "whpx"] | None = None
    graphics: bool = False
    serial: bool = False
    legacy: bool = False
    message: str

    @model_validator(mode="after")
    def validate_run(self) -> Self:
        if self.physical_disk and not self.physical_disks:
            self.physical_disks = [self.physical_disk]
        if self.nvme_controller and not self.nvme_controllers:
            self.nvme_controllers = [self.nvme_controller]
        if self.state == "running" and (
            not self.vm_id or bool(self.image) == bool(self.machine_id)
        ):
            raise ValueError("실행 식별자가 올바르지 않습니다.")
        return self


class Windows11Support(BaseModel):
    blocked_reason: str | None
    release: str | None = None
    cpu: str | None = None


class VmStatus(BaseModel):
    freeze_dry: bool = False
    windows11: Windows11Support | None = None
    instances: list[VmRun] = Field(default_factory=list)
    started_vm_id: str | None = None
    host_accelerator: Literal["kvm", "tcg", "whpx"] | None = None
    host_graphics: bool = False
    environment_id: str
    state: Literal["running", "stopped", "unknown"]
    vm_id: str | None
    image: str | None
    images: list[str]
    qemu: bool
    accelerator: Literal["kvm", "tcg", "whpx"] | None
    message: str
    error_code: str | None = None
    machines: list[VmMachine] = Field(default_factory=list)
    isos: list[IsoName] = Field(default_factory=list)
    machine_id: MachineId | None = None
    physical_disk: VmPhysicalDisk | None = None
    physical_disks: list[VmPhysicalDisk] = Field(default_factory=list)
    iso: IsoName | None = None
    qemu_version: str | None = None
    qemu_img: bool = False
    kvm: bool = False
    whpx: bool = False
    tcg: bool = False
    graphics: bool = False
    free_bytes: int = Field(default=0, ge=0)


@cache
def _helper() -> bytes:
    # Windows에서도 WSL과 Linux SSH를 호출하므로 명령줄 크기를 줄인다.
    package = files("ssd_studio.services")
    source = b"\n".join(
        package.joinpath(name).read_bytes() for name in ("vm_host.py", "vm_linux.py", "vm_win11.py")
    )
    return zlib.compress(source + b"\nmain()\n")


@cache
def _windows_sources() -> str:
    package = files("ssd_studio.services")
    common = package.joinpath("vm_host.py").read_bytes()
    windows = b"\n".join(
        package.joinpath(name).read_bytes() for name in ("vm_win_storage.py", "vm_windows.py")
    )
    return f"import sys; COMMON={common!r}; WINDOWS={windows!r}; "


def _windows_bootstrap(request: str) -> tuple[str, bytes]:
    if len(request) > _WINDOWS_REQUEST_BYTES:
        raise InvalidRequestError("Windows VM 요청 길이가 한도를 넘었습니다.")
    # 코드와 고정 너비 요청을 먼저 읽고 같은 버퍼에서 ISO 또는 콘솔 바이트를 이어 읽는다.
    fixed_request = repr(request).ljust(_WINDOWS_REQUEST_BYTES + 2)
    code = f"sys.argv=['ssd-studio-vm', {fixed_request}]; exec(COMMON); exec(WINDOWS); main()"
    prefix = (_windows_sources() + code).encode("ascii")
    if len(prefix) > _MAX_WINDOWS_PREFIX:
        raise UnavailableError("Windows VM 시작 코드 길이가 한도를 넘었습니다.")
    size = len(prefix)
    bootstrap = (
        f"import sys;code=sys.stdin.buffer.read({size});"
        f"exec(code) if len(code)=={size} else sys.exit(1)"
    )
    return bootstrap, prefix


def _unknown(environment_id: str, reason: str, error_code: str | None = None) -> VmStatus:
    return VmStatus(
        environment_id=environment_id,
        state="unknown",
        vm_id=None,
        image=None,
        images=[],
        qemu=False,
        accelerator=None,
        message=f"가상 머신 상태를 확인할 수 없습니다. {reason}",
        error_code=error_code,
    )


def _environment_changed() -> ConflictError:
    return ConflictError(
        "SSH 접속 설정이 바뀌었습니다. 대상을 다시 선택하세요.", code="environment_changed"
    )


def _host_reply(output: str | bytes) -> dict[str, object]:
    data = json.loads(output)
    if not isinstance(data, dict):
        raise ValueError
    if "conflict" in data:
        raise ConflictError(str(data["conflict"])[:512], code="vm_conflict")
    if "error" in data:
        raise UnavailableError(str(data["error"])[:512])
    return data


class VmService:
    def __init__(
        self,
        environments: EnvironmentService,
        terminals: TerminalService,
        executor: ExecService | None = None,
        *,
        profiles: ProfileService | None = None,
        disks: DiskService | None = None,
        state: StateStore | None = None,
    ) -> None:
        self._profiles = profiles
        self._disks = disks
        self._state = state
        self._environments = environments
        self._marked = {c.endpoint for c in state.snapshot().vm_disk_checks} if state else set()
        if disks:
            for endpoint in self._marked:
                for peer in self._peers(endpoint):
                    disks.set_vm_paths(peer, None)
        self._attaching: set[str] = set()
        self._device_generation: dict[str, int] = {}
        self._terminals = terminals
        self._exec = executor or ExecService(environments)
        self._versions: dict[str, str] = {}
        self._last_check: dict[str, str] = {}
        environments.add_host_listener(self._forget_host)

    def _forget_host(self, environment_id: str) -> None:
        self._versions.pop(environment_id, None)
        self._last_check.pop(environment_id, None)
        endpoint = self._endpoint(environment_id)
        # Deleting even the last registration does not stop a remote VM.
        if endpoint in self._marked and self._disks:
            self._disks.set_vm_paths(environment_id, None)

    def last_check(self, environment_id: str) -> str:
        return self._last_check.get(environment_id, "not checked")

    def _ssh_endpoints(self) -> dict[str, str]:
        endpoints: dict[str, str] = {}
        for host in self._environments.list_ssh_hosts():
            address = json.dumps([host.host.casefold(), host.port, host.user])
            endpoints[f"ssh:{host.id}"] = "ssh:" + hashlib.sha256(address.encode()).hexdigest()
        return endpoints

    def _endpoint(self, env: str) -> str | None:
        return self._ssh_endpoints().get(env) if env.startswith("ssh:") else env

    def _peers(self, endpoint: str) -> list[str]:
        if not endpoint.startswith("ssh:"):
            return [endpoint]
        return [e for e, key in self._ssh_endpoints().items() if key == endpoint]

    def _mark_host(self, env: str, active: bool) -> None:
        endpoint = self._endpoint(env)
        if self._state is None or endpoint is None or active == (endpoint in self._marked):
            return
        marked = self._marked | {endpoint} if active else self._marked - {endpoint}

        def save(state: StudioState) -> None:
            state.vm_disk_checks = [VmDiskCheck(endpoint=key) for key in sorted(marked)]

        try:
            self._state.update(save)
        except OSError as exc:
            raise UnavailableError("VM의 물리 디스크 확인 기록을 저장하지 못했습니다.") from exc
        self._marked = marked

    async def check_host_disks(self, environment_id: str, direct_input: bool = False) -> None:
        """Restore the VM paths after a restart and notice guest-initiated shutdown."""
        env = "powershell" if environment_id in ("cmd", "gitbash") else environment_id
        key = self._endpoint(env)
        if key in self._attaching:
            raise ConflictError("VM에 장치를 연결하고 있습니다.", code="disk_in_use")
        if key in self._marked:
            if self._disks:
                self._disks.check_vm_inventory_idle(env)
            status = await self.status(env, self._version(env))
            if status.state == "unknown":
                raise ConflictError(
                    "VM의 물리 디스크 연결을 확인할 수 없습니다. VM 상태를 다시 조회하세요.",
                    code="disk_in_use",
                )
            if direct_input and self._disks and key in self._marked:
                self._disks.check_vm_inventory_idle(env)
                await self._disks.inventory(env, refresh=True)

    def _version(self, environment_id: str) -> str | None:
        if not environment_id.startswith("ssh:"):
            return None
        if environment_id not in self._versions:
            self._versions[environment_id] = secrets.token_hex(16)
        return self._versions[environment_id]

    def targets(self) -> list[VmTarget]:
        targets: list[VmTarget] = []
        for env in self._environments.list():
            if not env.available:
                continue
            platform: VmPlatform
            if env.kind == "ssh":
                platform = (
                    "linux" if self._environments.shell_family(env.id) == "posix" else "windows"
                )
            elif env.kind == "powershell" and sys.platform == "win32":
                platform = "windows"
            elif env.kind == "wsl" or (env.kind == "bash" and sys.platform == "linux"):
                platform = "linux"
            else:
                continue
            targets.append(
                VmTarget(
                    id=env.id,
                    label="로컬 Linux" if env.kind == "bash" else env.label,
                    platform=platform,
                    target_version=self._version(env.id),
                )
            )
        return targets

    def _launch(
        self,
        environment_id: str,
        action: str,
        value: str | VmPayload,
        target_version: str | None = None,
        *,
        profile: Profile | None = None,
    ) -> tuple[Environment, LaunchSpec]:
        target = next((target for target in self.targets() if target.id == environment_id), None)
        if target is None:
            raise InvalidRequestError(
                "로컬 Linux, Windows, WSL2 또는 등록한 SSH 호스트를 선택하세요."
            )
        if (
            action in _VERSIONED_ACTIONS or target_version is not None
        ) and target_version != target.target_version:
            raise _environment_changed()
        env = self._environments.get(environment_id)
        if (
            action == "nvme_controllers"
            or (
                action == "machine_start"
                and ("nvme_controller_id" in value or "nvme_controller_ids" in value)
            )
        ) and (target.platform != "linux" or env.kind not in ("bash", "ssh")):
            raise InvalidRequestError("NVMe 직접 연결에는 Linux 호스트가 필요합니다.")
        if env.kind == "wsl" and (
            action == "physical_disks"
            or (
                action == "machine_start"
                and ("physical_disk_id" in value or "physical_disk_ids" in value)
            )
        ):
            raise InvalidRequestError("WSL에서는 실제 디스크를 연결할 수 없습니다.")
        if (
            action == "create"
            and isinstance(value, dict)
            and value.get("guest") == "windows-11"
            and (target.platform != "linux" or env.kind not in ("bash", "ssh"))
        ):
            raise InvalidRequestError("Windows 11에는 네이티브 Linux KVM이 필요합니다.")
        binary = b""
        if profile is not None:
            if (
                target.platform != "linux"
                or action != "machine_start"
                or not isinstance(value, dict)
            ):
                raise InvalidRequestError(
                    "SSD 프로파일은 Linux 호스트의 영구 VM에만 연결할 수 있습니다."
                )
            binary = profile.binary()
            value = dict(
                value,
                profile_size=len(binary),
                profile_digest=hashlib.sha256(binary).hexdigest(),
                profile_name=profile.name,
            )
        data = json.dumps([action, value, env.kind == "wsl"]).encode()
        request = base64.b64encode(data).decode("ascii")
        if target.platform == "windows":
            if action == "start":
                raise InvalidRequestError(
                    "Windows 실행 대상은 영구 가상 머신만 시작할 수 있습니다."
                )
            bootstrap, prefix = _windows_bootstrap(request)
            return self._environments.windows_vm_launch(environment_id, bootstrap, prefix)
        prefix = _helper()
        # Read exactly the helper bytes. relay() subsequently reads raw fd 0.
        bootstrap = (
            "import io,sys,zlib;reader=io.BufferedReader(sys.stdin.buffer.raw,1);"
            f"code=reader.read({len(prefix)});"
            f"exec(zlib.decompress(code)) if len(code)=={len(prefix)} else sys.exit(1)"
        )
        argv = ["python3", "-I", "-c", bootstrap, request]
        # Keep the private command payload and response bytes out of argv.
        prefix += binary
        if env.kind == "bash":
            return env, LaunchSpec(
                argv, "posix", unset_env=self._environments.protected_env, stdin_prefix=prefix
            )
        command = "exec " + shlex.join(argv)
        if env.kind == "ssh":
            shared = self._environments.ssh_shared_launch(environment_id, command)
            if shared is not None:
                return env, replace(shared, stdin_prefix=prefix)
        # 배포와 동일한 비대화형 전송 정책(고정된 배포판 또는 호스트 키 검증, PTY 없음).
        env, spec = self._environments.deployment_launch(environment_id, command)
        return env, replace(spec, stdin_prefix=prefix)

    async def _exchange(
        self,
        environment_id: str,
        action: str,
        value: str | VmPayload,
        target_version: str | None,
    ) -> dict[str, object]:
        profile = None
        if (
            action == "machine_start"
            and isinstance(value, dict)
            and (value.get("ssd_profile_id") or value.get("ssd_profile_revision"))
        ):
            profile_id = value.get("ssd_profile_id")
            revision = value.get("ssd_profile_revision")
            if (
                not self._profiles
                or not isinstance(profile_id, str)
                or not isinstance(revision, str)
                or value.get("confirmed") is not True
                or (value.get("physical_disk_id") or value.get("physical_disk_ids"))
                or (value.get("nvme_controller_id") or value.get("nvme_controller_ids"))
                or value.get("win11_acceptance")
            ):
                raise InvalidRequestError("연결할 SSD 프로파일과 전송 동의를 확인하세요.")
            profile = await asyncio.to_thread(self._profiles.get, profile_id, revision)
        _, spec = self._launch(environment_id, action, value, target_version, profile=profile)
        version = self._version(environment_id)
        # Windows의 관리자는 장치를 열기 전후에 별도로 저장소 상태를 조회한다.
        attaching = action == "machine_start" and (
            ("physical_disk_id" in value or "physical_disk_ids" in value)
            or ("nvme_controller_id" in value or "nvme_controller_ids" in value)
        )
        result = await self._exec.run_spec(
            spec,
            timeout=40
            if attaching
            else 180
            if action in ("create", "update", "machine_start")
            else 25,
        )
        if version != self._version(environment_id):
            raise UnavailableError("SSH 접속 설정이 바뀌었습니다. 대상을 다시 선택하세요.")
        if result.timed_out:
            raise UnavailableError("요청 시간이 초과되었습니다. 다시 조회하세요.")
        if result.exit_code != 0 or result.truncated:
            if environment_id.startswith("ssh:") and result.exit_code == 255:
                error = result.stderr.lower()
                if (
                    "host key verification failed" in error
                    or "host identification has changed" in error
                ):
                    raise UnavailableError(
                        "SSH 호스트 키 검증에 실패했습니다. 서버 지문을 확인하세요.",
                        code="ssh_host_key",
                    )
                if not spec.shared_ssh and "permission denied" in error:
                    raise UnavailableError(
                        "VM용 SSH 인증에 실패했습니다. SSH 터미널을 열어 로그인하세요. "
                        "기본 OpenSSH 연결로 VM을 실행하려면 공개 키 인증이 필요합니다.",
                        code="ssh_public_key",
                    )
                raise UnavailableError(
                    "VM용 SSH 연결에 실패했습니다. 주소와 포트, 네트워크를 확인하세요.",
                    code="ssh_connection",
                )
            if spec.shell_family in ("powershell", "cmd"):
                raise UnavailableError(
                    "Windows 대상에 Python 3.12 이상이 필요합니다.", code="vm_helper"
                )
            raise UnavailableError(
                "대상의 Linux 환경과 Python 3 설치를 확인하세요.", code="vm_helper"
            )
        return _host_reply(result.stdout)

    async def nvme_controllers(
        self, environment_id: str, target_version: str | None
    ) -> VmNvmeControllers:
        try:
            data = await self._exchange(environment_id, "nvme_controllers", "", target_version)
            inventory = VmNvmeControllers.model_validate(data)
            for controller in inventory.controllers:
                self._check_host_disk(environment_id, controller)
            return inventory
        except ValueError as exc:
            raise UnavailableError("NVMe 목록을 확인할 수 없습니다.") from exc

    async def physical_disks(
        self, environment_id: str, target_version: str | None
    ) -> VmPhysicalDisks:
        try:
            data = await self._exchange(environment_id, "physical_disks", "", target_version)
            inventory = VmPhysicalDisks.model_validate(data)
            for disk in inventory.disks:
                self._check_host_disk(environment_id, disk)
            return inventory
        except ValueError as exc:
            raise UnavailableError("실행 대상의 실제 디스크 목록을 확인할 수 없습니다.") from exc

    def _check_host_disk(
        self, environment_id: str, device: VmPhysicalDisk | VmNvmeController
    ) -> None:
        if (
            not device.blocked_reason
            and self._disks
            and any(
                self._disks.host_designated(peer, _device_paths(device))
                for peer in self._peers(self._endpoint(environment_id) or environment_id)
            )
        ):
            device.blocked_reason = "호스트 터미널의 허용 디스크 지정을 먼저 해제하세요."

    def _record_disks(self, status: VmStatus) -> None:
        if not self._disks or status.state == "unknown":
            return
        paths = frozenset(
            path
            for run in status.instances
            for device in [*run.physical_disks, *run.nvme_controllers]
            for path in _device_paths(device)
        )
        env = status.environment_id
        for peer in self._peers(self._endpoint(env) or env):
            self._disks.set_vm_paths(peer, paths)
        self._mark_host(status.environment_id, bool(paths))

    async def _request(
        self,
        environment_id: str,
        action: str,
        value: str | VmPayload = "",
        target_version: str | None = None,
    ) -> VmStatus:
        record = action == "status" and environment_id.startswith("ssh:")
        endpoint = self._endpoint(environment_id) or environment_id
        generation = self._device_generation.get(endpoint, 0)
        version = self._version(environment_id) if record else None
        outcome = "failed"
        try:
            data = await self._exchange(environment_id, action, value, target_version)
            if "instances" not in data:
                data.setdefault("host_graphics", data.get("graphics", False))
                data.setdefault("host_accelerator", data.get("accelerator"))
                if data.get("state") == "running":
                    data["instances"] = [VmRun.model_validate({**data, "serial": True})]
                    if action in ("machine_start", "start"):
                        data["started_vm_id"] = data.get("vm_id")
            status = VmStatus.model_validate(
                {**data, "environment_id": environment_id, "error_code": None}
            )
            if status.physical_disk and not status.physical_disks:
                status.physical_disks = [status.physical_disk]
            ids = [r.vm_id for r in status.instances if r.state == "running"]
            if (
                action == "machine_start"
                and isinstance(value, dict)
                and value.get("ssd_profile_id")
                and status.state != "unknown"
                and not any(
                    r.vm_id == status.started_vm_id
                    and r.machine_id == value["machine_id"]
                    and r.ssd_profile
                    and r.ssd_profile.id == value["ssd_profile_id"]
                    and r.ssd_profile.revision == value.get("ssd_profile_revision")
                    and not r.physical_disks
                    and not r.nvme_controllers
                    for r in status.instances
                )
            ):
                raise ValueError
            if (
                len(ids) != len(set(ids))
                or (status.state == "running" and (not ids or len(ids) != len(status.instances)))
                or (status.state == "stopped" and status.instances)
                or (len(status.instances) != 1 and status.vm_id is not None)
                or (status.vm_id is not None and status.vm_id not in ids)
                or (status.started_vm_id and status.started_vm_id not in ids)
            ):
                raise ValueError
            if status.state != "unknown":
                outcome = "succeeded"
                if endpoint not in self._attaching and generation == self._device_generation.get(
                    endpoint, 0
                ):
                    self._record_disks(status)
            return status
        except UnavailableError as exc:
            # Only pass local diagnostic categories to the agent, never the host response.
            outcome = f"failed ({exc.code})"
            return _unknown(environment_id, exc.message, exc.code)
        except ValueError:
            return _unknown(environment_id, "실행 대상에서 올바른 응답을 받지 못했습니다.")
        finally:
            if record and version == self._versions.get(environment_id):
                self._last_check[environment_id] = outcome

    async def status(self, environment_id: str, target_version: str | None = None) -> VmStatus:
        return await self._request(environment_id, "status", target_version=target_version)

    async def start(
        self, environment_id: str, image: str, target_version: str | None = None
    ) -> VmStatus:
        if (
            not image.endswith((".raw", ".img"))
            or len(image.encode()) > 255
            or not image.isprintable()
            or "/" in image
            or "\\" in image
        ):
            raise InvalidRequestError("전용 폴더의 .raw 또는 .img 파일 이름만 허용합니다.")
        return await self._request(environment_id, "start", image, target_version)

    async def stop(
        self, environment_id: str, vm_id: str, target_version: str | None = None
    ) -> VmStatus:
        return await self._request(environment_id, "stop", vm_id, target_version)

    async def create_machine(
        self, environment_id: str, value: VmPayload, target_version: str | None = None
    ) -> VmStatus:
        return await self._request(environment_id, "create", value, target_version)

    async def update_machine(
        self, environment_id: str, value: VmPayload, target_version: str | None = None
    ) -> VmStatus:
        return await self._request(environment_id, "update", value, target_version)

    async def delete_machine(
        self, environment_id: str, value: VmPayload, target_version: str | None = None
    ) -> VmStatus:
        return await self._request(environment_id, "delete", value, target_version)

    async def start_machine(
        self, environment_id: str, value: VmPayload, target_version: str | None = None
    ) -> VmStatus:
        if value.get("nvme_controller_id") or value.get("nvme_controller_ids"):
            target = next((t for t in self.targets() if t.id == environment_id), None)
            if not target or target.platform != "linux" or target.id.startswith("wsl:"):
                raise InvalidRequestError("NVMe 직접 연결에는 네이티브 Linux가 필요합니다.")
            if target.target_version != target_version:
                raise _environment_changed()
            current = await self.status(environment_id, target_version)
            if current.state == "unknown":
                raise UnavailableError("실행 상태를 확인할 수 없습니다. 다시 조회하세요.")
            mid = value["machine_id"]
            matches = [m for m in current.machines if m.machine_id == mid]
            if len(matches) != 1 or any(
                r.machine_id == mid or r.physical_disks or r.nvme_controllers or r.legacy
                for r in current.instances
            ):
                raise ConflictError("VM 또는 장치 사용 상태가 변경되었습니다.", code="vm_conflict")
            machine = matches[0]
            acceptance = value.get("win11_acceptance")
            if (
                machine.guest not in ("windows-10", "windows-11")
                or machine.iso
                or machine.boot != "disk"
                or machine.force_tcg
                or not current.kvm
                or current.host_accelerator != "kvm"
                or not current.host_graphics
                or (machine.guest == "windows-10" and acceptance is not None)
                or (
                    machine.guest == "windows-11"
                    and (
                        not current.windows11
                        or current.windows11.blocked_reason
                        or machine.nvme_blocked_reason
                        or not acceptance
                        or acceptance != machine.nvme_evidence
                    )
                )
            ):
                raise ConflictError(
                    "VM의 직접 연결 조건과 인수를 다시 확인하세요.", code="vm_conflict"
                )
        physical = value.get("physical_disk_ids") or value.get("physical_disk_id")
        direct = value.get("nvme_controller_ids") or value.get("nvme_controller_id")
        if not self._disks or not (physical or direct):
            return await self._request(environment_id, "machine_start", value, target_version)

        # The host still independently validates the entire selection. Here we check only
        # conflicts with live Studio designations, including those added since the dialog opened.
        endpoint = self._endpoint(environment_id) or environment_id
        peers = self._peers(endpoint)
        if any(self._disks.host_designated(peer) for peer in peers):
            if target_version != self._version(environment_id):
                raise _environment_changed()
            for peer in peers:
                if self._disks.host_designated(peer):
                    await self._disks.inventory(peer, refresh=True)
            if physical:
                inventory = await self.physical_disks(environment_id, target_version)
                ids = physical if isinstance(physical, list) else [physical]
                choices = [
                    (choice.id, disk.blocked_reason)
                    for disk in inventory.disks
                    for choice in disk.controllers or [disk]
                ]
            else:
                controllers = await self.nvme_controllers(environment_id, target_version)
                ids = direct if isinstance(direct, list) else [direct]
                choices = [(c.id, c.blocked_reason) for c in controllers.controllers]
            known = {key for key, _ in choices}
            if any(i not in known for i in ids) or any(
                reason and key in ids for key, reason in choices
            ):
                raise ConflictError(
                    "호스트의 디스크 지정과 연결 조건을 다시 확인하세요.", code="disk_in_use"
                )
        if endpoint in self._attaching:
            raise ConflictError("다른 VM에 장치를 연결하고 있습니다.", code="vm_conflict")
        # Validate the target before reserving it. An older status reply must not release it.
        self._launch(environment_id, "machine_start", value, target_version)
        self._mark_host(environment_id, True)
        self._attaching.add(endpoint)
        generation = self._device_generation.get(endpoint, 0) + 1
        self._device_generation[endpoint] = generation
        for peer in self._peers(endpoint):
            self._disks.set_vm_paths(peer, None)
        try:
            status = await self._request(environment_id, "machine_start", value, target_version)
            if generation == self._device_generation.get(endpoint):
                self._record_disks(status)
            return status
        finally:
            self._attaching.discard(endpoint)
            self._device_generation[endpoint] += 1

    async def power(
        self, environment_id: str, value: VmPayload, target_version: str | None = None
    ) -> VmStatus:
        return await self._request(environment_id, "power", value, target_version)

    async def delete_iso(
        self, environment_id: str, value: VmPayload, target_version: str | None = None
    ) -> VmStatus:
        return await self._request(environment_id, "iso_delete", value, target_version)

    async def upload_iso(
        self,
        environment_id: str,
        name: str,
        size: int,
        chunks: AsyncIterator[bytes],
        target_version: str | None = None,
    ) -> VmIsoUpload:
        try:
            _iso_filename(name)
        except ValueError as exc:
            raise InvalidRequestError(str(exc)) from exc
        if type(size) is not int or not MIN_ISO_BYTES <= size <= MAX_ISO_BYTES:
            raise InvalidRequestError("ISO 크기는 512바이트 이상 64GiB 이하여야 합니다.")
        if not name.isascii() and any(
            t.id == environment_id and t.platform == "windows" for t in self.targets()
        ):
            name = _windows_iso_name(name)
        _, spec = self._launch(
            environment_id, "upload", {"name": name, "size": size}, target_version
        )

        def check_target() -> None:
            if target_version != self._version(environment_id):
                raise _environment_changed()

        try:
            async with self._exec.open_pipe(spec) as pipe:
                check_target()
                result = await _upload(pipe, chunks, size, name, check_target)
                check_target()
                return result
        except TimeoutError as exc:
            raise UnavailableError("ISO 전송 시간이 초과됐습니다.") from exc
        except (OSError, ValueError) as exc:
            raise UnavailableError("대상에서 ISO 전송을 확인하지 못했습니다.") from exc

    @asynccontextmanager
    async def open_graphics(
        self, environment_id: str, vm_id: str, target_version: str | None = None
    ) -> AsyncIterator[ExecPipe]:
        _, spec = self._launch(environment_id, "graphics", vm_id, target_version)
        async with self._exec.open_pipe(spec) as pipe:
            if target_version != self._version(environment_id):
                raise _environment_changed()
            yield pipe

    async def console(
        self,
        environment_id: str,
        vm_id: str,
        workspace_id: str | None = None,
        target_version: str | None = None,
    ) -> Terminal:
        if target_version != self._version(environment_id):
            raise _environment_changed()
        status = await self.status(environment_id, target_version)
        if status.state == "unknown" and not status.instances:
            raise UnavailableError(status.message)
        if not any(
            r.vm_id == vm_id and r.state == "running" and r.serial for r in status.instances
        ):
            raise ConflictError("가상 머신이 변경되었습니다. 다시 조회하세요.", code="vm_conflict")
        # 연결할 때 호스트의 잠금 안에서 다시 QMP UUID를 검사한다.
        env, spec = self._launch(environment_id, "console", vm_id, target_version)
        return await self._terminals.create_console(
            environment=env, vm_id=vm_id, workspace_id=workspace_id, spec=spec
        )


async def _upload(
    pipe: ExecPipe,
    chunks: AsyncIterator[bytes],
    size: int,
    name: str,
    check_target: Callable[[], None],
) -> VmIsoUpload:
    sender = asyncio.create_task(_send_iso(pipe, chunks, size, check_target))
    receiver = asyncio.create_task(_read_upload_reply(pipe))
    try:
        done, _ = await asyncio.wait({sender, receiver}, return_when=asyncio.FIRST_COMPLETED)
        if sender in done:
            # 잘못된 길이, 대상 변경, 요청 취소는 호스트의 응답을 기다리지 않는다.
            sender.result()
        async with asyncio.timeout(_UPLOAD_IDLE):
            result = await receiver
        checksum = await sender
        if result.name != name or result.sha256 != checksum:
            raise UnavailableError("대상에서 ISO 전송 무결성을 확인하지 못했습니다.")
        return result
    finally:
        sender.cancel()
        receiver.cancel()
        await asyncio.gather(sender, receiver, return_exceptions=True)


async def _send_iso(
    pipe: ExecPipe, chunks: AsyncIterator[bytes], size: int, check_target: Callable[[], None]
) -> str | None:
    checksum = hashlib.sha256()
    remaining = size
    try:
        while True:
            async with asyncio.timeout(_UPLOAD_IDLE):
                chunk = await anext(chunks, None)
                if chunk is None:
                    break
                remaining -= len(chunk)
                if remaining < 0:
                    raise InvalidRequestError("ISO 크기가 선언한 크기와 다릅니다.")
                check_target()
                checksum.update(chunk)
                await pipe.write(chunk)
        if remaining != 0:
            raise InvalidRequestError("ISO 크기가 선언한 크기와 다릅니다.")
        check_target()
        async with asyncio.timeout(_UPLOAD_IDLE):
            await pipe.write(checksum.digest())
    except (BrokenPipeError, ConnectionResetError):
        # 호스트가 전송을 일찍 거절했을 수 있어 stdout의 오류 응답을 확인한다.
        return None
    finally:
        pipe.finish_input()
    return checksum.hexdigest()


async def _read_upload_reply(pipe: ExecPipe) -> VmIsoUpload:
    try:
        await pipe.stdout.readexactly(_MAX_UPLOAD_REPLY + 1)
    except asyncio.IncompleteReadError as exc:
        if await pipe.wait() == 0:
            return VmIsoUpload.model_validate(_host_reply(exc.partial))
    raise UnavailableError("대상에서 ISO 전송을 확인하지 못했습니다.")
