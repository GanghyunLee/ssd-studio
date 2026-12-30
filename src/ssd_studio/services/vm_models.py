"""VM request types and validation of current and legacy host snapshots."""

from __future__ import annotations

from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import AfterValidator, BaseModel, Field, model_validator

from ssd_studio.services.freeze_dry import ProfileRef

VmPayload = dict[str, str | list[str] | int | bool | None]


def validate_iso_filename(name: str) -> str:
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


def _machine_id(value: str) -> str:
    if str(UUID(value)) != value:
        raise ValueError("가상 머신 ID가 올바르지 않습니다.")
    return value


IsoName = Annotated[str, Field(min_length=1, max_length=255), AfterValidator(validate_iso_filename)]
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


def device_paths(device: VmPhysicalDisk | VmNvmeController) -> frozenset[str]:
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


def parse_status(
    data: dict[str, object], environment_id: str, action: str, value: str | VmPayload
) -> VmStatus:
    if "instances" not in data:
        data.setdefault("host_graphics", data.get("graphics", False))
        data.setdefault("host_accelerator", data.get("accelerator"))
        if data.get("state") == "running":
            data["instances"] = [VmRun.model_validate({**data, "serial": True})]
            if action in ("machine_start", "start"):
                data["started_vm_id"] = data.get("vm_id")
    status = VmStatus.model_validate({**data, "environment_id": environment_id, "error_code": None})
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
    return status
