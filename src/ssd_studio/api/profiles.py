"""SSD profile REST endpoints."""

from __future__ import annotations

import asyncio
from typing import Self

from fastapi import APIRouter
from pydantic import Field, model_validator

from ssd_studio.api.common import StudioRequest
from ssd_studio.services import StudioServices, nvme_capture
from ssd_studio.services.freeze_dry import (
    Command,
    Profile,
    ProfileDraft,
    ProfileId,
    ProfileList,
    ProfileName,
    ProfileUpdate,
    Replay,
    Revision,
    Rule,
)
from ssd_studio.services.nvme_ssh import (
    CollectorPreview,
    CollectorRequest,
    CollectorStatus,
    SshCapture,
)
from ssd_studio.services.nvme_trace import TraceRequest, TraceRules
from ssd_studio.services.vm_models import PhysicalDiskId


class DeviceCapture(StudioRequest):
    device_id: PhysicalDiskId
    confirmed: bool = Field(strict=True)
    environment_id: str | None = None
    connection_version: str | None = None

    @model_validator(mode="after")
    def _check_confirmation(self) -> Self:
        if not self.confirmed:
            raise ValueError("SSD 응답 수집을 확인하세요.")
        return self


class ProfileCapture(DeviceCapture):
    name: ProfileName


class ProfileCaptureUpdate(DeviceCapture):
    revision: Revision


def profile_router(services: StudioServices) -> APIRouter:
    router = APIRouter()

    def capture(environment_id: str | None, connection_version: str | None) -> SshCapture:
        return SshCapture(services.environments, services.exec, environment_id, connection_version)

    @router.get("/ssd-profiles")
    def ssd_profiles() -> ProfileList:
        return services.profiles.summaries()

    @router.get("/ssd-profiles/devices")
    async def capture_devices(
        environment_id: str | None = None, connection_version: str | None = None
    ) -> nvme_capture.CaptureDevices:
        if environment_id is None and connection_version is None:
            return await asyncio.to_thread(nvme_capture.list_devices)
        remote = capture(environment_id, connection_version)
        return await remote.list_devices()

    async def capture_rules(body: DeviceCapture) -> list[Rule]:
        if body.environment_id is None and body.connection_version is None:
            return await asyncio.to_thread(nvme_capture.capture, body.device_id)
        remote = capture(body.environment_id, body.connection_version)
        return await remote.capture(body.device_id)

    @router.post("/ssd-profiles/capture")
    async def capture_profile(body: ProfileCapture) -> Profile:
        rules = await capture_rules(body)
        draft = ProfileDraft(name=body.name, rules=rules)
        return await asyncio.to_thread(services.profiles.create, draft, captured=True)

    @router.post("/ssd-profiles/{profile_id}/capture")
    async def capture_into_profile(profile_id: ProfileId, body: ProfileCaptureUpdate) -> Profile:
        await asyncio.to_thread(services.profiles.get, profile_id, body.revision)
        rules = await capture_rules(body)
        return await asyncio.to_thread(
            services.profiles.merge_capture, profile_id, body.revision, rules
        )

    @router.get("/ssd-profiles/collector")
    async def collector_session(environment_id: str, connection_version: str) -> CollectorStatus:
        remote = capture(environment_id, connection_version)
        return await remote.session()

    @router.post("/ssd-profiles/collector")
    async def import_collector(body: CollectorRequest) -> CollectorPreview:
        remote = capture(body.environment_id, body.connection_version)
        return await remote.collector(body)

    @router.post("/ssd-profiles/trace")
    def convert_trace(body: TraceRequest) -> TraceRules:
        return body.convert()

    @router.post("/ssd-profiles")
    def create_profile(body: ProfileDraft) -> Profile:
        return services.profiles.create(body)

    @router.get("/ssd-profiles/{profile_id}")
    def ssd_profile(profile_id: ProfileId) -> Profile:
        return services.profiles.get(profile_id)

    @router.put("/ssd-profiles/{profile_id}")
    def update_profile(profile_id: ProfileId, body: ProfileUpdate) -> Profile:
        return services.profiles.update(profile_id, body)

    @router.delete("/ssd-profiles/{profile_id}", status_code=204)
    def delete_profile(profile_id: ProfileId, revision: Revision) -> None:
        services.profiles.delete(profile_id, revision)

    @router.post("/ssd-profiles/{profile_id}/replay")
    def replay_profile(
        profile_id: ProfileId, body: Command, revision: Revision | None = None
    ) -> Replay:
        return services.profiles.get(profile_id, revision).replay(body)

    return router
