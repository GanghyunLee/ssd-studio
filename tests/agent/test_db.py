"""DB Studio integration using loopback mock completions and no live databases."""

import asyncio
import json
import ssl
from pathlib import Path
from threading import Event
from typing import Any
from unittest.mock import MagicMock, Mock

import httpx
import pytest
from agent_core import ToolContext, ToolError
from pydantic import SecretStr, ValidationError

from ssd_studio.agent import db_network, mount
from ssd_studio.agent.db import DbPlan, DbTool
from ssd_studio.agent.prompt import db_system_prompt
from ssd_studio.errors import UnavailableError
from ssd_studio.services import db_driver
from ssd_studio.services.db import DbService
from ssd_studio.services.db_credentials import DbCredentials
from ssd_studio.services.db_models import DbResult, DbSchema, DbSourceInput
from ssd_studio.services.state import StateStore

from .conftest import World, running_studio
from .test_delegation import PROVIDERS, _call, _completion, _model_server, _wire_tools

API = "/api/studio/db"
PROFILES = f"{API}/profiles"
PROFILE = dict(
    name="Sales",
    engine="mysql",
    host="hidden.example",
    database="hidden_db",
    username="hidden_user",
    port=3306,
    tls=True,
)
PASSWORD = "hidden_secret"
SOURCE = {**PROFILE, "password": PASSWORD}
CONNECT = {"revision": 1, "password": PASSWORD}
SAVE = {**CONNECT, "save_password": True}
SQL = "select id from orders where qty > 1"


@pytest.fixture(autouse=True)
def isolated_network(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def path() -> Path:
        return tmp_path / "network.json"

    monkeypatch.setattr(mount, "default_settings_path", path)
    monkeypatch.setattr(db_network, "default_settings_path", path)


@pytest.fixture(autouse=True)
def credentials(monkeypatch: pytest.MonkeyPatch) -> dict[str, SecretStr]:
    # Never read or write the Windows user's credentials in integration tests.
    values: dict[str, SecretStr] = {}
    monkeypatch.setattr(
        DbCredentials, "status", lambda self, p: "saved" if p.id in values else "empty"
    )
    monkeypatch.setattr(DbCredentials, "read", lambda self, p: values.get(p.id))
    monkeypatch.setattr(
        DbCredentials, "save", lambda self, p, password: values.update({p.id: password})
    )
    monkeypatch.setattr(DbCredentials, "delete", lambda self, p: values.pop(p.id, None))
    return values


async def _save_profile(client: httpx.AsyncClient) -> str:
    saved = (await client.post(PROFILES, json=PROFILE)).raise_for_status().json()
    assert saved == {**PROFILE, "id": saved["id"], "revision": 1, "credential_status": "empty"}
    return f"{PROFILES}/{saved['id']}"


async def _connect(
    client: httpx.AsyncClient, path: str, revision: int = 1, *, save: bool = False
) -> str:
    body = {**(SAVE if save else CONNECT), "revision": revision}
    connected = await client.post(f"{path}/connect", json=body)
    source = connected.raise_for_status().json()
    assert f"{PROFILES}/{source['profile_id']}" == path and source["id"] != source["profile_id"]
    assert "hidden" not in connected.text
    return source["id"]


async def test_authenticated_registration_confirmation_and_removal(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    execute = Mock(return_value=DbResult(columns=["id"], rows=[["42"]]))
    monkeypatch.setattr(db_driver, "execute_query", execute)
    monkeypatch.setattr(db_driver, "test_connection", Mock(side_effect=RuntimeError(str(SOURCE))))
    async with running_studio(world) as studio:
        async with studio.client(login=False) as client:
            for path in (f"{API}/sources", PROFILES, "/api/settings/network"):
                assert (await client.get(path)).status_code == 401
            assert (await client.post(PROFILES, json=PROFILE)).status_code == 401
            preview = {"source_id": "unknown", "table": "orders"}
            assert (await client.post(f"{API}/preview", json=preview)).status_code == 401
            assert (await client.post(f"{PROFILES}/id/connect", json=SAVE)).status_code == 401
            assert (await client.delete(f"{PROFILES}/id/credential?revision=1")).status_code == 401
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


async def test_table_search_passes_literal_text_only_for_lists(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    inspect = Mock(return_value=DbSchema(engine="mysql", tables=["daily_%Orders"]))
    monkeypatch.setattr(db_driver, "inspect_schema", inspect)
    async with running_studio(world) as studio, studio.client() as client:
        key = (await client.post(f"{API}/sources", json=SOURCE)).raise_for_status().json()["id"]
        query = {"source_id": key, "search": "_%orD"}
        response = await client.post(f"{API}/schema", json=query)
        assert response.raise_for_status().json()["tables"] == ["daily_%Orders"]
        assert inspect.call_args.kwargs == {"table": None, "search": "_%orD"}
        for invalid in ({"table": "orders"}, {"search": "x" * 257}):
            assert (await client.post(f"{API}/schema", json=query | invalid)).status_code == 422
        inspect.assert_called_once()


@pytest.mark.parametrize(
    ("engine", "sql"),
    [
        ("mysql", "SELECT * FROM `Order Details` LIMIT 50"),
        ("oracle", 'SELECT * FROM "Order Details" FETCH FIRST 50 ROWS ONLY'),
    ],
)
async def test_preview_is_a_validated_one_use_draft(
    world: World, monkeypatch: pytest.MonkeyPatch, engine: str, sql: str
) -> None:
    connect = MagicMock()
    cursor = connect.return_value.cursor.return_value
    monkeypatch.setattr(db_driver, "_connect", connect)
    execute = Mock(return_value=DbResult(columns=["id"], rows=[["1"]]))
    monkeypatch.setattr(db_driver, "execute_query", execute)
    async with running_studio(world) as studio, studio.client() as client:
        add = await client.post(f"{API}/sources", json={**SOURCE, "engine": engine})
        key = add.raise_for_status().json()["id"]
        body = {"source_id": key, "table": "Order Details"}
        url = f"{API}/preview"
        assert (await client.post(url, json={**body, "sql": SQL})).status_code == 422
        connect.assert_not_called()
        cursor.__iter__.return_value = [("bad-name",)]
        invalid = await client.post(url, json={**body, "table": "bad-name"})
        assert invalid.status_code == 422 and "테이블 이름" in invalid.text
        cursor.__iter__.return_value = [("Order Details",)]
        draft = (await client.post(url, json=body)).raise_for_status().json()
        assert draft == {"id": draft["id"], "source_id": key, "sql": sql}
        assert (await client.get(f"{API}/drafts/{draft['id']}")).json() == draft
        assert all(call.args[0] != sql for call in cursor.execute.call_args_list)
        target = {"source_id": key, "draft_id": draft["id"], "confirmed": False}
        assert (await client.post(f"{API}/execute", json=target)).status_code == 422
        execute.assert_not_called()
        target["confirmed"] = True
        result = await client.post(f"{API}/execute", json=target)
        assert result.raise_for_status().json()["rows"] == [["1"]]
        assert (await client.post(f"{API}/execute", json=target)).status_code == 404
        execute.assert_called_once()
        assert execute.call_args.kwargs["sql"] == draft["sql"]


async def test_profiles_survive_restart_without_sources_or_passwords(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.services.projects.unregister(world.project.id)
    check = Mock()
    monkeypatch.setattr(db_driver, "test_connection", check)
    path = world.services.state.path
    async with running_studio(world) as studio, studio.client() as client:
        profile = await _save_profile(client)
        check.assert_not_called()
        assert (await client.get(f"{API}/sources")).json() == []
        first = await _connect(client, profile)
        raw = path.read_text(encoding="utf-8")
        assert '"password"' not in raw and PASSWORD not in raw and first not in raw
        [stored] = json.loads(raw)["db_profiles"]
        assert (await client.get(PROFILES)).json() == [{**stored, "credential_status": "empty"}]

    world.services.state = StateStore(path)
    async with running_studio(world) as studio, studio.client() as client:
        assert (await client.get(f"{API}/sources")).json() == []
        [restored] = (await client.get(PROFILES)).json()
        assert f"{PROFILES}/{restored['id']}" == profile
        edited = {**PROFILE, "engine": "oracle", "port": 1521, "database": "sales", "tls": False}
        saved = await client.put(f"{profile}?revision=1", json=edited)
        updated = {**edited, "id": restored["id"], "revision": 2, "credential_status": "empty"}
        assert saved.raise_for_status().json() == updated
        assert (await client.post(f"{profile}/connect", json=CONNECT)).status_code == 409
        assert (await client.delete(f"{profile}?revision=1")).status_code == 409
        check.assert_called_once()
        assert await _connect(client, profile, 2) != first
        assert check.call_args.args[0] == DbSourceInput.model_validate(
            {**edited, "password": PASSWORD}
        )
        assert (await client.delete(f"{profile}?revision=2")).status_code == 204
        assert (await client.get(f"{API}/sources")).json() == []
    assert StateStore(path).snapshot().db_profiles == []


async def test_opt_in_password_reuse_replacement_and_removal(
    world: World, monkeypatch: pytest.MonkeyPatch, credentials: dict[str, SecretStr]
) -> None:
    check = Mock()
    monkeypatch.setattr(db_driver, "test_connection", check)
    path = world.services.state.path
    async with running_studio(world) as studio, studio.client() as client:
        profile = await _save_profile(client)
        key = await _connect(client, profile, save=True)
        raw = path.read_text(encoding="utf-8")
        assert '"password"' not in raw and PASSWORD not in raw and "credential_status" not in raw

    world.services.state = StateStore(path)
    async with running_studio(world) as studio, studio.client() as client:
        listing = await client.get(PROFILES)
        [saved] = listing.json()
        assert saved["credential_status"] == "saved" and PASSWORD not in listing.text
        assert credentials == {saved["id"]: SecretStr(PASSWORD)}
        assert (await client.get(f"{API}/sources")).json() == []
        connect = f"{profile}/connect"
        for invalid in ({"revision": 1, "save_password": True}, {**CONNECT, "save_password": 1}):
            assert (await client.post(connect, json=invalid)).status_code == 422
        check.assert_called_once()
        reused = await client.post(connect, json={"revision": 1})
        assert reused.raise_for_status().json()["id"] != key and "hidden" not in reused.text
        assert check.call_args.args[0].password == SecretStr(PASSWORD)

        replacement = "hidden_replacement"
        (await client.post(connect, json={**CONNECT, "password": replacement})).raise_for_status()
        assert check.call_args.args[0].password == SecretStr(replacement)
        assert credentials[saved["id"]] == SecretStr(PASSWORD)
        replaced = await client.post(connect, json={**SAVE, "password": replacement})
        assert credentials[saved["id"]] == SecretStr(replacement)
        assert replacement not in replaced.text
        assert replacement not in path.read_text(encoding="utf-8")
        assert (await client.delete(f"{profile}/credential?revision=1")).status_code == 204
        assert not credentials
        assert (await client.get(f"{API}/sources")).json() == [replaced.raise_for_status().json()]
        assert (await client.post(connect, json={"revision": 1})).status_code == 422


async def test_unavailable_credentials_allow_only_manual_connection(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(db_driver, "test_connection", Mock())
    async with running_studio(world) as studio, studio.client() as client:
        profile = await _save_profile(client)
        monkeypatch.setattr(DbCredentials, "status", Mock(return_value="unavailable"))
        for method in ("read", "save", "delete"):
            monkeypatch.setattr(
                DbCredentials, method, Mock(side_effect=UnavailableError("offline"))
            )
        assert (await client.get(PROFILES)).json()[0]["credential_status"] == "unavailable"
        for body in (SAVE, {"revision": 1}):
            result = await client.post(f"{profile}/connect", json=body)
            assert result.status_code == 503 and PASSWORD not in result.text
        assert (await client.delete(f"{profile}/credential?revision=1")).status_code == 503
        assert (await client.get(f"{API}/sources")).json() == []
        await _connect(client, profile)


async def test_profile_errors_keep_previous_source_and_draft(
    world: World,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    credentials: dict[str, SecretStr],
) -> None:
    check = Mock()
    monkeypatch.setattr(db_driver, "test_connection", check)
    async with running_studio(world) as studio, studio.client() as client:
        invalid = await client.post(PROFILES, json=SOURCE)
        assert invalid.status_code == 422 and PASSWORD not in invalid.text
        profile = await _save_profile(client)
        key = await _connect(client, profile, save=True)
        original = (await client.get(PROFILES)).json()
        body = {"source_id": key, "sql": SQL}
        draft = (await client.post(f"{API}/drafts", json=body)).raise_for_status().json()

        unchanged = await client.put(f"{profile}?revision=1", json=PROFILE)
        assert unchanged.raise_for_status().json() == original[0]
        duplicate = await client.post(PROFILES, json={**PROFILE, "name": " sales "})
        assert duplicate.status_code == 409

        check.side_effect = RuntimeError(str(SOURCE))
        invalid = await client.post(
            f"{profile}/connect", json={**CONNECT, "password": PASSWORD * 500}
        )
        assert invalid.status_code == 422 and PASSWORD not in invalid.text
        failed = await client.post(f"{profile}/connect", json={**SAVE, "password": "hidden_bad"})
        assert failed.status_code == 503 and "hidden" not in failed.text
        assert PASSWORD not in caplog.text and "hidden_bad" not in caplog.text
        monkeypatch.setattr(
            world.services.state, "_write", Mock(side_effect=[OSError(), ValueError()])
        )
        changed = await client.put(f"{profile}?revision=1", json={**PROFILE, "port": 3307})
        assert changed.status_code == 503
        assert (await client.delete(f"{profile}?revision=1")).status_code == 503
        assert (await client.get(PROFILES)).json() == original
        assert credentials == {original[0]["id"]: SecretStr(PASSWORD)}
        [active] = (await client.get(f"{API}/sources")).json()
        assert active["id"] == key
        assert (await client.get(f"{API}/drafts/{draft['id']}")).json() == draft


@pytest.mark.parametrize("change", ["edit", "delete", "reconnect"])
async def test_replaced_source_and_pending_draft_cannot_execute(
    world: World, monkeypatch: pytest.MonkeyPatch, change: str, credentials: dict[str, SecretStr]
) -> None:
    execute = Mock()
    monkeypatch.setattr(db_driver, "test_connection", Mock())
    monkeypatch.setattr(db_driver, "execute_query", execute)
    async with running_studio(world) as studio, studio.client() as client:
        profile = await _save_profile(client)
        key = await _connect(client, profile, save=True)
        body = {"source_id": key, "sql": SQL}
        draft = (await client.post(f"{API}/drafts", json=body)).raise_for_status().json()
        if change == "delete":
            assert (await client.delete(f"{profile}?revision=1")).status_code == 204
            assert not credentials
            assert (await client.get(f"{API}/sources")).json() == []
        else:
            if change == "edit":
                changed = await client.put(f"{profile}?revision=1", json={**PROFILE, "port": 3307})
                changed.raise_for_status()
                assert not credentials
                assert (await client.get(f"{API}/sources")).json() == []
            new_key = await _connect(client, profile, 2 if change == "edit" else 1)
            [active] = (await client.get(f"{API}/sources")).json()
            assert key != new_key == active["id"]
        assert (await client.get(f"{API}/drafts/{draft['id']}")).status_code == 404
        target = {"source_id": key, "draft_id": draft["id"], "confirmed": True}
        assert (await client.post(f"{API}/execute", json=target)).status_code == 404
        execute.assert_not_called()


@pytest.mark.parametrize(
    ("operation", "change", "expected_status"),
    [
        ("connect", "edit", 409),
        ("connect", "delete", 404),
        ("draft", "edit", 404),
        ("draft", "delete", 404),
        ("preview", "delete", 404),
    ],
)
async def test_profile_change_discards_inflight_results(
    world: World,
    monkeypatch: pytest.MonkeyPatch,
    operation: str,
    change: str,
    expected_status: int,
    credentials: dict[str, SecretStr],
) -> None:
    started, release = Event(), Event()

    def pause(*args: object) -> str:
        started.set()
        assert release.wait(10)
        return SQL

    monkeypatch.setattr(db_driver, "test_connection", Mock())
    async with running_studio(world) as studio, studio.client() as client:
        profile = await _save_profile(client)
        if operation == "connect":
            monkeypatch.setattr(db_driver, "test_connection", pause)
            pending = asyncio.create_task(client.post(f"{profile}/connect", json=SAVE))
        else:
            key = await _connect(client, profile)
            monkeypatch.setattr(db_driver, "validate_sql", pause)
            if operation == "preview":
                monkeypatch.setattr(db_driver, "preview_sql", Mock(return_value=SQL))
                path, body = "preview", {"source_id": key, "table": "orders"}
            else:
                path, body = "drafts", {"source_id": key, "sql": SQL}
            pending = asyncio.create_task(client.post(f"{API}/{path}", json=body))
        try:
            assert await asyncio.to_thread(started.wait, 5)
            if operation == "connect":
                assert (await client.delete(f"{profile}/credential?revision=1")).status_code == 409
                assert (await client.post(f"{profile}/connect", json=CONNECT)).status_code == 409
            if change == "edit":
                changed = await client.put(f"{profile}?revision=1", json={**PROFILE, "port": 3307})
            else:
                changed = await client.delete(f"{profile}?revision=1")
            changed.raise_for_status()
        finally:
            release.set()
        assert (await pending).status_code == expected_status
        assert (await client.get(f"{API}/sources")).json() == []
        assert not credentials


async def test_relations_api_preserves_flat_erd(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    connect = MagicMock()
    monkeypatch.setattr(db_driver, "_connect", connect)
    cursor = connect.return_value.cursor.return_value
    cursor.fetchmany.return_value = [("items", "order_id", "orders", "id", "fk_order")]
    async with running_studio(world) as studio, studio.client() as client:
        key = (await client.post(f"{API}/sources", json=SOURCE)).raise_for_status().json()["id"]
        target = {"source_id": key}
        response = await client.post(f"{API}/relations", json=target)
        assert response.raise_for_status().json() == {
            "relations": [
                {
                    "table": "items",
                    "column": "order_id",
                    "referenced_table": "orders",
                    "referenced_column": "id",
                }
            ],
            "truncated": False,
        }
        extra = await client.post(f"{API}/relations", json=target | {"table": "items"})
        assert extra.status_code == 422


async def test_db_plan_rejects_invalid_combinations_before_access(
    world: World, tool_ctx: ToolContext
) -> None:
    network = Mock()
    db = DbService(network, world.services.state)
    key = db.register(DbSourceInput.model_validate(SOURCE)).id
    tool = DbTool(db, world.services.workspace_files, Mock())
    tool_ctx.client_context["db_source_id"] = key
    with pytest.raises(ToolError, match="소스"):
        await tool.run(DbPlan(action="relations", table="orders"), tool_ctx)
    tool_ctx.run_client_context["db_source_id"] = key
    for invalid in (
        DbPlan(action="schema", table="orders", search="ord"),
        DbPlan(action="schema", table="orders", search=""),
        DbPlan(action="schema", search="ord", sql=SQL),
        DbPlan(action="relations"),
        DbPlan(action="relations", table="orders", search="ord"),
        DbPlan(action="relations", table="orders", sql=SQL),
        DbPlan(action="draft"),
        DbPlan(action="draft", search="ord", sql=SQL),
        DbPlan(action="draft", table="orders", sql=SQL),
        DbPlan(action="draft", sql="DELETE FROM orders"),
    ):
        with pytest.raises(ToolError):
            await tool.run(invalid, tool_ctx)
    for invalid_args in (
        {"action": "execute", "sql": SQL},
        {"action": "relations", "table": ""},
        {"action": "schema", "search": "x" * 257},
        {"action": "schema", "source_id": key},
        {"action": "relations", "table": "orders", "db_source_id": key},
    ):
        with pytest.raises(ValidationError):
            DbPlan.model_validate(invalid_args)
    network.assert_not_called()


@pytest.mark.parametrize("engine", ["mysql", "oracle"])
async def test_relation_budget_keeps_complete_keys_on_pinned_source(
    world: World, monkeypatch: pytest.MonkeyPatch, tool_ctx: ToolContext, engine: str
) -> None:
    connect = MagicMock()
    monkeypatch.setattr(db_driver, "_connect", connect)
    db = DbService(Mock(), world.services.state)
    source = DbSourceInput.model_validate({**SOURCE, "engine": engine})
    tool_ctx.run_client_context["db_source_id"] = db.register(source).id
    tool_ctx.client_context["db_source_id"] = db.register(
        source.model_copy(update={"name": "Other"})
    ).id
    tool = DbTool(db, world.services.workspace_files, Mock())
    cursor = connect.return_value.cursor.return_value
    cursor.fetchmany.return_value = [
        ("items", col, "orders", ref, f"fk_{i:03}")
        for i in range(200)
        for col, ref in (("tenant", "tenant_id"), ("order_id", "id"))
    ]
    plan = DbPlan(action="relations", table="orders")
    text = await tool.run(plan, tool_ctx)
    assert connect.call_args.args[0] is source
    assert len(text) <= 15000
    result = json.loads(text)
    assert result["truncated"] and 0 < len(result["relations"]) < 200
    for relation in result["relations"]:
        assert relation["columns"] == [
            {"column": "tenant", "referenced_column": "tenant_id"},
            {"column": "order_id", "referenced_column": "id"},
        ]
    # Simulate a DB cutoff in the middle of the second key, below the JSON budget.
    monkeypatch.setattr(db_driver, "MAX_ROWS", 3)
    cursor.fetchmany.return_value = cursor.fetchmany.return_value[:4]
    result = json.loads(await tool.run(plan, tool_ctx))
    assert result["truncated"] and [r["constraint_name"] for r in result["relations"]] == ["fk_000"]


@pytest.mark.parametrize("standalone", [True, False])
async def test_wire_only_selected_metadata_and_draft(
    world: World, monkeypatch: pytest.MonkeyPatch, standalone: bool
) -> None:
    join_sql = (
        "SELECT o.id FROM orders o JOIN order_items i ON i.tenant = o.shop AND i.order_id = o.id"
    )
    actions = [
        {"action": "schema"},
        {"action": "schema", "search": "OrDeR_"},
        {"action": "schema", "table": "order_items"},
        {"action": "schema", "table": "orders"},
        {"action": "relations", "table": "orders"},
        {"action": "draft", "sql": join_sql},
    ]

    def reply(model: str, messages: list[dict[str, Any]]) -> Any:
        count = sum(m["role"] == "tool" for m in messages)
        if count < len(actions):
            return _call(model, "db_plan", actions[count])
        return _completion(model, {"content": "Ready"})

    (Path(world.workspace_path) / "notes.md").write_text("linked-note", encoding="utf-8")
    connect = MagicMock()
    monkeypatch.setattr(db_driver, "_connect", connect)
    cursor = connect.return_value.cursor.return_value
    cursor.fetchmany.side_effect = [
        [("orders",)],
        [("order_items",)],
        [("tenant", "int"), ("order_id", "int")],
        [("shop", "int"), ("id", "int")],
        [
            ("order_items", "tenant", "orders", "shop", "fk_order"),
            ("order_items", "order_id", "orders", "id", "fk_order"),
            ("orders", "billing", "addresses", "id", "fk_bill"),
            ("orders", "shipping", "addresses", "id", "fk_ship"),
        ],
    ]
    monkeypatch.setattr(db_driver, "test_connection", Mock())
    execute = Mock(side_effect=AssertionError("model cannot execute"))
    monkeypatch.setattr(db_driver, "execute_query", execute)
    async with (
        _model_server(world, reply=reply) as requests,
        running_studio(world, PROVIDERS) as studio,
        studio.client() as client,
    ):
        profile = await _save_profile(client) if standalone else None
        if profile:
            key = await _connect(client, profile)
        else:
            oracle = {**SOURCE, "engine": "oracle", "port": 1521}
            key = (await client.post(f"{API}/sources", json=oracle)).json()["id"]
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
        assert len(requests) == len(actions) + 1
        assert db_system_prompt("local") in requests[0]["messages"][0]["content"]
        for request in requests:
            assert set(_wire_tools(request)) == {"db_plan"}
            assert "hidden" not in repr(request) and key not in repr(request)
            if profile:
                assert profile.rsplit("/", 1)[1] not in repr(request)
        assert ("linked-note" in repr(requests[-1])) is not standalone
        assert "orders" in repr(requests[1])
        reads = [c for c in cursor.execute.call_args_list if c.args[0].startswith("SELECT")]
        assert [c.args[1] for c in reads] == [
            None,
            ("OrDeR_",),
            ("order_items",),
            ("orders",),
            ("orders", "orders"),
        ]
        source = connect.call_args.args[0]
        assert source.name == "Sales" and source.engine == ("mysql" if standalone else "oracle")
        assert all(c.args[0] is source for c in connect.call_args_list)
        execute.assert_not_called()
        events = [e for e in call.events if e["type"] == "tool_call_completed"]
        listing, search, items, orders, keys = [json.loads(e["content"]) for e in events[:-1]]
        assert listing["markdown"] == ([] if standalone else ["linked-note"])
        assert search["tables"] == ["order_items"] and "markdown" not in search
        assert [c["name"] for c in items["columns"]] == ["tenant", "order_id"]
        assert [c["name"] for c in orders["columns"]] == ["shop", "id"]
        assert not keys["truncated"]
        incoming, bill, ship = keys["relations"]
        assert incoming == {
            "constraint_name": "fk_order",
            "table": "order_items",
            "referenced_table": "orders",
            "columns": [
                {"column": "tenant", "referenced_column": "shop"},
                {"column": "order_id", "referenced_column": "id"},
            ],
        }
        assert [bill["constraint_name"], ship["constraint_name"]] == ["fk_bill", "fk_ship"]
        assert bill["columns"] == [{"column": "billing", "referenced_column": "id"}]
        assert ship["columns"] == [{"column": "shipping", "referenced_column": "id"}]
        draft_id = json.loads(events[-1]["content"])["draft_id"]
        draft = (await client.get(f"{API}/drafts/{draft_id}")).raise_for_status().json()
        assert draft["source_id"] == key
        assert draft["sql"] == db_driver.validate_sql(source.engine, join_sql)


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
    started, release = Event(), Event()

    def execute(*args: object, **kwargs: object) -> DbResult:
        started.set()
        assert release.wait(10)
        return DbResult(columns=["id"], rows=[])

    monkeypatch.setattr(db_driver, "execute_query", execute)
    monkeypatch.setattr(db_driver, "test_connection", Mock())
    async with running_studio(world) as studio, studio.client() as client:
        profile = await _save_profile(client)
        key = await _connect(client, profile)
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
            edited = await client.put(f"{profile}?revision=1", json={**PROFILE, "port": 3307})
            assert edited.status_code == 409
            assert (await client.delete(f"{profile}?revision=1")).status_code == 409
            assert (await client.post(f"{profile}/connect", json=CONNECT)).status_code == 409
        finally:
            release.set()
        async with asyncio.timeout(5):
            while studio.app.state.db_hub.has_active_work:  # noqa: ASYNC110 - public busy flag
                await asyncio.sleep(0.01)
        assert (await client.delete(f"{API}/sources/{key}")).status_code == 204
        assert await _connect(client, profile) != key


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
