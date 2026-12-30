"""VM REST endpoints, ISO streaming and graphics relay."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import suppress
from typing import Annotated, Literal, Self

from fastapi import APIRouter, Query, Request, WebSocket, WebSocketDisconnect
from pydantic import BeforeValidator, Field, model_validator
from starlette.requests import ClientDisconnect

from ssd_studio.api.common import StudioRequest, disconnected, first_finished
from ssd_studio.errors import InvalidRequestError
from ssd_studio.models import Terminal
from ssd_studio.services import StudioServices
from ssd_studio.services.exec import ExecPipe
from ssd_studio.services.freeze_dry import ProfileId, Revision
from ssd_studio.services.vm_models import (
    DiskGb,
    IsoName,
    MachineId,
    PhysicalDiskId,
    VmGuest,
    VmIsoUpload,
    VmMachineParameters,
    VmMachineSettings,
    VmNvmeControllers,
    VmPayload,
    VmPhysicalDisks,
    VmStatus,
    VmTarget,
)
from ssd_studio.services.vms import VmService

GRAPHICS_IO_TIMEOUT = 30.0


class VmStart(StudioRequest):
    environment_id: str
    image: str = Field(min_length=1, max_length=255)
    target_version: str | None = Field(default=None, max_length=64)


class VmInstance(StudioRequest):
    target_version: str | None = Field(default=None, max_length=64)
    environment_id: str
    vm_id: str = Field(min_length=1, max_length=64)


class VmConsole(VmInstance):
    workspace_id: str | None = None


class VmDestination(StudioRequest):
    environment_id: str = Field(min_length=1, max_length=300)
    target_version: str | None = Field(default=None, min_length=1, max_length=64)


class VmMutation(VmDestination):
    def payload(self) -> VmPayload:
        return self.model_dump(exclude={"environment_id", "target_version"}, exclude_unset=True)


class VmMachineCreate(VmMachineParameters, VmMutation):
    iso: IsoName
    disk_gb: DiskGb
    guest: VmGuest = "linux"

    @model_validator(mode="after")
    def _validate_guest(self) -> Self:
        if self.guest == "windows-11" and (
            self.cpus < 2 or self.disk_gb < 64 or self.force_tcg or self.memory_mb < 4096
        ):
            raise ValueError(
                "Windows 11에는 KVM, 2 vCPU, 4096 MiB RAM과 64 GiB 디스크가 필요합니다."
            )
        if self.guest != "linux" and (self.memory_mb < 4096 or self.disk_gb < 32):
            raise ValueError("Windows에는 4096 MiB RAM과 32 GiB 디스크가 필요합니다.")
        return self


class VmMachineUpdate(VmMachineSettings, VmMutation):
    machine_id: MachineId


class VmMachineStart(VmMutation):
    machine_id: MachineId
    ssd_profile_id: ProfileId | None = None
    ssd_profile_revision: Revision | None = None
    nvme_controller_id: PhysicalDiskId | None = None
    nvme_controller_ids: list[PhysicalDiskId] | None = Field(
        default=None, min_length=1, max_length=16
    )
    physical_disk_ids: list[PhysicalDiskId] | None = Field(
        default=None, min_length=1, max_length=64
    )
    win11_acceptance: PhysicalDiskId | None = None
    physical_disk_id: PhysicalDiskId | None = None
    confirmed: bool = Field(default=False, strict=True)

    @model_validator(mode="after")
    def _validate_disk_confirmation(self) -> Self:
        for ids in (self.physical_disk_ids, self.nvme_controller_ids):
            if ids and len(ids) != len(set(ids)):
                raise ValueError("같은 장치를 두 번 선택할 수 없습니다.")
        if (self.physical_disk_id and self.physical_disk_ids) or (
            self.nvme_controller_id and self.nvme_controller_ids
        ):
            raise ValueError("단일 장치와 장치 목록을 함께 지정할 수 없습니다.")
        physical = self.physical_disk_ids or self.physical_disk_id
        direct = self.nvme_controller_ids or self.nvme_controller_id
        if self.ssd_profile_id or self.ssd_profile_revision:
            if (
                not self.ssd_profile_id
                or not self.ssd_profile_revision
                or not self.confirmed
                or physical
                or direct
                or self.win11_acceptance
            ):
                raise ValueError("SSD 프로파일 한 개만 선택하고 응답 전송을 확인하세요.")
            return self
        if self.win11_acceptance is not None and not direct:
            raise ValueError("Windows 11 인수 확인은 NVMe 직접 연결에만 사용합니다.")
        if direct and physical:
            raise ValueError("실제 디스크와 NVMe 직접 연결을 함께 사용할 수 없습니다.")
        if bool(direct or physical) != self.confirmed:
            raise ValueError("실제 디스크를 선택하고 원본에 쓰는 작업을 확인하세요.")
        return self


def _confirmed(value: object) -> Literal[True]:
    if value is not True:
        raise ValueError("삭제를 확인해야 합니다.")
    return value


VmConfirmed = Annotated[Literal[True], BeforeValidator(_confirmed)]


class VmMachineDelete(VmMutation):
    machine_id: MachineId
    confirmed: VmConfirmed


class VmPower(VmMutation):
    vm_id: str = Field(min_length=1, max_length=64)
    action: Literal["shutdown", "reset", "force", "eject"]
    confirmed: bool = Field(default=False, strict=True)


class VmIsoDelete(VmMutation):
    name: IsoName
    confirmed: VmConfirmed


class VmIsoUploadQuery(VmDestination):
    name: IsoName
    size: str = Field(pattern=r"^[0-9]{1,11}$")


class VmGraphicsQuery(VmDestination):
    vm_id: str = Field(min_length=1, max_length=64)


def vm_router(services: StudioServices) -> APIRouter:
    router = APIRouter()

    @router.get("/vms/targets")
    async def vm_targets() -> list[VmTarget]:
        return services.vms.targets()

    @router.get("/vms/status")
    async def vm_status(environment_id: str, target_version: str | None = None) -> VmStatus:
        return await services.vms.status(environment_id, target_version)

    @router.get("/vms/nvme-controllers")
    async def vm_nvme_controllers(target: Annotated[VmDestination, Query()]) -> VmNvmeControllers:
        return await services.vms.nvme_controllers(target.environment_id, target.target_version)

    @router.get("/vms/physical-disks")
    async def vm_physical_disks(
        target: Annotated[VmDestination, Query()],
    ) -> VmPhysicalDisks:
        return await services.vms.physical_disks(target.environment_id, target.target_version)

    @router.post("/vms/start")
    async def start_vm(body: VmStart) -> VmStatus:
        return await services.vms.start(body.environment_id, body.image, body.target_version)

    @router.post("/vms/stop")
    async def stop_vm(body: VmInstance) -> VmStatus:
        return await services.vms.stop(body.environment_id, body.vm_id, body.target_version)

    @router.post("/vms/console")
    async def vm_console(body: VmConsole) -> Terminal:
        if body.workspace_id is not None:
            await services.projects.resolve_workspace(body.workspace_id)
        return await services.vms.console(
            body.environment_id, body.vm_id, body.workspace_id, body.target_version
        )

    @router.post("/vms/machines/create")
    async def vm_machine_create(body: VmMachineCreate) -> VmStatus:
        return await services.vms.create_machine(
            body.environment_id, body.payload(), body.target_version
        )

    @router.post("/vms/machines/update")
    async def vm_machine_update(body: VmMachineUpdate) -> VmStatus:
        return await services.vms.update_machine(
            body.environment_id, body.payload(), body.target_version
        )

    @router.post("/vms/machines/delete")
    async def vm_machine_delete(body: VmMachineDelete) -> VmStatus:
        return await services.vms.delete_machine(
            body.environment_id, body.payload(), body.target_version
        )

    @router.post("/vms/machines/start")
    async def vm_machine_start(body: VmMachineStart) -> VmStatus:
        return await services.vms.start_machine(
            body.environment_id, body.payload(), body.target_version
        )

    @router.post("/vms/power")
    async def vm_power(body: VmPower) -> VmStatus:
        if body.action in {"reset", "force"} and not body.confirmed:
            raise InvalidRequestError("강제 종료 또는 재시작에는 확인이 필요합니다.")
        return await services.vms.power(body.environment_id, body.payload(), body.target_version)

    @router.post("/vms/isos/delete")
    async def vm_iso_delete(body: VmIsoDelete) -> VmStatus:
        return await services.vms.delete_iso(
            body.environment_id, body.payload(), body.target_version
        )

    @router.post("/vms/isos/upload")
    async def vm_iso_upload(
        request: Request, query: Annotated[VmIsoUploadQuery, Query()]
    ) -> VmIsoUpload:
        media_type = request.headers.get("content-type", "").partition(";")[0].strip().lower()
        if media_type != "application/octet-stream":
            raise InvalidRequestError("ISO 요청은 application/octet-stream 본문을 사용합니다.")
        return await _upload_iso(services.vms, request, query)

    @router.websocket("/vms/graphics")
    async def vm_graphics(websocket: WebSocket, query: Annotated[VmGraphicsQuery, Query()]) -> None:
        if "binary" not in websocket.scope.get("subprotocols", ()):
            await websocket.close(code=1002)
            return
        async with services.vms.open_graphics(
            query.environment_id, query.vm_id, query.target_version
        ) as pipe:
            await websocket.accept(subprotocol="binary")
            code = await _relay_graphics(websocket, pipe)
        # Finish closing the relay before the client can reconnect or cancel the request.
        if code is not None:
            with suppress(RuntimeError, WebSocketDisconnect, OSError):
                await websocket.close(code=code)

    return router


async def _upload_iso(service: VmService, request: Request, query: VmIsoUploadQuery) -> VmIsoUpload:
    body_finished = asyncio.Event()

    async def chunks() -> AsyncIterator[bytes]:
        async for chunk in request.stream():
            yield chunk
        body_finished.set()

    transfer = asyncio.create_task(
        service.upload_iso(
            query.environment_id, query.name, int(query.size), chunks(), query.target_version
        )
    )
    monitor = asyncio.create_task(disconnected(request, body_finished))
    try:
        if not await first_finished(transfer, monitor):
            raise ClientDisconnect
        return transfer.result()
    except ClientDisconnect as exc:
        raise InvalidRequestError("ISO 전송이 취소되었습니다.") from exc


async def _graphics_from_client(websocket: WebSocket, pipe: ExecPipe) -> int | None:
    while True:
        message = await websocket.receive()
        if message["type"] == "websocket.disconnect":
            return None
        data = message.get("bytes")
        if data is None:
            return 1003
        async with asyncio.timeout(GRAPHICS_IO_TIMEOUT):
            await pipe.write(data)


async def _graphics_to_client(websocket: WebSocket, pipe: ExecPipe) -> int:
    while data := await pipe.read():
        async with asyncio.timeout(GRAPHICS_IO_TIMEOUT):
            await websocket.send_bytes(data)
    async with asyncio.timeout(GRAPHICS_IO_TIMEOUT):
        return 1000 if await pipe.wait() == 0 else 1011


async def _relay_graphics(websocket: WebSocket, pipe: ExecPipe) -> int | None:
    incoming = asyncio.create_task(_graphics_from_client(websocket, pipe))
    outgoing = asyncio.create_task(_graphics_to_client(websocket, pipe))
    try:
        return incoming.result() if await first_finished(incoming, outgoing) else outgoing.result()
    except (RuntimeError, WebSocketDisconnect):
        return None
    except OSError:
        return 1011
