"""설정 화면의 Local LLM 관리 REST(`/api/studio/agent/local-llms`)와 Hub 반영 (docs 4.2, 6)."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import Any

import httpx
import pytest

from ssd_studio.agent.hub import AgentApp, AgentHub
from ssd_studio.agent.mount import KeyProtection, StudioAuthenticator
from ssd_studio.agent.providers import ProviderCatalog
from ssd_studio.api.auth import StudioAuth
from ssd_studio.errors import NotFoundError, UnavailableError

from .conftest import PORT, FakeBuilds, Studio, World

API = "/api/studio/agent/local-llms"
LOCAL_YAML = """\
label: 실험실 LLM
default_model: m1
providers:
  e:
    base_url: http://127.0.0.1:9/v1
    models: [m1]
"""


def form(**values: Any) -> dict[str, Any]:
    return {
        "label": "Lab Ollama",
        "server_type": "ollama",
        "base_url": "http://127.0.0.1:11434/v1",
        "models": ["qwen3:8b"],
    } | values


def error(response: httpx.Response, status: int, code: str) -> str:
    assert response.status_code == status, response.text
    body = response.json()["error"]
    assert body["code"] == code and body["message"]
    return body["message"]


async def test_create_read_update_delete(studio: Studio, builds: FakeBuilds) -> None:
    world = studio.world
    managed_dir = world.data_dir / "local-llms"
    async with studio.client() as client:
        created = await client.post(
            API, json=form(models=["qwen3:8b", "llama3.2:3b"], api_key_env="SSD_STUDIO_TEST_LAB")
        )
        assert created.status_code == 200, created.text
        body = created.json()
        path = managed_dir / "lab-ollama.yaml"
        assert (body["id"], body["path"]) == ("lab-ollama", str(path))
        assert path.read_text(encoding="utf-8") == body["text"]
        # 응답 전에 다시 읽어 키 이름을 터미널 환경에서 뺀다.
        assert "SSD_STUDIO_TEST_LAB" in world.environments.protected

        providers = (await client.get("/api/studio/agent/providers")).json()["providers"]
        assert [(p["id"], p["managed"]) for p in providers] == [
            ("mock", False),
            ("nokey", False),
            ("lab-ollama", True),
        ]
        assert providers[2] == {
            "id": "lab-ollama",
            "label": "Lab Ollama",
            "kind": "local",
            "available": True,
            "managed": True,
            "local_llm_id": "lab-ollama",
        }

        read = await client.get(f"{API}/lab-ollama")
        assert read.status_code == 200 and read.json() == body

        # 잘못된 내용은 422이고 파일은 그대로다. 입력 값은 응답에 싣지 않는다.
        bad = await client.put(
            f"{API}/lab-ollama", json={"text": body["text"] + "api_key: sk-secret-123\n"}
        )
        assert "api_key_env" in error(bad, 422, "invalid_request")
        assert "sk-secret" not in bad.text
        loader = await client.put(f"{API}/lab-ollama", json={"text": "providers: {}\n"})
        assert "Local LLM 설정 오류" in error(loader, 422, "invalid_request")
        assert path.read_text(encoding="utf-8") == body["text"]

        updated = await client.put(f"{API}/lab-ollama", json={"text": LOCAL_YAML})
        assert updated.status_code == 200, updated.text
        assert updated.json()["text"] == LOCAL_YAML == path.read_text(encoding="utf-8")
        providers = (await client.get("/api/studio/agent/providers")).json()["providers"]
        assert providers[2]["label"] == "실험실 LLM"

        assert (await client.delete(f"{API}/lab-ollama")).status_code == 204
        assert not path.exists()
        error(await client.get(f"{API}/lab-ollama"), 404, "local_llm_not_found")
        error(await client.delete(f"{API}/lab-ollama"), 404, "local_llm_not_found")
        error(await client.put(f"{API}/lab-ollama", json={"text": LOCAL_YAML}), 404,
              "local_llm_not_found")  # fmt: skip
        providers = (await client.get("/api/studio/agent/providers")).json()["providers"]
        assert [p["id"] for p in providers] == ["mock", "nokey"]

        # 지운 Local LLM의 대화 기록이 남아 있으면 같은 이름으로 다시 추가해도 새 id를 쓴다(그
        # 기록이 새 서버로 가지 않게). id를 직접 적으면 그 기록을 이어 간다.
        history = world.data_dir / "sessions" / world.workspace_id / "lab-ollama.sqlite3"
        history.parent.mkdir(parents=True, exist_ok=True)
        history.write_bytes(b"db")
        again = await client.post(API, json=form())
        assert again.json()["id"] == "lab-ollama-2"
        resumed = await client.post(API, json=form(id="lab-ollama"))
        assert resumed.json()["id"] == "lab-ollama"
        for local_llm_id in ("lab-ollama", "lab-ollama-2"):
            assert (await client.delete(f"{API}/{local_llm_id}")).status_code == 204
    # 보호 목록은 줄지 않는다(그 키로 만든 앱이 떠 있을 수 있다).
    assert "SSD_STUDIO_TEST_LAB" in world.environments.protected
    assert builds.llms == []


async def test_create_conflicts_and_validation(studio: Studio) -> None:
    async with studio.client() as client:
        clash = await client.post(API, json=form(id="Mock"))
        assert "Mock" in error(clash, 409, "provider_exists")
        # id를 비우면 이름에서 만들고, 겹치면 번호를 붙인다.
        first = await client.post(API, json=form(label="mock", id=""))
        assert first.json()["id"] == "mock-2"
        again = await client.post(API, json=form(id="mock-2"))
        error(again, 409, "provider_exists")

        for body in (
            form(models=[]),
            form(server_type="vllm"),
            form(base_url="not a url"),
            form(api_key_env="sk-secret-value"),
            form(api_key="sk-secret-value"),
            form(context_window="many"),
        ):
            response = await client.post(API, json=body)
            error(response, 422, "invalid_request")
            assert "sk-secret" not in response.text
        error(await client.put(f"{API}/mock-2", json={"text": "x", "extra": 1}), 422,
              "invalid_request")  # fmt: skip
    files = sorted(p.name for p in (studio.world.data_dir / "local-llms").iterdir())
    assert files == ["mock-2.yaml"]


async def test_local_llm_routes_need_a_session_and_the_same_origin(studio: Studio) -> None:
    async with studio.client(login=False) as client:
        for method, path in (
            ("POST", API),
            ("GET", f"{API}/x"),
            ("PUT", f"{API}/x"),
            ("DELETE", f"{API}/x"),
        ):
            response = await client.request(method, path, json=form())
            assert response.status_code == 401, (method, response.text)
    async with studio.client() as client:
        response = await client.post(API, json=form(), headers={"Origin": "http://evil.example"})
        assert response.status_code == 403
    assert not (studio.world.data_dir / "local-llms").exists()


# --- Hub: 마운트, 다시 만들기, 닫기 ---


def make_hub(world: World, providers_yaml: str = "providers: []\n") -> AgentHub:
    world.data_dir.mkdir(parents=True, exist_ok=True)
    path = world.data_dir / "providers.yaml"
    path.write_text(providers_yaml, encoding="utf-8")
    return AgentHub(
        world.services,
        data_dir=world.data_dir,
        authenticator=StudioAuthenticator(StudioAuth(port=PORT)),
        providers=ProviderCatalog(path),
    )


def write_managed(world: World, name: str, text: str) -> Path:
    directory = world.data_dir / "local-llms"
    directory.mkdir(parents=True, exist_ok=True)
    # 설정 화면처럼 새 파일로 바꿔 저장한다.
    temp = directory / f".{name}.tmp"
    temp.write_text(text, encoding="utf-8")
    target = directory / name
    temp.replace(target)
    return target


async def finished(slot: AgentApp) -> None:
    assert slot.worker is not None
    await asyncio.wait_for(slot.worker, 5)


async def test_managed_local_llm_is_mounted_rebuilt_and_dropped(
    world: World, builds: FakeBuilds
) -> None:
    hub = make_hub(world)
    path = write_managed(world, "lab.yaml", LOCAL_YAML)
    first = await hub.acquire(world.workspace_id, "lab")
    hub.release(first)
    (settings,) = builds.settings
    assert (settings.runtime, settings.llm_provider) == ("loop", "local")
    assert settings.local_llm_config == path
    assert await hub.acquire(world.workspace_id, "lab") is first
    hub.release(first)

    # 파일을 고치면 유휴 앱을 다시 만든다.
    write_managed(world, "lab.yaml", LOCAL_YAML.replace("m1", "m2"))
    second = await hub.acquire(world.workspace_id, "lab")
    assert second is not first and len(builds.llms) == 2
    await finished(first)
    assert builds.closed == [0]
    hub.release(second)

    # 파일을 지우면 404이고 유휴 앱을 닫는다.
    path.unlink()
    with pytest.raises(NotFoundError):
        await hub.acquire(world.workspace_id, "lab")
    await finished(second)
    assert builds.closed == [0, 1]
    await hub.aclose()


async def test_a_running_request_keeps_its_app_when_the_file_goes_away(
    world: World, builds: FakeBuilds
) -> None:
    hub = make_hub(world)
    path = write_managed(world, "lab.yaml", LOCAL_YAML)
    busy = await hub.acquire(world.workspace_id, "lab")
    path.unlink()
    # 진행 중인 Run의 승인·취소 요청은 그 Run을 가진 앱으로 간다.
    assert await hub.acquire(world.workspace_id, "lab") is busy
    hub.release(busy)
    hub.release(busy)
    with pytest.raises(NotFoundError):
        await hub.acquire(world.workspace_id, "lab")
    await hub.aclose()
    assert builds.closed == [0]


async def test_building_an_app_protects_the_key_names_it_reads_now(
    world: World, builds: FakeBuilds
) -> None:
    """카탈로그의 스탬프 캐시가 낡아도(같은 시각·크기·파일 id로 내용만 바뀜) 앱을 만들기 직전에
    그 파일의 api_key_env 이름을 다시 읽어 보호한다."""
    world.data_dir.mkdir(parents=True, exist_ok=True)
    providers_path = world.data_dir / "providers.yaml"
    providers_path.write_text("providers: []\n", encoding="utf-8")
    catalog = ProviderCatalog(
        providers_path, on_reload=KeyProtection(world.services.environments).update
    )
    hub = AgentHub(
        world.services,
        data_dir=world.data_dir,
        authenticator=StudioAuthenticator(StudioAuth(port=PORT)),
        providers=catalog,
    )
    keyed = LOCAL_YAML.replace("    models:", "    api_key_env: SSD_TEST_STALE_KEY\n    models:")
    hidden = keyed.replace("    api_key_env:", "    #pi_key_env:")
    path = write_managed(world, "lab.yaml", hidden)
    catalog.load()
    before = path.stat()
    path.write_text(keyed, encoding="utf-8")  # 같은 파일, 같은 크기
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    catalog.load()
    assert "SSD_TEST_STALE_KEY" not in world.environments.protected

    slot = await hub.acquire(world.workspace_id, "lab")
    hub.release(slot)
    assert "SSD_TEST_STALE_KEY" in world.environments.protected
    await hub.aclose()


async def test_a_clashing_file_is_unavailable_and_does_not_shadow(
    world: World, builds: FakeBuilds
) -> None:
    hub = make_hub(
        world,
        "providers:\n"
        "  - {id: lab, kind: openai, base_url: 'http://127.0.0.1:9/v1', model: m,"
        " no_api_key: true}\n",
    )
    write_managed(world, "LAB.yaml", LOCAL_YAML)
    slot = await hub.acquire(world.workspace_id, "lab")
    hub.release(slot)
    assert builds.settings[0].llm_provider == "openai"
    clash = next(entry for entry in hub.providers.load().entries if entry.managed)
    with pytest.raises(UnavailableError) as caught:
        await hub.acquire(world.workspace_id, clash.id)
    assert "겹친다" in caught.value.message
    await hub.aclose()
