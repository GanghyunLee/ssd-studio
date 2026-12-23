"""DB Studio integration using loopback mock completions and no live databases."""

import asyncio
import json
import ssl
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from ssd_studio.agent import db_network, mount
from ssd_studio.services import db_driver
from ssd_studio.services.db_models import DbResult, DbSchema, DbSourceInput

from .conftest import World, running_studio
from .test_delegation import PROVIDERS, _call, _completion, _model_server, _wire_tools

API = "/api/studio/db"
SOURCE = dict(
    name="Sales",
    engine="mysql",
    host="hidden.example",
    database="hidden_db",
    username="hidden_user",
    password="hidden_secret",
    port=3306,
    tls=True,
)
SQL = "select id from orders where qty > 1"


@pytest.fixture(autouse=True)
def isolated_network(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def path() -> Path:
        return tmp_path / "network.json"

    monkeypatch.setattr(mount, "default_settings_path", path)
    monkeypatch.setattr(db_network, "default_settings_path", path)


async def test_authenticated_registration_confirmation_and_removal(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    execute = Mock(return_value=DbResult(columns=["id"], rows=[["42"]]))
    monkeypatch.setattr(db_driver, "execute_query", execute)
    monkeypatch.setattr(db_driver, "test_connection", Mock(side_effect=RuntimeError(str(SOURCE))))
    async with running_studio(world) as studio:
        async with studio.client(login=False) as client:
            for path in (f"{API}/sources", "/api/settings/network"):
                assert (await client.get(path)).status_code == 401
            assert (await client.post("/db-agent/_standalone/mock/api/sessions")).status_code == 401
        async with studio.client() as client:
            failed = await client.post(f"{API}/test", json=SOURCE)
            assert failed.status_code == 503 and "hidden" not in failed.text
            assert (await client.get(f"{API}/sources")).json() == []
            add = await client.post(f"{API}/sources", json=SOURCE)
            assert "hidden" not in add.text
            key = add.json()["id"]
            other = (await client.post(f"{API}/sources", json={**SOURCE, "name": "Other"})).json()[
                "id"
            ]
            assert "hidden" not in (await client.get(f"{API}/sources")).text
            assert "hidden" not in (world.data_dir / "studio.json").read_text(encoding="utf-8")
            body = {"source_id": key, "sql": SQL}
            invalid = await client.post(f"{API}/drafts", json={**body, "sql": "delete from orders"})
            assert invalid.status_code == 422
            draft = (await client.post(f"{API}/drafts", json=body)).raise_for_status().json()
            target = {"source_id": key, "draft_id": draft["id"]}
            for patch in (
                {},
                {"confirmed": False},
                {"confirmed": 1},
                {"confirmed": True, "sql": "select * from orders"},
            ):
                assert (await client.post(f"{API}/execute", json=target | patch)).status_code == 422
            target["confirmed"] = True
            wrong = await client.post(f"{API}/execute", json={**target, "source_id": other})
            assert wrong.status_code == 409
            execute.assert_not_called()
            responses = await asyncio.gather(
                *(client.post(f"{API}/execute", json=target) for _ in range(2))
            )
            assert sorted(r.status_code for r in responses) == [200, 404]
            assert execute.call_count == 1 and execute.call_args.kwargs["sql"] == draft["sql"]
            assert execute.call_args.args[0].name == SOURCE["name"]
            fresh = (await client.post(f"{API}/drafts", json=body)).json()
            assert (await client.delete(f"{API}/sources/{key}")).status_code == 204
            assert (await client.get(f"{API}/drafts/{fresh['id']}")).status_code == 404


@pytest.mark.parametrize("standalone", [True, False])
async def test_wire_only_selected_metadata_and_draft(
    world: World, monkeypatch: pytest.MonkeyPatch, standalone: bool
) -> None:
    def reply(model: str, messages: list[dict[str, Any]]) -> Any:
        count = sum(m["role"] == "tool" for m in messages)
        if count == 0:
            return _call(model, "db_plan", {"action": "schema"})
        if count == 1:
            return _call(model, "db_plan", {"action": "draft", "sql": SQL})
        return _completion(model, {"content": "Ready"})

    (Path(world.workspace_path) / "notes.md").write_text("linked-note", encoding="utf-8")
    inspect = Mock(return_value=DbSchema(engine="mysql", tables=["orders"]))
    monkeypatch.setattr(db_driver, "inspect_schema", inspect)
    execute = Mock(side_effect=AssertionError("model cannot execute"))
    monkeypatch.setattr(db_driver, "execute_query", execute)
    async with (
        _model_server(world, reply=reply) as requests,
        running_studio(world, PROVIDERS) as studio,
        studio.client() as client,
    ):
        key = (await client.post(f"{API}/sources", json=SOURCE)).json()["id"]
        scope = "_standalone" if standalone else world.workspace_id
        base = f"/db-agent/{scope}/local/api/sessions"
        sid = (await client.post(base)).raise_for_status().json()["id"]
        ctx: dict[str, Any] = {"db_source_id": key}
        if not standalone:
            ctx["db_markdown"] = ["notes.md"]
        call = studio.stream(
            f"{base}/{sid}/messages",
            {
                "content": "Draft a query",
                "options": {"model": "selected-model"},
                "client_context": ctx,
            },
        )
        await asyncio.wait_for(call.start(), 10)
        assert call.events[-1]["type"] == "run_completed", call.text
        assert len(requests) == 3
        for request in requests:
            assert set(_wire_tools(request)) == {"db_plan"}
            assert "hidden" not in repr(request) and key not in repr(request)
        assert ("linked-note" in repr(requests[-1])) is not standalone
        assert "orders" in repr(requests[1])
        inspect.assert_called_once()
        assert inspect.call_args.args[0].name == "Sales"
        execute.assert_not_called()
        events = [e for e in call.events if e["type"] == "tool_call_completed"]
        draft_id = json.loads(events[-1]["content"])["draft_id"]
        draft = (await client.get(f"{API}/drafts/{draft_id}")).raise_for_status().json()
        assert draft["source_id"] == key and "orders" in draft["sql"]


async def test_network_ui_and_per_connection_policy(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "agent_network.settings.system_proxies",
        lambda: {
            "https": "http://system:8080",
            "no": "*.internal,10.0.0.0/8,hidden.example:3307",
        },
    )
    source = DbSourceInput.model_validate(SOURCE)
    resolve = db_network.db_network
    assert resolve(source).proxy == "http://system:8080"
    for patch in ({"host": "foo.internal"}, {"host": "10.1.2.3"}, {"port": 3307}, {"host": "::1"}):
        assert resolve(source.model_copy(update=patch)).proxy is None
    async with running_studio(world) as studio, studio.client() as client:
        path = "/api/settings/network"
        assert (await client.get(path)).json()["proxy_mode"] == "system"
        manual = {
            "proxy_mode": "manual",
            "proxy_url": "http://user:secret@proxy:3128",
            "no_proxy": "lab",
        }
        saved = await client.put(path, json=manual)
        assert saved.status_code == 200 and "secret" not in saved.text
        assert "secret" not in (await client.get(path)).text
        policy = resolve(source)
        assert policy.proxy == manual["proxy_url"] and "secret" not in repr(policy)
        assert (
            policy.ssl_context.verify_mode == ssl.CERT_REQUIRED
            and policy.ssl_context.check_hostname
        )
        assert resolve(source.model_copy(update={"host": "lab"})).proxy is None
        invalid = await client.put(
            path, json={**manual, "ca_bundle": str(world.data_dir / "missing.pem")}
        )
        assert invalid.status_code == 422 and "secret" not in invalid.text
        assert (await client.put(path, json={"proxy_mode": "direct"})).is_success
        assert resolve(source).proxy is None


async def test_disconnected_query_keeps_source_pinned_until_driver_closes(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    from threading import Event

    started, release = Event(), Event()

    def execute(*args: object, **kwargs: object) -> DbResult:
        started.set()
        assert release.wait(10)
        return DbResult(columns=["id"], rows=[])

    monkeypatch.setattr(db_driver, "execute_query", execute)
    async with running_studio(world) as studio, studio.client() as client:
        key = (await client.post(f"{API}/sources", json=SOURCE)).json()["id"]
        body = {"source_id": key, "sql": SQL}
        draft = (await client.post(f"{API}/drafts", json=body)).json()
        query = asyncio.create_task(
            client.post(
                f"{API}/execute",
                json={
                    "source_id": key,
                    "draft_id": draft["id"],
                    "confirmed": True,
                    "include_plan": True,
                },
            )
        )
        try:
            assert await asyncio.to_thread(started.wait, 5)
            query.cancel()
            with pytest.raises(asyncio.CancelledError):
                await query
            assert studio.app.state.db_hub.has_active_work
            assert (await client.delete(f"{API}/sources/{key}")).status_code == 409
        finally:
            release.set()
        async with asyncio.timeout(5):
            while studio.app.state.db_hub.has_active_work:  # noqa: ASYNC110 - public busy flag
                await asyncio.sleep(0.01)
        assert (await client.delete(f"{API}/sources/{key}")).status_code == 204


def test_system_environment_bypass_and_ca(monkeypatch: pytest.MonkeyPatch) -> None:
    import certifi
    from agent_network import NetworkSettings

    source = DbSourceInput.model_validate(SOURCE)
    monkeypatch.delenv("https_proxy", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)
    monkeypatch.setenv("HTTPS_PROXY", "http://example-proxy:3128")
    monkeypatch.setenv("NO_PROXY", "hidden.example:3306")
    assert db_network.db_network(source).proxy is None
    monkeypatch.setenv("NO_PROXY", "other.example")
    assert db_network.db_network(source).proxy == "http://example-proxy:3128"
    context = Mock()
    monkeypatch.setattr(ssl, "create_default_context", Mock(return_value=context))
    pem = Path(certifi.where())
    monkeypatch.setattr(db_network, "settings", lambda: NetworkSettings(ca_bundle=pem))
    assert db_network.db_network(source).ssl_context is context
    context.load_default_certs.assert_called_once()
    context.load_verify_locations.assert_called_once_with(cafile=pem)
