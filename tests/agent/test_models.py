import asyncio
from unittest.mock import AsyncMock, Mock

import pytest
from agent_core import RuntimeCatalog
from agent_core.runtime.options import ModelChoice
from agent_openai import OpenAICompatibleProvider

from ssd_studio.errors import UnavailableError
from ssd_studio.services.state import StateStore

from .conftest import Studio, World, running_studio

PATH = "/api/studio/agent/models"


async def test_delayed_build_cannot_replace_new_provider_models(studio: Studio) -> None:
    providers = studio.hub.providers
    old = providers.load().find("mock")
    assert old and old.config
    text = providers.path.read_text(encoding="utf-8")
    providers.path.write_text(text.replace("mock-model", "new-default"), encoding="utf-8")
    new = providers.load().find("mock")
    assert new and new.config
    latest = providers.models(new.config, new.label)
    with pytest.raises(UnavailableError):
        providers.models(old.config, old.label)
    assert providers.models(new.config, new.label) is latest


async def test_shared_discovery_and_manual_refresh(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    discover = AsyncMock(return_value=["first"])
    monkeypatch.setattr(OpenAICompatibleProvider, "list_models", discover)
    world.data_dir.mkdir(parents=True, exist_ok=True)
    (world.data_dir / "lab.yaml").write_text(
        "providers:\n  lab:\n    base_url: http://127.0.0.1:9/v1\n    models: [first, second]\n",
        encoding="utf-8",
    )
    yaml = "providers:\n  - {id: lab, kind: local, config: lab.yaml}\n"
    async with running_studio(world, yaml) as studio, studio.client() as client:
        url = f"{PATH}/lab"
        async with studio.client(login=False) as anon:
            assert (await anon.post(url)).status_code == 401
        discover.assert_not_called()
        first, second = await asyncio.gather(client.get(url), client.get(url))
        assert first.raise_for_status().json() == second.raise_for_status().json()
        runtime = f"/agent/{world.workspace_id}/lab/api/runtime"
        for path in [runtime, f"/dev-agent/{world.workspace_id}/lab/api/runtime"]:
            data = (await client.get(path)).raise_for_status().json()
            assert [m["available"] for m in data["catalog"]["models"]] == [True, False]
        discover.assert_awaited_once()
        discover.return_value = ["second"]
        (await client.post(url)).raise_for_status()
        data = (await client.get(runtime)).raise_for_status().json()
        assert [m["available"] for m in data["catalog"]["models"]] == [False, True]
        assert discover.await_count == 2
        discover.side_effect = TimeoutError
        stale = (await client.post(url)).raise_for_status().json()["catalog"]
        assert stale["model_discovery"][0]["stale"]
        assert [m["available"] for m in stale["models"]] == [False, True]
        edit = {"id": "other", "label": "Other", "added": True}
        invalid = await client.put(
            url,
            json={
                "kind": "local",
                "revision": first.json()["revision"],
                "expected": [],
                "models": [edit],
            },
        )
        assert invalid.status_code == 422


async def test_saved_models_reach_an_existing_runtime_and_survive_reload(studio: Studio) -> None:
    url = f"{PATH}/mock"
    runtime = f"{studio.base}/api/runtime"
    async with studio.client() as client:
        (await client.get(runtime)).raise_for_status()
        edits = [
            {"id": "mock-model", "label": "Main", "added": False},
            {"id": "other", "label": "Other", "added": True},
        ]
        revision = (await client.get(url)).json()["revision"]
        settings = {"kind": "openai", "revision": revision}
        response = await client.put(url, json={**settings, "expected": [], "models": edits})
        assert response.raise_for_status().json()["models"] == edits
        data = (await client.post(url)).raise_for_status().json()
        assert [m["label"] for m in data["catalog"]["models"]] == ["Main", "Other"]
        data = (await client.get(runtime)).raise_for_status().json()
        assert [m["id"] for m in data["catalog"]["models"]] == ["mock-model", "other"]
        bad = await client.put(url, json={**settings, "expected": edits, "models": edits * 2})
        assert bad.status_code == 422
        stale = await client.put(url, json={**settings, "expected": [], "models": []})
        assert stale.status_code == 409
        replaced = await client.put(
            url, json={**settings, "revision": "old", "expected": edits, "models": []}
        )
        assert replaced.status_code == 409
        assert (await client.get(url)).json()["models"] == edits
        stored = StateStore(studio.world.services.state.path).snapshot()
        assert [m.model_dump() for m in stored.agent_models[0].models] == edits
        cleared = await client.put(url, json={**settings, "expected": edits, "models": []})
        cleared.raise_for_status()
        data = (await client.get(runtime)).raise_for_status().json()
        assert [m["id"] for m in data["catalog"]["models"]] == ["mock-model"]


async def test_new_tab_finds_the_previous_local_mount_until_idle(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(OpenAICompatibleProvider, "list_models", AsyncMock(return_value=["first"]))
    world.data_dir.mkdir(parents=True, exist_ok=True)
    path = world.data_dir / "lab.yaml"
    config = "providers:\n  lab:\n    base_url: http://127.0.0.1:9/v1\n    models: [first]\n"
    path.write_text(config, encoding="utf-8")
    yaml = "providers:\n  - {id: lab, kind: local, config: lab.yaml}\n"
    async with running_studio(world, yaml) as studio, studio.client() as client:
        slot = await studio.hub.acquire(world.workspace_id, "lab")
        try:
            path.write_text(config.replace("[first]", "[first, second]"), encoding="utf-8")
            data = (await client.get(f"{PATH}/lab")).raise_for_status().json()
            base = f"/agent/{world.workspace_id}/lab"
            assert data["previous_mounts"] == [base]
            assert data["previous_mount_projects"] == {base: world.project.id}
            assert len(data["catalog"]["models"]) == 2
            mounted = (await client.get(f"{base}/api/runtime")).raise_for_status().json()
            assert len(mounted["catalog"]["models"]) == 1
        finally:
            studio.hub.release(slot)
        status = (await client.get(f"{PATH}/lab/mounts")).raise_for_status().json()
        assert status == {
            "previous_mounts": [],
            "previous_mount_projects": {},
            "revision": data["revision"],
        }


async def test_cached_codex_models_recheck_login_and_isolation(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ssd_studio.agent import models

    catalog = RuntimeCatalog(
        provider="codex", label="Codex", models=(ModelChoice(id="gpt-6.2-sol", label="Sol"),)
    )
    discover = AsyncMock(return_value=(catalog, True))
    monkeypatch.setattr(models, "_discover", discover)
    monkeypatch.setattr(models, "_codex_logged_in", Mock(side_effect=[True, True, False]))
    monkeypatch.setattr(
        models, "find_isolated_system_cli", Mock(side_effect=[None, world.data_dir])
    )
    yaml = "providers:\n  - {id: codex, kind: codex}\n"
    async with running_studio(world, yaml) as studio, studio.client() as client:
        monkeypatch.setattr(
            studio.hub.providers, "unavailable_reason", AsyncMock(return_value=None)
        )
        url = f"{PATH}/codex"
        assert not (await client.get(url)).raise_for_status().json()["isolated_available"]
        assert (await client.get(url)).raise_for_status().json()["isolated_available"]
        assert (await client.get(url)).status_code == 503
        discover.assert_awaited_once()
