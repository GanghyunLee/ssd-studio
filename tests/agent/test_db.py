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

from ssd_studio.agent import network
from ssd_studio.agent.db import DbPlan, DbTool
from ssd_studio.agent.prompt import db_system_prompt
from ssd_studio.errors import ConflictError, UnavailableError
from ssd_studio.services import db_driver, path_open
from ssd_studio.services.credentials import DbCredentials
from ssd_studio.services.db import DbService
from ssd_studio.services.db_models import (
    DbColumnMatch,
    DbColumns,
    DbIndex,
    DbIndexColumn,
    DbIndexes,
    DbKey,
    DbResult,
    DbSchema,
    DbSourceInput,
    StoredDbSource,
)
from ssd_studio.services.state import StateStore

from .conftest import World, running_studio
from .test_delegation import PROVIDERS, _call, _completion, _model_server, _wire_tools

API = "/api/studio/db"
SOURCES = f"{API}/sources"
SETTINGS = dict(
    name="Sales",
    engine="mysql",
    host="hidden.example",
    database="hidden_db",
    username="hidden_user",
    port=3306,
    tls=True,
)
PASSWORD = "hidden_secret"
SOURCE = {**SETTINGS, "password": PASSWORD}
SQL = "select id from orders where qty > 1"


@pytest.fixture(autouse=True)
def credentials(monkeypatch: pytest.MonkeyPatch) -> dict[str, SecretStr]:
    # Never read or write the Windows user's credentials in integration tests.
    values: dict[str, SecretStr] = {}
    monkeypatch.setattr(DbCredentials, "read", lambda self, p: values.get(self._target(p)))
    monkeypatch.setattr(
        DbCredentials, "save", lambda self, p, password: values.update({self._target(p): password})
    )
    monkeypatch.setattr(DbCredentials, "delete", lambda self, p: values.pop(self._target(p), None))
    return values


async def _register(client: httpx.AsyncClient, settings: dict[str, Any] = SOURCE) -> str:
    return (await client.post(SOURCES, json=settings)).raise_for_status().json()["id"]


@pytest.mark.parametrize("engine", ["mysql", "oracle"])
async def test_tls_defaults_off_only_for_new_sources(world: World, engine: str) -> None:
    settings = {k: v for k, v in SETTINGS.items() if k != "tls"} | {"engine": engine}
    legacy = StoredDbSource.model_validate(settings | {"id": "legacy", "revision": 1})
    assert legacy.tls is True
    async with running_studio(world) as studio, studio.client() as client:
        key = await _register(client, settings | {"password": PASSWORD})
        assert (await client.get(f"{SOURCES}/{key}")).json()["tls"] is False
        secure = await _register(client, SOURCE | {"name": "Secure", "engine": engine})
        assert (await client.get(f"{SOURCES}/{secure}")).json()["tls"] is True
        for source_id, tls in [(key, False), (secure, True)]:
            edit = settings | {"name": f"Renamed {source_id}"}
            changed = await client.put(f"{SOURCES}/{source_id}", json=edit)
            assert changed.raise_for_status().json()["tls"] is tls


async def test_favorites_scoped_to_registered_source(world: World) -> None:
    async with running_studio(world) as studio, studio.client() as client:
        source = await _register(client)
        other = await _register(client, SOURCE | {"name": "Orders"})
        path = f"{SOURCES}/{source}/favorites"
        second = f"{SOURCES}/{other}/favorites"
        body = {"name": "Serial", "folder": "QA", "sql": "SELECT * FROM orders WHERE id=:id"}
        async with studio.client(login=False) as anonymous:
            assert (await anonymous.get(path)).status_code == 401
            assert (await anonymous.post(path, json=body)).status_code == 401
        for bad in ({"name": " "}, {"sql": "\t"}, {"sql": "x" * 16001}, {"parameters": {}}):
            assert (await client.post(path, json=body | bad)).status_code == 422
        first = (await client.post(path, json=body)).raise_for_status().json()
        assert first == {**body, "id": first["id"]}
        assert (await client.post(path, json=body | {"name": " serial "})).status_code == 409
        assert (await client.get(second)).json() == []
        invalid = f"{second}/{first['id']}"
        assert (await client.put(invalid, json=body)).status_code == 404
        assert (await client.delete(invalid)).status_code == 404
        edited = body | {"name": "ID", "folder": "", "sql": SQL}
        result = await client.put(f"{path}/{first['id']}", json=edited)
        assert result.json() == {**edited, "id": first["id"]}
        saved = DbService(Mock(), StateStore(world.services.state.path))
        assert [item.model_dump() for item in saved.favorites(source)] == [result.json()]
        rename = await client.put(f"{SOURCES}/{source}", json=SETTINGS | {"name": "Reports"})
        updated = rename.raise_for_status().json()["id"]
        assert (await client.get(path)).status_code == 404
        current = f"{SOURCES}/{updated}/favorites"
        listing = await client.get(current)
        assert listing.headers["cache-control"] == "no-store"
        assert listing.json() == [result.json()]
        extra = (await client.post(second, json=body)).raise_for_status().json()
        assert (await client.delete(f"{SOURCES}/{updated}")).status_code == 204
        assert (await client.get(second)).json() == [extra]
        assert (await client.delete(f"{second}/{extra['id']}")).status_code == 204
        assert not StateStore(world.services.state.path).snapshot().db_favorites


async def test_parameterized_drafts_keep_the_template_and_execute_only_the_approved_sql(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    execute = Mock(return_value=DbResult(columns=["id"], rows=[["123"]], truncated=False))
    monkeypatch.setattr(db_driver, "execute_query", execute)
    async with running_studio(world) as studio, studio.client() as client:
        key = await _register(client)
        sql = "SELECT id FROM orders WHERE code = :code"
        body = {
            "source_id": key,
            "sql": sql,
            "parameters": {"code": {"type": "text", "value": "001"}},
        }
        draft = (await client.post(f"{API}/drafts", json=body)).raise_for_status().json()
        export = (await client.post(f"{API}/export-drafts", json=body)).raise_for_status().json()
        execute.assert_not_called()
        assert draft["input_sql"] == export["input_sql"] == sql
        assert export["sql"] == "SELECT id FROM orders WHERE code = '001'"
        assert draft["sql"] == export["sql"] + " LIMIT 1001"
        approval = {"source_id": key, "draft_id": draft["id"], "confirmed": True}
        (await client.post(f"{API}/execute", json=approval)).raise_for_status()
        assert execute.call_args.kwargs["sql"] == draft["sql"]
        assert (await client.post(f"{API}/execute", json=approval)).status_code == 404
        execute.assert_called_once()


async def test_cancel_queued_export_releases_source_before_a_slot_opens(
    world: World, tmp_path: Path
) -> None:
    network = Mock()
    db = DbService(network, world.services.state)
    key = db.register(DbSourceInput.model_validate(SOURCE)).id
    draft = await db.draft(key, SQL, export=True)
    db._slots = asyncio.Semaphore(0)
    try:
        job = db.start_export(key, draft.id, confirmed=True, format="csv", folder=str(tmp_path))
        await asyncio.sleep(0)
        assert db.cancel_export(job.id).state == "cancelling"
        async with asyncio.timeout(3):
            await asyncio.gather(*db._export_tasks)
        result = db.export_status(key)
        assert result and result.state == "cancelled"
        db.remove(key)
        network.assert_not_called()
    finally:
        db._slots.release()
        await db.aclose()


@pytest.mark.parametrize("cancel", [False, True])
async def test_export_only_runs_approved_draft_and_locks_source(
    world: World, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, cancel: bool
) -> None:
    started, release = Event(), Event()
    folder = tmp_path / "export"
    folder.mkdir()

    def records():
        started.set()
        assert release.wait(10)
        for i in range(2005):
            yield (i,)

    connect = MagicMock()
    cursor = connect.return_value.cursor.return_value
    cursor.description = [("id",)]
    cursor.__iter__.return_value = records()
    monkeypatch.setattr(db_driver, "_connect", connect)
    async with running_studio(world) as studio, studio.client() as client:
        key = await _register(client)
        status = f"{SOURCES}/{key}/export"
        assert (await client.get(status)).json() is None
        data = {"source_id": key, "sql": SQL}
        ordinary = (await client.post(f"{API}/drafts", json=data)).raise_for_status().json()
        assert ordinary["input_sql"] == SQL and ordinary["sql"].endswith("LIMIT 1001")
        draft = (await client.post(f"{API}/export-drafts", json=data)).raise_for_status().json()
        assert "LIMIT" not in draft["sql"]
        target = {"source_id": key, "draft_id": draft["id"], "confirmed": True}
        assert (await client.post(f"{API}/execute", json=target)).status_code == 404
        body = {**target, "format": "csv", "folder": str(folder)}
        url = f"{API}/exports"
        for invalid in (
            {"confirmed": False},
            {"confirmed": "true"},
            {"folder": "relative"},
            {"format": "exe"},
            {"draft_id": ordinary["id"]},
            {"sql": SQL},
        ):
            assert (await client.post(url, json={**body, **invalid})).status_code in (409, 422)
        connect.assert_not_called()
        response = await client.post(url, json=body)
        assert response.status_code == 202
        job = response.json()
        open_url = f"{url}/{job['id']}/open"
        launch, reveal = Mock(), Mock()
        monkeypatch.setattr(path_open, "require_windows", Mock())
        monkeypatch.setattr(path_open.os, "startfile", launch, raising=False)
        monkeypatch.setattr(path_open, "open_path", reveal)
        try:
            assert await asyncio.to_thread(started.wait, 5)
            assert (await client.post(open_url, json={"app": "default"})).status_code == 409
            assert not launch.called
            assert not list(folder.glob("*.csv"))
            assert (await client.delete(f"{SOURCES}/{key}")).status_code == 409
            assert (await client.post(url, json=body)).status_code == 409
            assert (await client.get(status)).json()["state"] == "running"
            if cancel:
                stopped = await client.post(f"{url}/{job['id']}/cancel")
                assert stopped.json()["state"] == "cancelling"
        finally:
            release.set()
        async with asyncio.timeout(5):
            while True:
                result = (await client.get(status)).json()
                if result["state"] not in ("running", "cancelling"):
                    break
                await asyncio.sleep(0.01)
        cursor.execute.assert_called_with(draft["sql"])
        assert result["id"] == job["id"] and result["error"] is None
        if cancel:
            assert result["state"] == "cancelled" and result["path"] is None
            assert not list(folder.iterdir())
            assert (await client.post(open_url, json={"app": "default"})).status_code == 409
        else:
            assert result["state"] == "completed" and result["rows"] == 2005
            path = Path(result["path"])
            assert (await asyncio.to_thread(path.stat)).st_size == result["bytes"]
            for bad in ({"app": "default", "path": str(folder)}, {"app": "cmd"}):
                assert (await client.post(open_url, json=bad)).status_code == 422
            assert (await client.post(open_url, json={"app": "default"})).status_code == 204
            assert (await client.post(open_url, json={"app": "explorer"})).status_code == 204
            reveal.assert_called_once_with(path, "explorer", directory=False)
            await asyncio.to_thread(path.write_text, "changed")
            assert (await client.post(open_url, json={"app": "default"})).status_code == 409
            await asyncio.to_thread(path.unlink)
            assert (await client.post(open_url, json={"app": "default"})).status_code == 503
            launch.assert_called_once_with(path)
        assert (await client.post(url, json=body)).status_code == 409
        assert (await client.delete(f"{SOURCES}/{key}")).status_code == 204
        assert (await client.post(open_url, json={"app": "default"})).status_code == 404


async def test_edit_registered_source_without_exposing_or_redirecting_password(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    check = Mock()
    monkeypatch.setattr(db_driver, "test_connection", check)
    async with running_studio(world) as studio, studio.client() as client:
        sources = f"{API}/sources"
        created = (await client.post(sources, json=SOURCE)).raise_for_status().json()
        path = f"{sources}/{created['id']}"
        async with studio.client(login=False) as anonymous:
            assert (await anonymous.get(path)).status_code == 401
            assert (await anonymous.put(path, json=SOURCE)).status_code == 401
            assert (await anonymous.post(f"{path}/test", json=SOURCE)).status_code == 401
        details = await client.get(path)
        assert details.headers["cache-control"] == "no-store"
        assert details.json() == SETTINGS
        assert (await client.put(path, json=SETTINGS)).json() == created
        draft = await client.post(f"{API}/drafts", json={"source_id": created["id"], "sql": SQL})
        draft_path = f"{API}/drafts/{draft.json()['id']}"
        for change in ({"host": "elsewhere"}, {"port": 3307}, {"tls": False}, {"username": "x"}):
            edited = SETTINGS | change
            assert (await client.post(f"{path}/test", json=edited)).status_code == 422
            assert (await client.put(path, json=edited)).status_code == 422
        check.assert_not_called()
        assert (await client.get(draft_path)).is_success
        renamed = SETTINGS | {"name": "Reports"}
        assert (await client.post(f"{path}/test", json=renamed)).is_success
        assert check.call_args.args[0].password.get_secret_value() == PASSWORD
        assert (await client.get(path)).json() == SETTINGS
        updated = (await client.put(path, json=renamed)).raise_for_status().json()
        assert updated["id"] != created["id"] and updated["name"] == "Reports"
        assert (await client.get(draft_path)).status_code == 404
        assert (await client.put(path, json=SOURCE)).status_code == 404
        changed = SOURCE | {"host": "new.example", "password": "replacement"}
        result = await client.put(f"{sources}/{updated['id']}", json=changed)
        assert result.is_success and "replacement" not in result.text
        assert (await client.get(sources)).json() == [result.json()]
        new_path = f"{sources}/{result.json()['id']}"
        new_details = SETTINGS | {"host": "new.example"}
        assert (await client.post(f"{new_path}/test", json=new_details)).is_success
        assert check.call_args.args[0].password.get_secret_value() == "replacement"
        await client.post(sources, json=SOURCE | {"name": "Another"})
        conflict = await client.put(new_path, json=new_details | {"name": "another"})
        assert conflict.status_code == 409
        assert (await client.get(new_path)).json() == new_details
        cleared = (
            await client.put(new_path, json=new_details | {"password": ""})
        ).raise_for_status()
        cleared_path = f"{sources}/{cleared.json()['id']}"
        assert (await client.post(f"{cleared_path}/test", json=new_details)).is_success
        assert check.call_args.args[0].password.get_secret_value() == ""


async def test_authenticated_registration_confirmation_and_removal(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    execute = Mock(return_value=DbResult(columns=["id"], rows=[["42"]]))
    monkeypatch.setattr(db_driver, "execute_query", execute)
    monkeypatch.setattr(db_driver, "test_connection", Mock(side_effect=RuntimeError(str(SOURCE))))
    async with running_studio(world) as studio:
        async with studio.client(login=False) as client:
            for path in (SOURCES, "/api/settings/network"):
                assert (await client.get(path)).status_code == 401
            preview = {"source_id": "unknown", "table": "orders"}
            assert (await client.post(f"{API}/preview", json=preview)).status_code == 401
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
            assert PASSWORD not in (world.data_dir / "studio.json").read_text(encoding="utf-8")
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


@pytest.mark.parametrize("engine", ["mysql", "oracle"])
async def test_authenticated_metadata_requires_only_the_selected_source_and_filter(
    world: World, monkeypatch: pytest.MonkeyPatch, engine: str
) -> None:
    connect, execute = MagicMock(), Mock()
    monkeypatch.setattr(db_driver, "_connect", connect)
    monkeypatch.setattr(db_driver, "execute_query", execute)
    cursor = connect.return_value.cursor.return_value
    cursor.__iter__.return_value = [("HISTORY",)]
    cursor.fetchmany.side_effect = [
        [("HISTORY", "SERIAL_NO", "VARCHAR", "제품 번호")],
        [("SERIAL_NO", "VARCHAR", "NO" if engine == "mysql" else "N", "제품 번호", "이력")],
        [("PK", 1, "SERIAL_NO", "PRIMARY KEY" if engine == "mysql" else "P", "PK")],
        [("PK", 1, "SERIAL_NO", 0 if engine == "mysql" else "UNIQUE", None)],
    ]
    async with running_studio(world) as studio:
        async with studio.client(login=False) as client:
            for path in ("columns", "indexes"):
                assert (await client.post(f"{API}/{path}", json={})).status_code == 401
        async with studio.client() as client:
            added = await client.post(f"{API}/sources", json={**SOURCE, "engine": engine})
            target = {"source_id": added.raise_for_status().json()["id"]}
            for path, field in (("columns", "search"), ("indexes", "table")):
                endpoint = f"{API}/{path}"
                other = "table" if field == "search" else "search"
                for bad in (
                    {},
                    {field: "  "},
                    {field: "a" * (257 if field == "search" else 258)},
                    {field: "T", other: "X"},
                    {field: "T", "sql": SQL},
                    {field: "T", "host": "other"},
                ):
                    assert (await client.post(endpoint, json=target | bad)).status_code == 422
                unknown = {"source_id": "missing", field: "T"}
                assert (await client.post(endpoint, json=unknown)).status_code == 404
            connect.assert_not_called()
            matches = await client.post(f"{API}/columns", json=target | {"search": "SeR"})
            assert matches.raise_for_status().json()["columns"] == [
                {
                    "table": "HISTORY",
                    "column": "SERIAL_NO",
                    "type": "VARCHAR",
                    "comment": "제품 번호",
                }
            ]
            detail = target | {"table": "HISTORY"}
            schema = (await client.post(f"{API}/schema", json=detail)).raise_for_status().json()
            assert schema["table_comment"] == "이력" and schema["columns"][0]["nullable"] is False
            keys = (await client.post(f"{API}/indexes", json=detail)).raise_for_status().json()
            assert keys["primary_key"]["index_name"] == keys["indexes"][0]["name"] == "PK"
            assert keys["indexes"][0]["unique"] is True and not keys["truncated"]
    assert connect.call_count == 3
    execute.assert_not_called()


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


@pytest.mark.parametrize("legacy", [False, True])
async def test_saved_source_reuses_password_after_restart(
    world: World, monkeypatch: pytest.MonkeyPatch, credentials: dict[str, SecretStr], legacy: bool
) -> None:
    check = Mock()
    monkeypatch.setattr(db_driver, "test_connection", check)
    path = world.services.state.path
    async with running_studio(world) as studio, studio.client() as client:
        key = await _register(client)
        raw = path.read_text(encoding="utf-8")
        assert '"password"' not in raw and PASSWORD not in raw and "credential_status" not in raw
        check.assert_not_called()

    if legacy:
        data = json.loads(raw)
        data["db_profiles"] = data.pop("db_sources")
        path.write_text(json.dumps(data), encoding="utf-8")

    world.services.state = StateStore(path)
    async with running_studio(world) as studio, studio.client() as client:
        listing = await client.get(SOURCES)
        [saved] = listing.json()
        assert saved["id"] == key and saved["credential_status"] == "saved"
        assert PASSWORD not in listing.text
        route = f"{SOURCES}/{key}"
        assert (await client.post(f"{route}/test", json=SETTINGS)).is_success
        assert check.call_args.args[0].password == SecretStr(PASSWORD)
        replacement = "hidden_replacement"
        updated = await client.put(route, json={**SOURCE, "password": replacement})
        assert replacement not in updated.text
        assert replacement not in path.read_text(encoding="utf-8")
        new_key = updated.raise_for_status().json()["id"]
        assert new_key != key and list(credentials.values()) == [SecretStr(replacement)]
        assert (await client.get(route)).status_code == 404
        assert (await client.delete(f"{SOURCES}/{new_key}")).status_code == 204
        assert not credentials
        assert (await client.get(SOURCES)).json() == []


async def test_unavailable_credentials_keep_source_and_require_password_after_restart(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(DbCredentials, "save", Mock(side_effect=UnavailableError("offline")))
    monkeypatch.setattr(db_driver, "test_connection", Mock())
    async with running_studio(world) as studio, studio.client() as client:
        key = await _register(client)
        assert (await client.get(SOURCES)).json()[0]["credential_status"] == "session"
        route = f"{SOURCES}/{key}"
        assert (await client.post(f"{route}/test", json=SETTINGS)).is_success

    async with running_studio(world) as studio, studio.client() as client:
        assert (await client.get(SOURCES)).json()[0]["credential_status"] == "missing"
        assert (await client.put(route, json=SETTINGS)).status_code == 422
        restored = (await client.put(route, json=SOURCE)).raise_for_status().json()
        assert restored["credential_status"] == "session"


async def test_source_write_failure_keeps_previous_password_and_draft(
    world: World, monkeypatch: pytest.MonkeyPatch, credentials: dict[str, SecretStr]
) -> None:
    async with running_studio(world) as studio, studio.client() as client:
        key = await _register(client)
        route = f"{SOURCES}/{key}"
        original = (await client.get(SOURCES)).json()
        body = {"source_id": key, "sql": SQL}
        draft = (await client.post(f"{API}/drafts", json=body)).raise_for_status().json()
        assert (await client.put(route, json=SETTINGS)).json() == original[0]
        assert (await client.post(SOURCES, json={**SOURCE, "name": " sales "})).status_code == 409
        invalid = await client.put(route, json={**SOURCE, "password": PASSWORD * 500})
        assert invalid.status_code == 422 and PASSWORD not in invalid.text

        monkeypatch.setattr(world.services.state, "_write", Mock(side_effect=OSError()))
        assert (
            await client.put(route, json={**SOURCE, "password": "replacement"})
        ).status_code == 503
        assert (await client.delete(route)).status_code == 503
        assert (await client.get(SOURCES)).json() == original
        assert list(credentials.values()) == [SecretStr(PASSWORD)]
        assert (await client.get(f"{API}/drafts/{draft['id']}")).json() == draft


@pytest.mark.parametrize("change", ["edit", "delete"])
async def test_replaced_source_and_pending_draft_cannot_execute(
    world: World, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    execute = Mock()
    monkeypatch.setattr(db_driver, "execute_query", execute)
    async with running_studio(world) as studio, studio.client() as client:
        key = await _register(client)
        route = f"{SOURCES}/{key}"
        body = {"source_id": key, "sql": SQL}
        draft = (await client.post(f"{API}/drafts", json=body)).raise_for_status().json()
        if change == "delete":
            assert (await client.delete(route)).status_code == 204
        else:
            updated = await client.put(route, json={**SOURCE, "port": 3307})
            assert updated.raise_for_status().json()["id"] != key
        assert (await client.get(f"{API}/drafts/{draft['id']}")).status_code == 404
        target = {"source_id": key, "draft_id": draft["id"], "confirmed": True}
        assert (await client.post(f"{API}/execute", json=target)).status_code == 404
        execute.assert_not_called()


@pytest.mark.parametrize(
    ("operation", "change"),
    [
        ("draft", "edit"),
        ("draft", "delete"),
        ("preview", "delete"),
    ],
)
async def test_source_change_discards_inflight_results(
    world: World, monkeypatch: pytest.MonkeyPatch, operation: str, change: str
) -> None:
    started, release = Event(), Event()

    def pause(*args: object) -> str:
        started.set()
        assert release.wait(10)
        return SQL

    async with running_studio(world) as studio, studio.client() as client:
        key = await _register(client)
        route = f"{SOURCES}/{key}"
        monkeypatch.setattr(db_driver, "validate_sql", pause)
        if operation == "preview":
            monkeypatch.setattr(db_driver, "preview_sql", Mock(return_value=SQL))
            path, body = "preview", {"source_id": key, "table": "orders"}
        else:
            path, body = "drafts", {"source_id": key, "sql": SQL}
        pending = asyncio.create_task(client.post(f"{API}/{path}", json=body))
        try:
            assert await asyncio.to_thread(started.wait, 5)
            if change == "edit":
                changed = await client.put(route, json={**SETTINGS, "name": "Reports"})
            else:
                changed = await client.delete(route)
            changed.raise_for_status()
        finally:
            release.set()
        assert (await pending).status_code == 404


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


async def test_db_plan_can_suggest_export_review_but_cannot_execute(
    world: World, tool_ctx: ToolContext
) -> None:
    network = Mock()
    db = DbService(network, world.services.state)
    key = db.register(DbSourceInput.model_validate(SOURCE)).id
    tool = DbTool(db, world.services.workspace_files, Mock())
    tool_ctx.run_client_context["db_source_id"] = key
    with pytest.raises(ToolError, match="날짜 함수"):
        await tool.run(DbPlan(action="draft", sql="SELECT YEAR(dt) FROM orders"), tool_ctx)
    with pytest.raises(ToolError, match="LIMIT"):
        await tool.run(DbPlan(action="draft", sql=SQL + " OFFSET 2", export_format="csv"), tool_ctx)
    args = DbPlan(action="draft", sql=SQL, export_format="jsonl")
    result = json.loads(await tool.run(args, tool_ctx))
    assert set(result) == {"draft_id"}
    draft = db.get_draft(result["draft_id"])
    assert draft.export_format == "jsonl" and draft.input_sql == SQL
    assert draft.sql.endswith("LIMIT 1001")
    assert db.export_status(key) is None
    network.assert_not_called()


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
        DbPlan(action="schema", search="ord", sql=None),
        DbPlan(action="schema", export_format="csv"),
        DbPlan(action="schema", table=None, search="ord"),
        DbPlan(action="columns", terms=[" "]),
        DbPlan(action="columns", terms=["x" * 129]),
        DbPlan(action="columns", terms=["ID"], search="x"),
        DbPlan(action="columns", search="ord", offset=5),
        DbPlan(action="schema", terms=["x"]),
        DbPlan(action="draft", sql=SQL, offset=0),
        DbPlan(action="columns"),
        DbPlan(action="columns", search=""),
        DbPlan(action="columns", search=" \t "),
        DbPlan(action="columns", search="ord", table="orders"),
        DbPlan(action="columns", search="ord", table=None),
        DbPlan(action="columns", search="ord", sql=SQL),
        DbPlan(action="indexes"),
        DbPlan(action="indexes", table=" \t "),
        DbPlan(action="indexes", table="orders", search="ord"),
        DbPlan(action="indexes", table="orders", search=None),
        DbPlan(action="indexes", table="orders", sql=SQL),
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
        {"action": "draft", "sql": SQL, "export_format": "exe"},
        {"action": "draft", "sql": SQL, "export_format": "csv", "folder": "D:/"},
        {"action": "relations", "table": ""},
        {"action": "schema", "search": "x" * 257},
        {"action": "columns", "search": "x" * 257},
        {"action": "columns", "search": "ord", "source_id": key},
        {"action": "indexes", "table": ""},
        {"action": "indexes", "table": "x" * 258},
        {"action": "indexes", "table": "orders", "db_source_id": key},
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


async def test_column_and_index_budgets_keep_complete_items_on_pinned_source(
    world: World, monkeypatch: pytest.MonkeyPatch, tool_ctx: ToolContext
) -> None:
    source = DbSourceInput.model_validate(SOURCE)
    db = DbService(Mock(), world.services.state)
    tool_ctx.run_client_context["db_source_id"] = db.register(source).id
    tool_ctx.client_context["db_source_id"] = db.register(
        source.model_copy(update={"name": "Other"})
    ).id
    tool_ctx.run_client_context["db_markdown"] = ["must-not-read.md"]
    files = Mock()
    tool = DbTool(db, files, Mock())

    rows = [(f"T{i}" + "x" * 120, "y" * 120) for i in range(201)]
    names = Mock(side_effect=lambda *args, offset, terms: rows[offset : offset + 101])
    monkeypatch.setattr(db_driver, "inspect_column_names", names)
    offset = 0
    while True:
        page = await tool.run(
            DbPlan(action="columns", terms=["serial", "sn"], offset=offset), tool_ctx
        )
        assert len(page) <= 15000 and names.call_args.args[0] is source
        payload = json.loads(page)
        count = len(payload["column_names"])
        assert 0 < count <= 100
        assert payload["column_names"] == [
            {"table": t, "column": c} for t, c in rows[offset : offset + count]
        ]
        offset += count
        if not payload["truncated"]:
            assert payload["next_offset"] is None and offset == len(rows)
            break
        assert payload["next_offset"] == offset

    matches = [
        DbColumnMatch(table=f"table_{i}", column="SERIAL_%", type="varchar", comment='漢\\"' * 170)
        for i in range(60)
    ]
    column_metadata = DbColumns(engine="mysql", columns=matches)
    columns = Mock(return_value=column_metadata)
    monkeypatch.setattr(db_driver, "inspect_columns", columns)
    encoded = await tool.run(DbPlan(action="columns", search="IAL_%"), tool_ctx)
    found = DbColumns.model_validate_json(encoded)
    assert len(encoded) <= 15000 and found.truncated
    assert 0 < len(found.columns) < len(matches)
    assert found.columns == matches[: len(found.columns)]
    assert columns.call_args.args[0] is source
    assert columns.call_args.kwargs == {"search": "IAL_%"}
    assert "markdown" not in json.loads(encoded)

    # A table comment stays intact even when JSON escaping expands the column comments.
    connect = MagicMock()
    monkeypatch.setattr(db_driver, "_connect", connect)
    comment = '한글"\\' * 128
    connect.return_value.cursor.return_value.fetchmany.return_value = [
        (f"column_{n}", "varchar", "NO", comment, comment) for n in range(1000)
    ]
    encoded = await tool.run(DbPlan(action="schema", table="MANUFACTURE"), tool_ctx)
    schema = DbSchema.model_validate_json(encoded)
    assert len(encoded) <= 15000 and schema.truncated and schema.table_comment == comment
    assert 0 < len(schema.columns) < 1000 and all(c.comment == comment for c in schema.columns)

    pk = DbKey(name="pk", columns=["site_id", "serial_id"], index_name="physical_pk")
    overlong_columns = ["x" * 128] * 150
    uniques = [DbKey(name=f"unique_{i}", columns=["site_id", "external_id"]) for i in range(100)]
    ordered_columns = [
        DbIndexColumn(column="site_id", direction="ASC"),
        DbIndexColumn(column="checked_at", direction="DESC"),
    ]
    secondary = [
        DbIndex(name=f"index_{i}", unique=False, columns=ordered_columns) for i in range(200)
    ]
    index_metadata = DbIndexes(
        engine="mysql",
        table="MANUFACTURE",
        primary_key=pk,
        unique_keys=[DbKey(name="oversized_key", columns=overlong_columns), *uniques],
        indexes=[
            DbIndex(
                name="oversized_index",
                unique=True,
                columns=[DbIndexColumn(column=column) for column in overlong_columns],
            ),
            *secondary,
        ],
    )
    indexes = Mock(return_value=index_metadata)
    monkeypatch.setattr(db_driver, "inspect_indexes", indexes)
    plan = DbPlan(action="indexes", table="MANUFACTURE")
    encoded = await tool.run(plan, tool_ctx)
    found_indexes = DbIndexes.model_validate_json(encoded)
    assert len(encoded) <= 15000 and found_indexes.truncated
    assert found_indexes.primary_key == pk and found_indexes.unique_keys == uniques
    assert 0 < len(found_indexes.indexes) < len(secondary)
    assert found_indexes.indexes == secondary[: len(found_indexes.indexes)]
    assert indexes.call_args.args[0] is source
    assert indexes.call_args.kwargs == {"table": "MANUFACTURE"}

    indexes.return_value = index_metadata.model_copy(
        update={"primary_key": DbKey(name="pk", columns=overlong_columns)}
    )
    encoded = await tool.run(plan, tool_ctx)
    found_indexes = DbIndexes.model_validate_json(encoded)
    assert len(encoded) <= 15000 and found_indexes.truncated
    assert found_indexes.primary_key is None and found_indexes.unique_keys == uniques
    assert found_indexes.indexes == secondary[: len(found_indexes.indexes)]
    files.read_file.assert_not_called()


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
    required, optional = ("NO", "YES") if standalone else ("N", "Y")
    cursor.fetchmany.side_effect = [
        [("orders",)],
        [("order_items",)],
        [
            ("tenant", "int", required, None, "Order lines"),
            ("order_id", "int", required, "Order number", "Order lines"),
        ],
        [
            ("shop", "int", required, None, None),
            ("id", "int", optional, None, None),
        ],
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
        _model_server(
            world, reply=reply, steps=len(actions) + 1 if standalone else None
        ) as requests,
        running_studio(world, PROVIDERS) as studio,
        studio.client() as client,
    ):
        settings = SOURCE if standalone else {**SOURCE, "engine": "oracle", "port": 1521}
        key = await _register(client, settings)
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
            if standalone and request is requests[-1]:
                assert not request.get("tools")
            else:
                assert set(_wire_tools(request)) == {"db_plan"}
            assert "hidden" not in repr(request) and key not in repr(request)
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
        assert items["table_comment"] == "Order lines"
        assert items["columns"][1] == {
            "name": "order_id",
            "type": "int",
            "nullable": False,
            "comment": "Order number",
        }
        assert orders["columns"][1]["nullable"] is True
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


async def test_wire_prepares_serial_number_inspection_and_defect_history(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    question = "제품 시리얼 번호로 제조 검사 결과와 불량 이력을 조회하는 SQL을 작성해 줘."
    sql = (
        "SELECT i.SERIAL_NO, i.INSPECTION_RESULT, d.DEFECT_CODE "
        "FROM MFG_INSPECTIONS i LEFT JOIN DEFECT_HISTORY d "
        "ON d.PLANT_ID = i.PLANT_ID AND d.INSPECTION_ID = i.INSPECTION_ID "
        "WHERE i.SERIAL_NO = 'EXAMPLE-SERIAL'"
    )
    actions = [
        {"action": "columns", "search": "SERIAL"},
        {"action": "schema", "table": "MFG_INSPECTIONS"},
        {"action": "relations", "table": "MFG_INSPECTIONS"},
        {"action": "schema", "table": "DEFECT_HISTORY"},
        {"action": "indexes", "table": "MFG_INSPECTIONS"},
        {"action": "draft", "sql": sql},
    ]

    def reply(model: str, messages: list[dict[str, Any]]) -> Any:
        count = sum(message["role"] == "tool" for message in messages)
        if count < len(actions):
            return _call(model, "db_plan", actions[count])
        return _completion(model, {"content": "예시 시리얼 번호를 바꾼 뒤 초안을 확인하세요."})

    connect = MagicMock()
    monkeypatch.setattr(db_driver, "_connect", connect)
    cursor = connect.return_value.cursor.return_value
    cursor.fetchmany.side_effect = [
        [("MFG_INSPECTIONS", "SERIAL_NO", "varchar", "제품 시리얼 번호")],
        [
            ("PLANT_ID", "int", "NO", None, "제조 검사 결과"),
            ("INSPECTION_ID", "int", "NO", None, "제조 검사 결과"),
            ("SERIAL_NO", "varchar", "NO", "제품 시리얼 번호", "제조 검사 결과"),
            ("INSPECTION_RESULT", "varchar", "NO", "합격 여부", "제조 검사 결과"),
        ],
        [
            ("DEFECT_HISTORY", "PLANT_ID", "MFG_INSPECTIONS", "PLANT_ID", "FK_INSPECTION"),
            (
                "DEFECT_HISTORY",
                "INSPECTION_ID",
                "MFG_INSPECTIONS",
                "INSPECTION_ID",
                "FK_INSPECTION",
            ),
        ],
        [
            ("PLANT_ID", "int", "NO", None, "불량 이력"),
            ("INSPECTION_ID", "int", "NO", None, "불량 이력"),
            ("DEFECT_CODE", "varchar", "YES", "불량 분류", "불량 이력"),
        ],
    ]
    index_metadata = DbIndexes(
        engine="mysql",
        table="MFG_INSPECTIONS",
        primary_key=DbKey(
            name="PRIMARY", columns=["PLANT_ID", "INSPECTION_ID"], index_name="PRIMARY"
        ),
        indexes=[
            DbIndex(
                name="IX_SERIAL_INSPECTION",
                unique=False,
                columns=[
                    DbIndexColumn(column="SERIAL_NO", direction="ASC"),
                    DbIndexColumn(column="INSPECTION_ID", direction="DESC"),
                ],
            )
        ],
    )
    inspect_indexes = Mock(return_value=index_metadata)
    monkeypatch.setattr(db_driver, "inspect_indexes", inspect_indexes)
    execute = Mock(side_effect=AssertionError("model cannot execute"))
    monkeypatch.setattr(db_driver, "execute_query", execute)

    async with (
        _model_server(world, reply=reply) as requests,
        running_studio(world, PROVIDERS) as studio,
        studio.client() as client,
    ):
        source_id = (
            (await client.post(f"{API}/sources", json=SOURCE)).raise_for_status().json()["id"]
        )
        base = "/db-agent/_standalone/local/api/sessions"
        session_id = (await client.post(base)).raise_for_status().json()["id"]
        call = studio.stream(
            f"{base}/{session_id}/messages",
            {
                "content": question,
                "options": {"model": "selected-model"},
                "client_context": {"db_source_id": source_id},
            },
        )
        await asyncio.wait_for(call.start(), 10)
        assert call.events[-1]["type"] == "run_completed", call.text
        assert len(requests) == len(actions) + 1
        assert requests[0]["messages"][-1]["content"] == question
        assert all(set(_wire_tools(request)) == {"db_plan"} for request in requests)
        assert all(source_id not in repr(request) for request in requests)
        assert all("hidden" not in repr(request) for request in requests)
        reads = [c for c in cursor.execute.call_args_list if c.args[0].startswith("SELECT")]
        assert [c.args[1] for c in reads] == [
            ("SERIAL",),
            ("MFG_INSPECTIONS",),
            ("MFG_INSPECTIONS", "MFG_INSPECTIONS"),
            ("DEFECT_HISTORY",),
        ]
        assert inspect_indexes.call_args.args[0] is connect.call_args.args[0]
        assert inspect_indexes.call_args.kwargs == {"table": "MFG_INSPECTIONS"}
        results = [
            json.loads(event["content"])
            for event in call.events
            if event["type"] == "tool_call_completed"
        ]
        matches, inspections, relations, defects, indexes, draft_output = results
        assert matches["columns"] == [
            {
                "table": "MFG_INSPECTIONS",
                "column": "SERIAL_NO",
                "type": "varchar",
                "comment": "제품 시리얼 번호",
            }
        ]
        assert inspections["table_comment"] == "제조 검사 결과"
        assert defects["table_comment"] == "불량 이력"
        assert defects["columns"][-1] == {
            "name": "DEFECT_CODE",
            "type": "varchar",
            "nullable": True,
            "comment": "불량 분류",
        }
        assert relations["relations"] == [
            {
                "constraint_name": "FK_INSPECTION",
                "table": "DEFECT_HISTORY",
                "referenced_table": "MFG_INSPECTIONS",
                "columns": [
                    {"column": "PLANT_ID", "referenced_column": "PLANT_ID"},
                    {"column": "INSPECTION_ID", "referenced_column": "INSPECTION_ID"},
                ],
            }
        ]
        assert indexes == index_metadata.model_dump()
        draft_id = draft_output["draft_id"]
        draft = (await client.get(f"{API}/drafts/{draft_id}")).raise_for_status().json()
        assert draft == {
            "id": draft_id,
            "source_id": source_id,
            "sql": db_driver.validate_sql("mysql", sql),
            "input_sql": sql,
        }
        execute.assert_not_called()


async def test_connection_test_timeout_never_saves_a_source(
    world: World, monkeypatch: pytest.MonkeyPatch, credentials: dict[str, SecretStr]
) -> None:
    started, release = Event(), Event()

    def pause(*args: object) -> None:
        started.set()
        assert release.wait(5)

    monkeypatch.setattr(db_driver, "test_connection", pause)
    monkeypatch.setattr("ssd_studio.services.db._TEST_TIMEOUT", 0.5)
    async with running_studio(world) as studio, studio.client() as client:
        try:
            response = await client.post(f"{API}/test", json=SOURCE)
            assert started.is_set()
            assert response.status_code == 503
            assert response.json()["error"]["code"] == "db_test_timeout"
            assert studio.app.state.db_hub.has_active_work
        finally:
            release.set()
        async with asyncio.timeout(5):
            while studio.app.state.db_hub.has_active_work:  # noqa: ASYNC110
                await asyncio.sleep(0.01)
        assert not credentials
        assert (await client.get(f"{API}/sources")).json() == []


async def test_reordering_oracle_selections_preserves_drafts(world: World) -> None:
    oracle = SETTINGS | {"engine": "oracle"}
    scope = [{"owner": "SALES", "tables": ["ORDERS", "ITEMS"]}, {"owner": "LOG", "tables": None}]
    async with running_studio(world) as studio, studio.client() as client:
        repeated = [{"owner": "SALES", "tables": ["ORDERS", "ITEMS", "ORDERS"]}, scope[1]]
        key = await _register(client, oracle | {"password": PASSWORD, "oracle_scope": repeated})
        path = f"{SOURCES}/{key}"
        assert (await client.get(path)).json()["oracle_scope"] == scope
        body = {"source_id": key, "sql": "SELECT * FROM SALES.ORDERS"}
        draft = (await client.post(f"{API}/drafts", json=body)).raise_for_status().json()
        reordered = [scope[1], {"owner": "SALES", "tables": ["ITEMS", "ORDERS"]}]
        edit = oracle | {"oracle_scope": reordered}
        assert (await client.put(path, json=edit)).raise_for_status().json()["id"] == key
        assert (await client.get(path)).json()["oracle_scope"] == scope
        assert (await client.get(f"{API}/drafts/{draft['id']}")).is_success
        replaced = await client.put(path, json=edit | {"password": "changed"})
        assert replaced.raise_for_status().json()["id"] != key
        empty = await client.put(
            f"{SOURCES}/{replaced.json()['id']}", json=oracle | {"oracle_scope": []}
        )
        restored = await client.put(f"{SOURCES}/{empty.json()['id']}", json=oracle)
        assert restored.raise_for_status().json()["id"] != empty.json()["id"]


async def test_oracle_indexes_accept_full_owner_and_table_names(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner, name = "S" * 128, "T" * 128
    table = f"{owner}.{name}"
    source = SOURCE | {"engine": "oracle", "oracle_scope": [{"owner": owner, "tables": [name]}]}
    connect = MagicMock()
    monkeypatch.setattr(db_driver, "_connect", connect)
    cursor = connect.return_value.cursor.return_value
    cursor.__iter__.return_value = [(table,)]
    cursor.fetchmany.return_value = []
    async with running_studio(world) as studio, studio.client() as client:
        key = await _register(client, source)
        body = {"source_id": key, "table": table}
        result = await client.post(f"{API}/indexes", json=body)
        assert result.raise_for_status().json()["table"] == table
        assert DbPlan(action="indexes", table=table).table == table
        invalid = await client.post(f"{API}/indexes", json=body | {"table": table + "X"})
        assert invalid.status_code == 422
        connect.assert_called_once()


async def test_oracle_catalog_and_persistent_scope(
    world: World, monkeypatch: pytest.MonkeyPatch, credentials: dict[str, SecretStr]
) -> None:
    connect = MagicMock()
    monkeypatch.setattr(db_driver, "_connect", connect)
    cursor = connect.return_value.cursor.return_value
    oracle = SETTINGS | {"engine": "oracle", "tls": False, "port": 1621}
    scope = [{"owner": "SALES", "tables": ["ORDERS"]}, {"owner": "LOG", "tables": None}]
    async with running_studio(world) as studio, studio.client() as client:
        key = await _register(client, oracle | {"password": PASSWORD})
        body = {"source_id": key, "search": "sa", "table_search": "ORD%", "offset": 100}
        async with studio.client(login=False) as anonymous:
            assert (await anonymous.post(f"{API}/catalog", json=body)).status_code == 401
        connect.assert_not_called()
        cursor.fetchmany.return_value = [("SALES",)]
        result = await client.post(f"{API}/catalog", json=body)
        assert result.json() == {"names": ["SALES"], "truncated": False}
        assert result.headers["cache-control"] == "no-store"
        sql, params = cursor.execute.call_args.args
        assert "SYS.ALL_TABLES" in sql and "GROUP BY OWNER" in sql
        assert params == {"search": "sa", "table_search": "ORD%", "skip_rows": 100}
        cursor.fetchmany.return_value = [("ORDERS", 1)]
        page = await client.post(f"{API}/catalog", json={"source_id": key, "owner": "SALES"})
        assert page.json() == {"names": ["ORDERS"], "truncated": False, "own_schema": True}
        assert "NLSSORT(USER," in cursor.execute.call_args.args[0]
        cursor.fetchmany.return_value = [("ORDERS", 0)]
        page = await client.post(f"{API}/catalog", json={"source_id": key, "owner": "OTHER"})
        assert "own_schema" not in page.json()
        cursor.fetchmany.return_value = [("SALES",)]
        draft = (await client.post(f"{API}/drafts", json={"source_id": key, "sql": SQL})).json()
        path = f"{SOURCES}/{key}"
        edited = oracle | {"oracle_scope": scope}
        assert (await client.put(path, json=edited | {"port": 1521})).status_code == 422
        updated = (await client.put(path, json=edited)).raise_for_status().json()
        assert updated["oracle_scoped"] and updated["id"] != key
        assert (await client.get(f"{API}/drafts/{draft['id']}")).status_code == 404
        assert (await client.post(f"{API}/catalog", json=body)).status_code == 404
        assert list(credentials.values()) == [SecretStr(PASSWORD)]
        key = updated["id"]
        assert (await client.get(f"{SOURCES}/{key}")).json() == edited
        for sql, expected in [
            ("select * from sales.orders", 200),
            ("select * from sales.other", 422),
        ]:
            response = await client.post(f"{API}/drafts", json={"source_id": key, "sql": sql})
            assert response.status_code == expected
        assert (await client.post(f"{API}/schema", json={"source_id": key})).is_success
        sql, params = cursor.execute.call_args.args
        assert "WITH picked" in sql and "ORDERS" not in sql
        assert params == {"o0": "SALES", "t0_0": "ORDERS", "o1": "LOG"}
    saved = DbService(Mock(), StateStore(world.services.state.path))
    assert saved.source_settings(key).model_dump(mode="json") == edited


async def test_studio_ip_exclusion_reaches_oracle_on_next_test(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    proxy = "http://proxy.example:3128"
    source = SOURCE | {"engine": "oracle", "host": "192.0.2.4", "port": 1621, "oracle_sid": True}
    probe = MagicMock()
    probe.return_value.__aenter__.side_effect = ConnectionRefusedError(PASSWORD)
    monkeypatch.setattr(db_driver.oracledb, "connect_async", probe)
    async with running_studio(world) as studio, studio.client() as client:
        for bypass, route in [("", "HTTP 프록시"), (source["host"], "직접 연결")]:
            saved = await client.put(
                "/api/settings/network",
                json={"proxy_mode": "manual", "proxy_url": proxy, "no_proxy": bypass},
            )
            saved.raise_for_status()
            response = await client.post(f"{API}/test", json=source)
            assert response.status_code == 503
            message = response.json()["error"]["message"]
            assert route in message and "거부" in message
            assert source["host"] not in message and PASSWORD not in message
            params = probe.call_args.kwargs
            assert params["host"] == source["host"] and params["port"] == 1621
            assert params["https_proxy"] == (None if bypass else "proxy.example")
            assert params["https_proxy_port"] == (None if bypass else 3128)
        assert probe.call_count == 2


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
    resolve = network.db_network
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
        key = await _register(client)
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
            url = f"{API}/execute/{draft['id']}/cancel"
            assert (await client.post(url, json={"source_id": key})).status_code == 204
            assert (await client.delete(f"{API}/sources/{key}")).status_code == 409
            edited = await client.put(f"{SOURCES}/{key}", json={**SOURCE, "port": 3307})
            assert edited.status_code == 409
        finally:
            release.set()
        async with asyncio.timeout(5):
            while studio.app.state.db_hub.has_active_work:  # noqa: ASYNC110 - public busy flag
                await asyncio.sleep(0.01)
        assert (await client.post(url, json={"source_id": key})).status_code == 404
        assert (await client.delete(f"{API}/sources/{key}")).status_code == 204
        assert await _register(client) != key


def test_system_environment_bypass_and_ca(monkeypatch: pytest.MonkeyPatch) -> None:
    import certifi
    from agent_network import NetworkSettings

    source = DbSourceInput.model_validate(SOURCE)
    monkeypatch.setattr("agent_network.system._windows_proxies", lambda: {})
    monkeypatch.delenv("https_proxy", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)
    monkeypatch.setenv("HTTPS_PROXY", "http://example-proxy:3128")
    monkeypatch.setenv("NO_PROXY", "hidden.example:3306")
    assert network.db_network(source).proxy is None
    monkeypatch.setenv("NO_PROXY", "other.example")
    assert network.db_network(source).proxy == "http://example-proxy:3128"
    context = Mock()
    monkeypatch.setattr(ssl, "create_default_context", Mock(return_value=context))
    pem = Path(certifi.where())
    monkeypatch.setattr(network, "settings", lambda: NetworkSettings(ca_bundle=pem))
    assert network.db_network(source).ssl_context is context
    context.load_default_certs.assert_called_once()
    context.load_verify_locations.assert_called_once_with(cafile=pem)


async def test_db_tab_recovery_is_opt_in_and_bound_to_source_revision(world: World) -> None:
    tabs = {"sql": [SQL, "select :id from orders"], "selected": 1}
    async with running_studio(world) as studio, studio.client() as client:
        key = await _register(client)
        url = f"{SOURCES}/{key}/tabs"
        assert "tabs" not in (await client.get(SOURCES)).json()[0]
        enable = {"tabs": tabs, "generation": None}
        for invalid in [dict(tabs, selected=2), dict(tabs, sql=[""] * 9), dict(tabs, values={})]:
            assert (await client.put(url, json={**enable, "tabs": invalid})).status_code == 422
        generation = (await client.put(url, json=enable)).raise_for_status().json()["generation"]
        assert generation == 1
    async with running_studio(world) as studio, studio.client() as client:
        saved = (await client.get(SOURCES)).json()[0]
        assert saved["tabs"] == tabs and saved["credential_status"] == "saved"
        assert saved["tab_generation"] == generation
        assert (await client.put(f"{SOURCES}/{key}", json=SOURCE)).json() == saved
        edit = {"tabs": tabs, "generation": generation}
        updated = (await client.put(url, json=edit)).json()["generation"]
        assert updated == generation + 1
        assert (await client.put(url, json=edit)).status_code == 409
        assert (await client.put(url, json=enable)).status_code == 409
        edit["generation"] = updated
        disable = {"tabs": None, "generation": updated}
        disabled = (await client.put(url, json=disable)).json()["generation"]
        assert disabled == updated + 1
        assert (await client.put(url, json=edit)).status_code == 409
        assert (await client.put(url, json=enable)).status_code == 409
        cleared = (await client.get(SOURCES)).json()[0]
        assert "tabs" not in cleared and cleared["tab_generation"] == disabled
        resume = {**enable, "generation": disabled}
        assert (await client.put(url, json=resume)).json()["generation"] == disabled + 1
        assert (await client.put(url, json=disable)).status_code == 409
        assert (await client.put(url, json=edit)).status_code == 409
        (await client.put(f"{SOURCES}/{key}", json={**SOURCE, "port": 3307})).raise_for_status()
        assert "tabs" not in (await client.get(SOURCES)).json()[0]
        assert (await client.put(url, json=enable)).status_code == 404


@pytest.mark.parametrize("engine", ["mysql", "oracle"])
async def test_cancel_only_matching_execution_and_wait_for_cleanup(
    world: World, monkeypatch: pytest.MonkeyPatch, engine: str
) -> None:
    started, interrupted, release = Event(), Event(), Event()
    connection = MagicMock()
    cursor = connection.cursor.return_value
    cursor.fetchmany.return_value = [("ORDERS", "ID"), ("ORDERS", "QTY")]

    def run(sql: str, *args: object) -> None:
        if sql.startswith("SELECT id"):
            started.set()
            assert interrupted.wait(5)
            raise RuntimeError("private failure")

    connection.cancel.side_effect = interrupted.set
    connection._sock.shutdown.side_effect = lambda how: interrupted.set()
    connection.close.side_effect = lambda: release.wait(5)
    cursor.execute.side_effect = run
    monkeypatch.setattr(db_driver, "_connect", Mock(return_value=connection))
    async with running_studio(world) as studio, studio.client() as client:
        key = await _register(client, {**SOURCE, "engine": engine})
        draft = (await client.post(f"{API}/drafts", json={"source_id": key, "sql": SQL})).json()
        url = f"{API}/execute/{draft['id']}/cancel"
        target = {"source_id": key}
        query = asyncio.create_task(
            client.post(
                f"{API}/execute", json={**target, "draft_id": draft["id"], "confirmed": True}
            )
        )
        try:
            assert await asyncio.to_thread(started.wait, 5)
            assert (await client.post(url, json={"source_id": "wrong"})).status_code == 404
            assert not interrupted.is_set()
            assert (await client.post(url, json=target)).status_code == 204
            assert interrupted.is_set() and not query.done()
            assert (await client.delete(f"{SOURCES}/{key}")).status_code == 409
        finally:
            release.set()
        result = await query
        assert result.status_code == 409 and "db_query_cancelled" in result.text
        assert "private failure" not in result.text
        assert (await client.post(url, json=target)).status_code == 404
        connection.close.assert_called_once()


async def test_cancel_before_execute_blocks_only_the_matching_draft(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    execute = Mock()
    monkeypatch.setattr(db_driver, "execute_query", execute)
    async with running_studio(world) as studio, studio.client() as client:
        key = await _register(client)
        draft = (await client.post(f"{API}/drafts", json={"source_id": key, "sql": SQL})).json()
        url = f"{API}/execute/{draft['id']}/cancel"
        assert (await client.post(url, json={"source_id": "wrong"})).status_code == 404
        assert (await client.get(f"{API}/drafts/{draft['id']}")).is_success
        assert (await client.post(url, json={"source_id": key})).status_code == 204
        body = {"source_id": key, "draft_id": draft["id"], "confirmed": True}
        result = await client.post(f"{API}/execute", json=body)
        assert result.status_code == 409 and "db_query_cancelled" in result.text
        execute.assert_not_called()


async def test_cancel_queued_query_never_opens_connection(world: World) -> None:
    network = Mock()
    db = DbService(network, world.services.state)
    key = db.register(DbSourceInput.model_validate(SOURCE)).id
    draft = await db.draft(key, SQL)
    db._slots = asyncio.Semaphore(0)
    task = asyncio.create_task(db.execute(key, draft.id, confirmed=True))
    await asyncio.sleep(0)
    await db.cancel_query(key, draft.id)
    with pytest.raises(ConflictError) as error:
        await asyncio.wait_for(task, 2)
    assert error.value.code == "db_query_cancelled"
    assert not db.has_active_work
    network.assert_not_called()
