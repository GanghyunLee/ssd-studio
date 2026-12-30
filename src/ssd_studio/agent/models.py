"""Studio-wide model discovery and user edits, independent of workspace lifetimes."""

from __future__ import annotations

import asyncio
import os
import subprocess
from typing import Any
from urllib.parse import quote

from agent_codex import find_isolated_system_cli, find_system_cli
from agent_core import RuntimeCatalog, ToolRegistry
from agent_core.runtime.discovery import ModelDiscoveryCache
from agent_server.composition import ConfigurationError, WebToolProfile, build_agent_service
from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict, Field

from ssd_studio.agent.capabilities import policy_for
from ssd_studio.agent.hub import CLAUDE_PERMISSION_MODE_LABELS, AgentHub, provider_settings
from ssd_studio.agent.network import settings as network_settings
from ssd_studio.agent.providers import LocalProvider, ProviderCatalog, ProviderConfig
from ssd_studio.errors import ConflictError, InvalidRequestError, NotFoundError, UnavailableError
from ssd_studio.services.state import ModelEdit, StateStore, StoredModels, StudioState


class ModelChanges(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: str
    revision: str
    expected: tuple[ModelEdit, ...] = Field(max_length=128)
    models: tuple[ModelEdit, ...] = Field(max_length=128)


async def _discover(
    providers: ProviderCatalog, config: ProviderConfig, label: str, cache: ModelDiscoveryCache
) -> tuple[RuntimeCatalog, bool]:
    # No tools, project settings, sessions or project directory are needed for discovery.
    network = await asyncio.to_thread(network_settings)
    if isinstance(config, LocalProvider):
        providers.protect_local_keys(config.config)
    profile = WebToolProfile(
        tools=ToolRegistry(),
        tool_policy=policy_for(()),
        context_providers=(),
        claude_setting_source_allowed=lambda *_: False,
        permission_mode_labels=CLAUDE_PERMISSION_MODE_LABELS,
        model_cache=cache,
    )
    settings = provider_settings(config, label, str(providers.path.parent), providers.path)
    try:
        composed = build_agent_service(
            settings.model_copy(update={"network": network}), profile=profile
        )
    except (ConfigurationError, ValueError) as exc:
        raise UnavailableError(
            "모델 설정을 확인할 수 없습니다. Provider 설정을 확인하세요."
        ) from exc
    try:
        catalog = await composed.service.runtime_catalog()
        if catalog is None:
            raise UnavailableError("모델 목록을 지원하지 않는 Provider입니다.")
        return catalog, composed.service.supports_steering
    finally:
        await composed.aclose()


def _codex_logged_in() -> bool:
    cli = find_system_cli()
    if cli is None:
        return False
    try:
        status = subprocess.run(
            [str(cli), "login", "status"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=5,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return status.returncode == 0 and b"chatgpt" in status.stdout.lower()


def model_router(
    providers: ProviderCatalog, state: StateStore, hubs: dict[str, AgentHub]
) -> APIRouter:
    router = APIRouter(prefix="/api/studio/agent/models")

    def previous_mounts(provider_id: str, revision: str) -> dict[str, Any]:
        paths = {
            f"{path}/{quote(workspace, safe='')}/{quote(provider_id, safe='')}": project
            for path, hub in hubs.items()
            for workspace, project in hub.previous_mounts(provider_id, revision)
        }
        owners = {
            url: paths[url]
            for url in sorted(paths)
            if url.startswith(("/agent/", "/dev-agent/")) and paths[url] is not None
        }
        return {"previous_mounts": sorted(paths), "previous_mount_projects": owners}

    @router.get("/{provider_id}/mounts")
    async def mounts(provider_id: str) -> dict[str, Any]:
        entry = providers.load().find(provider_id)
        if not entry or not entry.config or not entry.config.enabled:
            raise NotFoundError("사용할 수 있는 Provider가 없습니다.")
        revision = providers.models(entry.config, entry.label).revision
        return {"revision": revision, **previous_mounts(provider_id, revision)}

    async def read(
        provider_id: str, *, refresh: bool = False, changes: ModelChanges | None = None
    ) -> dict[str, Any]:
        entry = providers.load().find(provider_id)
        if not entry or not entry.config or not entry.config.enabled:
            raise NotFoundError("사용할 수 있는 Provider가 없습니다.")
        config = entry.config
        session = providers.models(config, entry.label)
        async with session.lock:
            if providers.models(config, entry.label) is not session:
                raise ConflictError("Provider가 변경되었습니다. 다시 불러오세요.")
            edits = changes.models if changes else session.edits
            added = tuple(item.id for item in edits if item.added)
            if changes:
                if changes.kind != config.kind or changes.revision != session.revision:
                    raise ConflictError("Provider가 변경되었습니다. 다시 불러오세요.")
                if len({item.id for item in edits}) != len(edits):
                    raise InvalidRequestError("같은 모델 ID를 두 번 입력할 수 없습니다.")
                if any(key.startswith("-") or len(key.split()) != 1 for key in added):
                    raise InvalidRequestError("추가할 모델 ID를 확인하세요.")
                if added and isinstance(config, LocalProvider):
                    raise InvalidRequestError("Local LLM 모델은 Provider 설정에서 추가하세요.")

            catalog, steering = session.catalog, session.steering
            cache = session.cache
            if refresh or added != cache.additional_models:
                cache = cache.pending(added, refresh=refresh)
            discover = catalog is None or cache is not session.cache
            if discover:
                if reason := await providers.unavailable_reason(entry):
                    raise UnavailableError(reason)
                catalog, steering = await _discover(providers, config, entry.label, cache)
            # A mounted runtime may already have populated the shared cache before
            # the first Studio request. A fresh pending cache does its own account check.
            if (
                config.kind == "codex"
                and cache is session.cache
                and not await asyncio.to_thread(_codex_logged_in)
            ):
                raise UnavailableError("Codex에 ChatGPT 계정으로 로그인하고 새로고침하세요.")
            assert catalog is not None
            isolated_available = (
                config.kind != "codex"
                or await asyncio.to_thread(find_isolated_system_cli) is not None
            )
            if (discover or config.kind == "codex") and (
                providers.load().find(provider_id) != entry
                or providers.models(config, entry.label) is not session
            ):
                raise ConflictError("조회 중 Provider가 변경되었습니다. 다시 불러오세요.")
            if changes:

                def save(draft: StudioState) -> None:
                    current = next(
                        (
                            item.models
                            for item in draft.agent_models
                            if (item.provider_id, item.kind) == (provider_id, config.kind)
                        ),
                        (),
                    )
                    if current != changes.expected:
                        raise ConflictError(
                            "다른 창에서 모델 설정을 변경했습니다. 편집을 취소하고 새로고침하세요."
                        )
                    draft.agent_models = [
                        item
                        for item in draft.agent_models
                        if (item.provider_id, item.kind) != (provider_id, config.kind)
                    ]
                    if edits:
                        draft.agent_models.append(
                            StoredModels(provider_id=provider_id, kind=config.kind, models=edits)
                        )

                # Publish edits atomically with the file update on the catalog's event loop,
                # as for the managed Local LLM files. No new generation can see stale edits.
                state.update(save)
                session.edits = edits
            if cache is not session.cache:
                session.cache.replace(cache)
            session.catalog, session.steering = catalog, steering
            labels = {item.id: item.label for item in edits}
            choices = tuple(
                model.model_copy(update={"label": labels[model.id], "short_label": None})
                if model.id in labels
                else model
                for model in catalog.models
            )
            return {
                "catalog": catalog.model_copy(update={"models": choices}),
                "steering": steering,
                "models": edits,
                "revision": session.revision,
                "isolated_available": isolated_available,
                **previous_mounts(provider_id, session.revision),
            }

    @router.get("/{provider_id}")
    async def models(provider_id: str) -> dict[str, Any]:
        return await read(provider_id)

    @router.post("/{provider_id}")
    async def refresh_models(provider_id: str) -> dict[str, Any]:
        return await read(provider_id, refresh=True)

    @router.put("/{provider_id}")
    async def save_models(provider_id: str, body: ModelChanges) -> dict[str, Any]:
        return await read(provider_id, changes=body)

    return router
