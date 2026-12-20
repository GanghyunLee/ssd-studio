"""Local model delegation through the authenticated SSD Studio mount and a loopback LLM."""

from __future__ import annotations

import asyncio
import json
import socket
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from threading import Event
from typing import Any

import pytest
import uvicorn
import wasmtime
from fastapi import FastAPI, Response

from ssd_studio.agent import qa
from ssd_studio.services.projects import workspace_id_for

from .conftest import World, running_studio
from .test_hub import new_session

PROVIDERS = "providers:\n  - {id: local, kind: local, config: local.yaml}\n"
PARSER = """
(module
  (memory (export "memory") 1)
  (func (export "alloc") (param i32) (result i32) (i32.const 1024))
  (func (export "parse") (param $pointer i32) (param $length i32) (result i32)
    (if (result i32) (i32.lt_u (local.get $length) (i32.const 3))
      (then (i32.const -999))
      (else
        (i32.sub (i32.load16_u offset=1 (local.get $pointer)) (i32.const 273))))))
"""


def _fixtures(world: World, *, expected_hot: int = 127) -> tuple[Path, Path]:
    root = Path(world.workspace_path)
    module = root / "smart_temperature.wasm"
    module.write_bytes(wasmtime.wat2wasm(PARSER))
    manifest = root / "smart_fixtures.json"
    manifest.write_text(
        json.dumps(
            {
                "module": module.name,
                "cases": [
                    {"name": "truncated log", "input_hex": "ff90", "expected": -999},
                    {"name": "zero kelvin", "input_hex": "ff0000", "expected": -273},
                    {"name": "400 kelvin", "input_hex": "ff9001", "expected": expected_hot},
                ],
            }
        ),
        encoding="utf-8",
    )
    return module, manifest


def _completion(model: str, delta: dict[str, Any], finish: str = "stop") -> Response:
    event = {
        "id": "chatcmpl-fixture",
        "object": "chat.completion.chunk",
        "created": 0,
        "model": model,
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
    }
    return Response(
        f"data: {json.dumps(event)}\n\ndata: [DONE]\n\n", media_type="text/event-stream"
    )


def _call(model: str, name: str, arguments: dict[str, Any]) -> Response:
    call = {
        "index": 0,
        "id": f"{name}-call",
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(arguments)},
    }
    return _completion(model, {"tool_calls": [call]}, "tool_calls")


@asynccontextmanager
async def _model_server(
    world: World, *, child_error: bool = False, target_override: dict[str, str] | None = None
) -> AsyncIterator[list[dict[str, Any]]]:
    app = FastAPI()
    calls: list[dict[str, Any]] = []

    @app.get("/v1/models")
    async def list_models() -> dict[str, Any]:
        return {"data": [{"id": "default-model"}, {"id": "selected-model"}]}

    @app.post("/v1/chat/completions")
    async def chat(body: dict[str, Any]) -> Response:
        calls.append(body)
        model, messages = body["model"], body["messages"]
        assert model == "selected-model"
        child = messages[0]["content"].startswith("You are the SSD Studio QA agent.")
        last = messages[-1]
        if last["role"] == "tool":
            return _completion(
                model, {"content": "Independent QA summary" if child else "Parent resumed"}
            )
        if child:
            if child_error:
                return Response(status_code=500)
            return _call(model, "qa_run_fixture", {"manifest": "smart_fixtures.json"})
        return _call(
            model,
            "delegate_task",
            {
                "instruction": "Verify SMART parser fixture boundary cases.",
                "references": ["smart_fixtures.json"],
                **(target_override or {}),
            },
        )

    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        world.data_dir.mkdir(parents=True, exist_ok=True)
        (world.data_dir / "local.yaml").write_text(
            f"""default_model: default-model
providers:
  fixture:
    server_type: openai
    base_url: http://127.0.0.1:{port}/v1
    max_retries: 0
    models:
      - {{id: default-model, context_window: 16384}}
      - {{id: selected-model, context_window: 16384}}
""",
            encoding="utf-8",
        )
        server = uvicorn.Server(uvicorn.Config(app, log_level="error", lifespan="off", ws="none"))
        task = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            async with asyncio.timeout(10):
                while not server.started:
                    if task.done():
                        await task
                        raise RuntimeError("Fixture model server did not start.")
                    await asyncio.sleep(0.01)
            yield calls
        finally:
            server.should_exit = True
            await asyncio.wait_for(task, 10)


def _delegation_result(events: list[dict[str, Any]]) -> dict[str, Any]:
    (event,) = [
        event
        for event in events
        if event["type"] == "tool_call_completed" and event["tool_name"] == "delegate_task"
    ]
    return json.loads(event["content"])


def _user_message() -> dict[str, Any]:
    return {"content": "PARENT_PRIVATE_CONTEXT", "options": {"model": "selected-model"}}


@pytest.mark.parametrize(
    "target_override",
    [
        {"provider": "claude", "model": "claude-sonnet"},
        {"provider": "codex", "model": "gpt-5-codex"},
        {"model": "default-model"},
    ],
)
async def test_local_parent_cannot_override_child_target(
    world: World, target_override: dict[str, str]
) -> None:
    async with (
        _model_server(world, target_override=target_override) as requests,
        running_studio(world, PROVIDERS) as studio,
        studio.client() as client,
    ):
        base = f"/agent/{world.workspace_id}/local"
        parent = await new_session(client, base)
        stream = studio.stream(f"{base}/api/sessions/{parent}/messages", _user_message())
        await asyncio.wait_for(stream.start(), 15)

        assert stream.events[-1]["type"] == "run_completed", stream.text
        (refused,) = [e for e in stream.events if e["type"] == "tool_call_completed"]
        assert refused["tool_name"] == "delegate_task" and refused["is_error"]
        assert "invalid arguments" in refused["content"]
        assert all(f"{field}:" in refused["content"] for field in target_override)
        assert len(requests) == 2
        assert requests[-1]["messages"][-1]["content"] == refused["content"]
        sessions = (await client.get(f"{base}/api/sessions")).json()["sessions"]
        assert [session["id"] for session in sessions] == [parent]


def test_fixture_runtime_refuses_imports_and_bounds_guest_execution(world: World) -> None:
    module, manifest = _fixtures(world)
    root = qa.WorkspaceRoot(world.workspace_path)
    with_import = PARSER.replace("(module", '(module (import "host" "log" (func))', 1)
    module.write_bytes(wasmtime.wat2wasm(with_import))
    refused = qa._run_fixture(root, manifest.name, Event())
    assert refused.status == "unverifiable"
    assert refused.detail == "Fixture modules must have no imports."

    loops = PARSER.replace("(if (result i32)", "(loop $spin (br $spin)) (if (result i32)", 1)
    module.write_bytes(wasmtime.wat2wasm(loops))
    bounded = qa._run_fixture(root, manifest.name, Event())
    assert bounded.status == "unverifiable"
    assert all("OUT_OF_FUEL" in (check.detail or "") for check in bounded.checks)
    assert len(bounded.checks) == 3


@pytest.mark.parametrize(
    ("expected_hot", "child_error", "status"),
    [(127, False, "passed"), (128, False, "failed"), (127, True, "unverifiable")],
)
async def test_delegation_round_trip(
    world: World, tmp_path: Path, expected_hot: int, child_error: bool, status: str
) -> None:
    module, manifest = _fixtures(world, expected_hot=expected_hot)
    originals = (module.read_bytes(), manifest.read_bytes())
    other_root = tmp_path / "other"
    other_root.mkdir()
    other = world.services.projects.register(str(other_root))
    async with (
        _model_server(world, child_error=child_error) as requests,
        running_studio(world, PROVIDERS) as studio,
        studio.client() as client,
    ):
        base = f"/agent/{world.workspace_id}/local"
        parent = await new_session(client, base)
        stream = studio.stream(f"{base}/api/sessions/{parent}/messages", _user_message())
        await asyncio.wait_for(stream.start(), 15)
        assert stream.status == 200, stream.text
        assert stream.events[-1]["type"] == "run_completed", stream.text
        result = _delegation_result(stream.events)
        assert result["status"] == status
        assert json.loads(requests[-1]["messages"][-1]["content"]) == result
        assert "PARENT_PRIVATE_CONTEXT" not in json.dumps(requests[1]["messages"])
        assert any(
            "smart_fixtures.json" in message["content"]
            for message in requests[1]["messages"]
            if message["role"] == "user"
        )
        child_tools = {item["function"]["name"] for item in requests[1]["tools"]}
        assert child_tools == {"qa_run_fixture", "fs_read", "fs_list", "fs_glob", "fs_grep"}

        child_path = f"/api/sessions/{result['child_session_id']}"
        response = await client.get(base + child_path)
        assert response.status_code == 200, response.text
        child = response.json()
        assert child["delegation"] == {
            "parent_session_id": parent,
            "parent_run_id": stream.events[0]["run_id"],
            "parent_call_id": "delegate_task-call",
            "child_run_id": result["child_run_id"],
        }
        other_base = f"/agent/{workspace_id_for(other.path)}/local"
        assert (await client.get(other_base + child_path)).status_code == 404
        refused = studio.stream(base + child_path + "/messages", _user_message())
        await asyncio.wait_for(refused.start(), 10)
        assert refused.status == 501
        assert (module.read_bytes(), manifest.read_bytes()) == originals

        if child_error:
            assert result["run_status"] == "failed" and result["evidence"] == []
            assert result["error"]
        else:
            assert result["model_summary"] == child["messages"][-1]["content"]
            (evidence,) = result["evidence"]
            assert evidence["reproduce"]["manifest"] == manifest.name
            assert evidence["reproduce"]["module"] == module.name
            assert [(c["expected"], c["actual"]) for c in evidence["checks"]] == [
                (-999, -999),
                (-273, -273),
                (expected_hot, 127),
            ]
            assert json.loads(child["messages"][-2]["content"]) == evidence
            if status == "passed":
                retry = studio.stream(f"{base}/api/sessions/{parent}/messages", _user_message())
                await asyncio.wait_for(retry.start(), 15)
                retried = _delegation_result(retry.events)
                assert retried["status"] == "passed"
                assert retried["child_session_id"] != result["child_session_id"]
                assert retried["evidence"] == result["evidence"]


async def test_cancelling_parent_joins_fixture_work_and_persists_link(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fixtures(world)
    started, finished = asyncio.Event(), asyncio.Event()
    loop = asyncio.get_running_loop()
    run_fixture = qa._run_fixture

    def wait_for_cancel(
        root: qa.WorkspaceRoot, manifest: str, stop: Event
    ) -> qa.VerificationEvidence:
        loop.call_soon_threadsafe(started.set)
        assert stop.wait(10)
        try:
            return run_fixture(root, manifest, stop)
        finally:
            loop.call_soon_threadsafe(finished.set)

    monkeypatch.setattr(qa, "_run_fixture", wait_for_cancel)
    async with (
        _model_server(world) as requests,
        running_studio(world, PROVIDERS) as studio,
        studio.client() as client,
    ):
        base = f"/agent/{world.workspace_id}/local"
        session = await new_session(client, base)
        parent_path = f"{base}/api/sessions/{session}"
        stream = studio.stream(parent_path + "/messages", _user_message())
        task = stream.start()
        await asyncio.wait_for(started.wait(), 10)
        assert not task.done()
        assert len(requests) == 2

        response = await client.post(parent_path + "/cancel")
        assert response.json() == {"cancelled": True}
        assert finished.is_set()
        await asyncio.wait_for(task, 10)
        assert stream.events[-1]["type"] == "run_cancelled"
        assert len(requests) == 2
        result = _delegation_result(stream.events)
        assert result["run_status"] == "cancelled"
        parent = (await client.get(parent_path)).json()
        assert json.loads(parent["messages"][-1]["content"]) == result
        child_path = f"{base}/api/sessions/{result['child_session_id']}"
        assert (await client.get(child_path)).json()["delegation"]["parent_session_id"] == session
        assert (await client.post(child_path + "/cancel")).json() == {"cancelled": False}
        assert world.exec.calls == []
