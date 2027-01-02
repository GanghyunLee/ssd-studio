"""Local chat and delegation through Studio, a local HTTP server and Claude's host MCP bridge."""

from __future__ import annotations

import asyncio
import json
import socket
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from threading import Event
from typing import Any, Literal, cast

import agent_claude
import httpx
import pytest
import uvicorn
import wasmtime
from agent_claude import (
    AccountStatus,
    ClaudeCodeRuntime,
    ClaudeRuntimeConfig,
    CliStatus,
    CliVerifier,
)
from claude_agent_sdk import AssistantMessage as SdkAssistantMessage
from claude_agent_sdk import (
    ClaudeAgentOptions,
    McpSdkServerConfig,
    Message,
    ResultMessage,
    StreamEvent,
    ToolResultBlock,
    ToolUseBlock,
)
from claude_agent_sdk import UserMessage as SdkUserMessage
from claude_agent_sdk._internal.sdk_mcp_bridge import SdkMcpBridge
from fastapi import FastAPI, Response

from ssd_studio.agent import qa
from ssd_studio.services.projects import workspace_id_for

from .conftest import StreamingCall, World, running_studio
from .test_hub import new_session

PROVIDERS = "providers:\n  - {id: local, kind: local, label: Lab Analyzer, config: local.yaml}\n"
CLAUDE_PROVIDERS = PROVIDERS + "  - {id: claude, kind: claude}\n"
OTHER_PROVIDERS = (
    "  - {id: gateway, kind: openai, base_url: 'http://127.0.0.1:1/v1', "
    "model: frontier, no_api_key: true}\n"
    "  - {id: disabled, kind: local, enabled: false, config: local.yaml}\n"
    "  - {id: invalid, kind: local, config: missing.yaml}\n"
)
CLAUDE_DELEGATE_TOOL = "mcp__host__delegate_task"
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


@pytest.fixture(autouse=True)
def isolate_user_configuration(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.delenv("CODEX_HOME", raising=False)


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


def _tool_call(
    name: str, arguments: dict[str, Any], *, index: int = 0, call_id: str | None = None
) -> dict[str, Any]:
    return {
        "index": index,
        "id": call_id or f"{name}-call",
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(arguments)},
    }


def _call(model: str, name: str, arguments: dict[str, Any]) -> Response:
    return _completion(model, {"tool_calls": [_tool_call(name, arguments)]}, "tool_calls")


def _wire_tools(request: dict[str, Any]) -> dict[str, Any]:
    return {item["function"]["name"]: item["function"] for item in request["tools"]}


@asynccontextmanager
async def _model_server(
    world: World,
    *,
    model_id: str = "selected-model",
    default_model: str = "default-model",
    config_name: str = "local.yaml",
    steps: int | None = None,
    context_window: int = 16384,
    child_error: bool = False,
    target_override: dict[str, str] | None = None,
    reply: Callable[[str, list[dict[str, Any]]], Response] | None = None,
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
        assert model == model_id
        if reply is not None:
            return reply(model, messages)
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
        (world.data_dir / config_name).write_text(
            (f"steps: {steps}\n" if steps is not None else "")
            + f"""default_model: {default_model}
providers:
  fixture:
    server_type: openai
    base_url: http://127.0.0.1:{port}/v1
    max_retries: 0
    models:
      - {{id: default-model, context_window: {context_window}}}
      - {{id: selected-model, context_window: {context_window}}}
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


@pytest.mark.parametrize("partial_failure", [False, True])
async def test_local_parallel_tasks_use_the_selected_model_and_read_only_files(
    world: World,
    partial_failure: bool,
) -> None:
    tasks = ["Inspect parser", "Plan UI tests"]
    if partial_failure:
        tasks.extend(f"Review module {i}" for i in range(6))

    def reply(model: str, messages: list[dict[str, Any]]) -> Response:
        last = messages[-1]
        if last["content"] in tasks:
            if partial_failure and last["content"] == tasks[1]:
                return Response(status_code=500)
            return _completion(model, {"content": last["content"] + " result"})
        if last["role"] == "user":
            return _call(model, "ToolSearch", {"query": "select:delegate_parallel"})
        if last.get("tool_call_id") == "ToolSearch-call":
            return _call(model, "delegate_parallel", {"tasks": tasks})
        return _completion(model, {"content": "Done"})

    async with (
        _model_server(
            world, reply=reply, context_window=65536 if partial_failure else 16384
        ) as requests,
        running_studio(world, PROVIDERS) as studio,
        studio.client() as client,
    ):
        base = f"/agent/{world.workspace_id}/local"
        path = f"{base}/api/sessions/{await new_session(client, base)}"
        body = _user_message("local", "Inspect parser and plan UI tests")
        if not partial_failure:
            body["client_context"]["max_subagents"] = 1
        stream = studio.stream(path + "/messages", body)
        await asyncio.wait_for(stream.start(), 15)
        assert stream.events[-1]["type"] == "run_completed", stream.text
        assert "delegate_parallel" in _wire_tools(requests[1])
        active: set[str] = set()
        peak = 0
        for event in stream.events:
            if event["type"] != "subagent_updated":
                continue
            child_state = event["subagent"]
            if child_state["status"] == "running":
                active.add(child_state["id"])
                peak = max(peak, len(active))
            else:
                active.discard(child_state["id"])
        assert not active and peak == (3 if partial_failure else 1)
        children = requests[2:-1]
        assert len(children) == len(tasks), stream.text
        for child in children:
            assert child["model"] == "selected-model"
            assert set(_wire_tools(child)) == {"fs_read", "fs_list", "fs_glob", "fs_grep"}
        results = json.loads(requests[-1]["messages"][-1]["content"])
        for i, (result, task) in enumerate(zip(results, tasks, strict=True)):
            if partial_failure and i == 1:
                assert result["run_status"] == "failed"
            else:
                assert result["model_summary"] == task + " result"
        saved = (await client.get(path)).json()["subagents"]
        assert len(saved) == len(tasks)
        assert {s["id"]: s["instruction"] for s in saved} == {
            result["child_session_id"]: task for result, task in zip(results, tasks, strict=True)
        }
        assert all(s["model"] == "selected-model" for s in saved)


@pytest.mark.parametrize("mode", ["parallel", "chain", "chain_failure", "review"])
async def test_local_team_role_handoffs_and_transcripts(world: World, mode: str) -> None:
    sequential = mode != "parallel"
    name = "delegate_chain" if sequential else "delegate_parallel"
    steps = [
        {"agent": "scout", "task": "Find parser"},
        {"agent": "planner", "task": "Plan tests" + (" from {previous}" if sequential else "")},
        {"agent": "reviewer", "task": "Check risks" + (" in {previous}" if sequential else "")},
    ]

    if mode == "review":
        steps = [{"agent": "reviewer", "task": "Review changes"}]

    def reply(model: str, messages: list[dict[str, Any]]) -> Response:
        last = messages[-1]
        if last["content"] == "@team Team request":
            return _call(model, "ToolSearch", {"query": f"select:{name}"})
        if last["content"] == "Ordinary follow-up":
            return _call(model, "ToolSearch", {"query": "select:delegate_task,delegate_chain"})
        if last.get("tool_call_id") == "ToolSearch-call":
            return _call(model, name, {"chain" if sequential else "tasks": steps})
        if last["role"] == "user":
            role = last["content"].split()[0]
            if role == "planner" and mode == "chain_failure":
                return Response(status_code=500)
            return _completion(model, {"content": f"{role} report"})
        return _completion(model, {"content": "Done"})

    async with (
        _model_server(world, reply=reply, context_window=65536) as requests,
        running_studio(world, PROVIDERS) as studio,
        studio.client() as client,
    ):
        base = f"/dev-agent/{world.workspace_id}/local"
        path = f"{base}/api/sessions/{await new_session(client, base)}"
        body = _user_message("local")
        body["content"] = "@team Team request"
        body["client_context"] = {"agent_team": True}
        stream = studio.stream(path + "/messages", body)
        await asyncio.wait_for(stream.start(), 15)
        assert stream.events[-1]["type"] == "run_completed", stream.text
        assert name in _wire_tools(requests[1])
        assert "delegate_task" in _wire_tools(requests[0])
        assert "Agent team for this request only" in requests[0]["messages"][0]["content"]
        results = json.loads(requests[-1]["messages"][-1]["content"])
        expected = steps[:2] if mode == "chain_failure" else steps
        assert len(results) == len(requests) - 3 == len(expected)
        for child in requests[2:-1]:
            assert child["model"] == "selected-model"
            assert set(_wire_tools(child)) == {"fs_read", "fs_list", "fs_glob", "fs_grep"}
        saved = {a["id"]: a for a in (await client.get(path)).json()["subagents"]}
        for i, result in enumerate(results):
            agent = saved[result["child_session_id"]]
            role = steps[i]["agent"]
            previous = steps[i - 1]["agent"] + " report" if i else ""
            task = steps[i]["task"].replace("{previous}", previous)
            assert agent["instruction"].startswith(f"{role} · {task}\n")
            if mode == "chain_failure" and i == 1:
                assert agent["status"] == result["run_status"] == "failed"
            else:
                assert result["model_summary"] == f"{role} report"

        if mode == "review":
            previous_count = len(requests)
            follow_up = studio.stream(
                path + "/messages", {"content": "Ordinary follow-up", "options": body["options"]}
            )
            await asyncio.wait_for(follow_up.start(), 15)
            assert follow_up.events[-1]["type"] == "run_completed", follow_up.text
            ordinary = requests[previous_count:]
            for request in ordinary:
                assert (
                    not {"delegate_task", "delegate_parallel", "delegate_chain"}
                    & _wire_tools(request).keys()
                )
            assert "Agent team for this request only" not in ordinary[0]["messages"][0]["content"]
            assert json.loads(ordinary[1]["messages"][-1]["content"]) == {"tools": []}
            rejected = [
                event
                for event in follow_up.events
                if event["type"] == "tool_call_completed" and event["tool_name"] == name
            ]
            assert len(rejected) == 1 and rejected[0]["is_error"]
            assert not any(event["type"] == "subagent_updated" for event in follow_up.events)


async def test_local_model_change_keeps_session_and_replays_previous_turn(world: World) -> None:
    def reply(model: str, messages: list[dict[str, Any]]) -> Response:
        return _completion(model, {"content": f"Reply from {model}"})

    # Keep the Studio prompt, tools and previous turn below the early compaction threshold.
    context_window = 65536
    async with (
        _model_server(
            world, model_id="default-model", context_window=context_window, reply=reply
        ) as first,
        _model_server(
            world,
            config_name="next.yaml",
            default_model="selected-model",
            context_window=context_window,
            reply=reply,
        ) as second,
        running_studio(world, PROVIDERS) as studio,
        studio.client() as client,
    ):
        base = f"/agent/{world.workspace_id}/local"
        session = await new_session(client, base)
        path = f"{base}/api/sessions/{session}"
        for model, content in (
            ("default-model", "Earlier question"),
            ("selected-model", "Follow-up"),
        ):
            if model == "selected-model":
                (world.data_dir / "next.yaml").replace(world.data_dir / "local.yaml")
            runtime = (await client.get(f"{base}/api/runtime")).raise_for_status().json()
            assert runtime["catalog"]["defaults"]["model"] == model
            call = studio.stream(
                f"{path}/messages", {"content": content, "options": {"model": model}}
            )
            await asyncio.wait_for(call.start(), 10)
            assert call.events[-1]["type"] == "run_completed", call.text
        history = (await client.get(path)).raise_for_status().json()
        assert history["id"] == session
        assert [message["content"] for message in history["messages"]] == [
            "Earlier question",
            "Reply from default-model",
            "Follow-up",
            "Reply from selected-model",
        ]
        assert len(first) == len(second) == 1
        assert [message["content"] for message in second[0]["messages"][-3:]] == [
            "Earlier question",
            "Reply from default-model",
            "Follow-up",
        ]


@pytest.mark.parametrize("permission_mode", ["default", "plan"])
async def test_local_tool_search_limits_visibility_to_the_next_request_and_current_session(
    world: World, permission_mode: str
) -> None:
    world.terminals.add("t1", workspace_id=world.workspace_id)
    world.terminals.output["t1"] = "TEST_TERMINAL_OUTPUT"
    terminal_args = {"terminal_id": "t1", "lines": 4}
    search_args = {
        "query": "select:terminal_run,artifact_list,terminal_read",
        "max_results": 3,
    }

    def reply(model: str, messages: list[dict[str, Any]]) -> Response:
        last = messages[-1]
        if last["role"] == "user" and last["content"] == "Inspect the terminal.":
            return _completion(
                model,
                {
                    "tool_calls": [
                        _tool_call("ToolSearch", search_args),
                        _tool_call(
                            "terminal_read", terminal_args, index=1, call_id="terminal_read-early"
                        ),
                    ]
                },
                "tool_calls",
            )
        if last.get("tool_call_id") == "terminal_read-early":
            return _call(model, "terminal_read", terminal_args)
        return _completion(model, {"content": "Done"})

    async with (
        _model_server(world, context_window=65536, reply=reply) as requests,
        running_studio(world, PROVIDERS) as studio,
        studio.client() as client,
    ):
        base = f"/agent/{world.workspace_id}/local"
        first_session = await new_session(client, base)
        next_session = await new_session(client, base)
        for session, content in (
            (first_session, "Inspect the terminal."),
            (first_session, "Follow up."),
            (next_session, "Start a new conversation."),
        ):
            stream = studio.stream(
                f"{base}/api/sessions/{session}/messages",
                {
                    "content": content,
                    "options": {"model": "selected-model", "permission_mode": permission_mode},
                    "tool_approvals": True,
                },
            )
            await asyncio.wait_for(stream.start(), 10)
            assert stream.status == 200 and stream.events[-1]["type"] == "run_completed", (
                stream.text
            )
            assert not any(event["type"] == "tool_approval_requested" for event in stream.events)
            if content == "Inspect the terminal.":
                results = {
                    event["call_id"]: event
                    for event in stream.events
                    if event["type"] == "tool_call_completed"
                }
                assert results["terminal_read-early"]["is_error"]
                assert not results["terminal_read-call"]["is_error"], {
                    call_id: event["content"] for call_id, event in results.items()
                }
                assert "TEST_TERMINAL_OUTPUT" in results["terminal_read-call"]["content"]

    initial, after_search, after_read, same_session, new_session_request = requests
    initial_tools = _wire_tools(initial)
    assert {"ToolSearch", "fs_read", "fs_list", "fs_glob", "fs_grep"} <= initial_tools.keys()
    eager_writes = {"exec_command", "fs_write", "fs_edit"}
    assert not {"delegate_task", "delegate_parallel", "delegate_chain"} & initial_tools.keys()
    assert not any(
        name.startswith(("terminal_", "artifact_", "skill_", "memory_")) for name in initial_tools
    )
    matches = ["artifact_list", "terminal_read"]
    if permission_mode == "plan":
        assert eager_writes.isdisjoint(initial_tools)
    else:
        assert eager_writes <= initial_tools.keys()
        matches.insert(0, "terminal_run")

    loaded = _wire_tools(after_search)
    assert loaded.keys() - initial_tools.keys() == set(matches)
    assert loaded["terminal_read"]["parameters"]["required"] == ["terminal_id"]
    search_result = next(
        message["content"]
        for message in after_search["messages"]
        if message.get("tool_call_id") == "ToolSearch-call"
    )
    assert json.loads(search_result) == {"tools": matches}
    assert _wire_tools(after_read).keys() == loaded.keys()
    assert _wire_tools(same_session).keys() == loaded.keys()
    assert _wire_tools(new_session_request).keys() == initial_tools.keys()


async def test_local_group_request_checks_each_target_in_the_same_run(world: World) -> None:
    def reply(model: str, messages: list[dict[str, Any]]) -> Response:
        if messages[-1]["role"] != "user":
            return _completion(model, {"content": "Done"})
        calls = [
            _tool_call(
                "exec_command",
                {"environment_id": env, "command": "hostname"},
                index=i,
                call_id=f"env-{i}",
            )
            for i, env in enumerate(["powershell", "wsl:Ubuntu", "ssh:lab"])
        ]
        return _completion(model, {"tool_calls": calls}, "tool_calls")

    async with (
        _model_server(world, context_window=65536, reply=reply) as requests,
        running_studio(world, PROVIDERS) as studio,
        studio.client() as client,
    ):
        base = f"/agent/{world.workspace_id}/local"
        session = await new_session(client, base)
        group = {
            "name": "build machines",
            "environments": [
                {"id": "powershell", "version": None},
                {"id": "wsl:Ubuntu", "version": None},
            ],
            "consoles": [],
        }
        stream = studio.stream(
            f"{base}/api/sessions/{session}/messages",
            {
                "content": "Check each hostname.",
                "client_context": {"target_group": group},
                "options": {"model": "selected-model", "permission_mode": "bypassPermissions"},
            },
        )
        await asyncio.wait_for(stream.start(), 10)
        assert stream.events[-1]["type"] == "run_completed", stream.text
    assert "build machines" in json.dumps(requests[0]["messages"])
    results = {e["call_id"]: e for e in stream.events if e["type"] == "tool_call_completed"}
    assert not results["env-0"]["is_error"] and not results["env-1"]["is_error"]
    assert results["env-2"]["is_error"] and "outside" in results["env-2"]["content"]
    assert sorted(call["environment_id"] for call in world.exec.calls) == [
        "powershell",
        "wsl:Ubuntu",
    ]


async def test_local_search_keeps_requested_command_in_small_context_and_checks_approval(
    world: World,
) -> None:
    world.terminals.add("t1", workspace_id=world.workspace_id)

    def reply(model: str, messages: list[dict[str, Any]]) -> Response:
        last = messages[-1]
        if last["role"] == "user":
            return _call(model, "ToolSearch", {"query": "select:terminal_run"})
        if last.get("tool_call_id") == "ToolSearch-call":
            return _call(model, "terminal_run", {"terminal_id": "t1", "command": "make all"})
        return _completion(model, {"content": "Done"})

    async with (
        _model_server(world, reply=reply) as requests,
        running_studio(world, PROVIDERS) as studio,
        studio.client() as client,
    ):
        base = f"/agent/{world.workspace_id}/local"
        session = await new_session(client, base)
        stream = studio.stream(
            f"{base}/api/sessions/{session}/messages",
            {"content": "Build.", "options": {"model": "selected-model"}},
        )
        await asyncio.wait_for(stream.start(), 10)
        assert stream.events[-1]["type"] == "run_completed", stream.text

    initial, discovered, refused = requests
    assert "terminal_run" not in _wire_tools(initial)
    assert {"ToolSearch", "terminal_run"} <= _wire_tools(discovered).keys()
    assert json.loads(discovered["messages"][-1]["content"]) == {"tools": ["terminal_run"]}
    assert "requires user approval" in refused["messages"][-1]["content"]


async def test_local_upload_survives_ssh_tool_search_in_small_context(world: World) -> None:
    query = "select:terminal_list,terminal_open"
    args = {"environment_id": "ssh:lab", "stdin_file": "bin/probe", "command": "cat > probe"}

    def reply(model: str, messages: list[dict[str, Any]]) -> Response:
        last = messages[-1]
        if last["role"] == "user":
            return _call(model, "ToolSearch", {"query": query})
        if last.get("tool_call_id") == "ToolSearch-call":
            return _call(model, "exec_command", args)
        return _completion(model, {"content": "Done"})

    async with (
        _model_server(world, reply=reply) as requests,
        running_studio(world, PROVIDERS) as studio,
        studio.client() as client,
    ):
        base = f"/agent/{world.workspace_id}/local"
        path = f"{base}/api/sessions/{await new_session(client, base)}"
        stream = studio.stream(
            path + "/messages",
            {
                "content": "Send bin/probe to lab.",
                "options": {"model": "selected-model"},
                "tool_approvals": True,
            },
        )
        task = stream.start()
        approval = await _wait_for_approval(stream, tool_name="exec_command")
        await _answer_approval(client, path, approval)
        await asyncio.wait_for(task, 10)
        assert stream.events[-1]["type"] == "run_completed", stream.text

    initial, discovered, _ = requests
    system = initial["messages"][0]["content"]
    assert query in system and "`stdin_file`" in system and "`terminal_read`" in system
    assert {"fs_glob", "exec_command"} <= _wire_tools(initial).keys()
    tools = _wire_tools(discovered)
    assert {"terminal_open", "terminal_list", "exec_command"} <= tools.keys()
    assert "stdin_file" in tools["exec_command"]["parameters"]["properties"]
    assert world.exec.calls[0]["stdin_file"] == (world.workspace_path, "bin/probe")


async def test_local_chat_applies_instructions_and_loads_selected_skills(
    world: World, tmp_path: Path
) -> None:
    project = Path(world.workspace_path)
    home = tmp_path / "home"
    fixtures = {
        project / "AGENTS.md": "TEST_PROJECT_AGENTS",
        project / "CLAUDE.md": "@AGENTS.md\nTEST_PROJECT_CLAUDE",
        home / ".claude/CLAUDE.md": "TEST_USER_CLAUDE",
        project / ".agents/skills/team/review/SKILL.md": (
            "---\nname: review\ndescription: TEST_SKILL_DESCRIPTION\n---\nTEST_SKILL_BODY"
        ),
        home / ".claude/skills/personal/SKILL.md": (
            "---\nname: personal\ndescription: TEST_PERSONAL_DESCRIPTION\n---\nTEST_PERSONAL_BODY"
        ),
        home / ".claude/skills/team/manual/SKILL.md": (
            "---\nname: manual\ndescription: HIDDEN_DESCRIPTION\ndisable-model-invocation: true\n"
            "---\nMANUAL_BODY: $ARGUMENTS"
        ),
        home / ".claude/skills/team/manual/references/check.md": "MANUAL_REFERENCE",
        home / ".claude/skills/team/manual/references/example/SKILL.md": (
            "---\nname: example\ndescription: NESTED_EXAMPLE\n---\nExample only"
        ),
    }
    for path, content in fixtures.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    def reply(model: str, messages: list[dict[str, Any]]) -> Response:
        last = messages[-1]
        if last["role"] == "user":
            return _call(model, "ToolSearch", {"query": "select:skill_load"})
        if last.get("tool_call_id") != "ToolSearch-call":
            return _completion(model, {"content": "Verified"})
        user = next(
            message["content"] for message in reversed(messages) if message["role"] == "user"
        )
        if user.startswith("/manual"):
            return _call(model, "skill_load", {"name": "manual", "path": "references/check.md"})
        if user == "Apply my personal conventions.":
            return _call(model, "skill_load", {"name": "personal"})
        return _call(model, "skill_load", {"name": "review"})

    async with (
        _model_server(world, reply=reply) as requests,
        running_studio(world, PROVIDERS) as studio,
        studio.client() as client,
    ):
        base = f"/agent/{world.workspace_id}/local"
        for message in ("Review this change.", "Apply my personal conventions.", "/manual one two"):
            session = await new_session(client, base)
            url = f"{base}/api/sessions/{session}/messages"
            stream = studio.stream(
                url, {"content": message, "options": {"model": "selected-model"}}
            )
            await asyncio.wait_for(stream.start(), 10)
            assert stream.status == 200 and stream.events[-1]["type"] == "run_completed", (
                stream.text
            )
            (project / "AGENTS.md").write_text("TEST_PROJECT_AGENTS_RELOADED", encoding="utf-8")

    first, personal, explicit = requests[::3]
    for initial, discovered in zip(requests[::3], requests[1::3], strict=True):
        assert "skill_load" not in _wire_tools(initial)
        assert "skill_load" in _wire_tools(discovered)
    implicit, personal_content, reference = requests[2::3]
    first_prompt = first["messages"][0]["content"]
    assert first_prompt.count("TEST_PROJECT_AGENTS") == 1
    assert "TEST_PROJECT_CLAUDE" in first_prompt and "TEST_USER_CLAUDE" in first_prompt
    assert "TEST_SKILL_DESCRIPTION" in first_prompt and "TEST_SKILL_BODY" not in first_prompt
    assert "TEST_PERSONAL_DESCRIPTION" in first_prompt and "TEST_PERSONAL_BODY" not in first_prompt
    assert "HIDDEN_DESCRIPTION" not in first_prompt and "MANUAL_BODY" not in first_prompt
    assert "NESTED_EXAMPLE" not in first_prompt
    assert "TEST_SKILL_BODY" in implicit["messages"][-1]["content"]
    assert "TEST_PROJECT_AGENTS_RELOADED" in personal["messages"][0]["content"]
    assert "TEST_PERSONAL_BODY" in personal_content["messages"][-1]["content"]
    assert "TEST_PROJECT_AGENTS_RELOADED" in explicit["messages"][0]["content"]
    assert "MANUAL_BODY: one two" in explicit["messages"][0]["content"]
    assert reference["messages"][-1]["content"] == "MANUAL_REFERENCE"


@pytest.mark.parametrize("mount", ["agent", "dev-agent"])
async def test_parallel_local_chats_write_only_in_their_own_worktrees(
    world: World, repo: Path, git: str, monkeypatch: pytest.MonkeyPatch, mount: str
) -> None:
    projects = world.services.projects
    monkeypatch.setattr(projects, "_git", git)  # The world fixture normally disables Git.
    project = projects.register(str(repo))
    trees = [await projects.add_worktree(project.id, name, True) for name in ("job-a", "job-b")]
    files = [Path(tree.path) / "result.txt" for tree in trees]

    def reply(model: str, messages: list[dict[str, Any]]) -> Response:
        last = messages[-1]
        if last["role"] == "user":
            return _call(model, "fs_write", {"path": "result.txt", "content": last["content"]})
        return _completion(model, {"content": "Done"})

    async with (
        _model_server(world, reply=reply),
        running_studio(world, PROVIDERS) as studio,
        studio.client() as client,
    ):
        paths: list[str] = []
        streams: list[StreamingCall] = []
        for tree in trees:
            base = f"/{mount}/{tree.id}/local"
            path = f"{base}/api/sessions/{await new_session(client, base)}"
            stream = studio.stream(
                f"{path}/messages",
                {
                    "content": tree.branch,
                    "options": {"model": "selected-model"},
                    "tool_approvals": True,
                },
            )
            paths.append(path)
            streams.append(stream)

        tasks = [stream.start() for stream in streams]
        try:
            approvals = await asyncio.gather(
                *(_wait_for_approval(stream, tool_name="fs_write") for stream in streams)
            )
            assert not any(file.exists() for file in files)
            for i in (1, 0):
                await _answer_approval(client, paths[i], approvals[i])
                await asyncio.wait_for(tasks[i], 10)
                assert streams[i].events[-1]["type"] == "run_completed"
                if i == 1:
                    assert not tasks[0].done() and not files[0].exists()
            assert [file.read_text(encoding="utf-8") for file in files] == ["job-a", "job-b"]
            assert not (repo / "result.txt").exists()
        finally:
            for stream in streams:
                stream.disconnect()
            await asyncio.gather(*tasks, return_exceptions=True)


async def test_local_chat_remembers_across_sessions_within_one_workspace(
    world: World, tmp_path: Path
) -> None:
    other_root = tmp_path / "other-project"
    other_root.mkdir()
    other = world.services.projects.register(str(other_root))
    note = "Run npm test -- --run for fixture checks."
    memory_file = world.data_dir / "memory" / world.workspace_id / "LOCAL_MEMORY.md"

    def reply(model: str, messages: list[dict[str, Any]]) -> Response:
        last = messages[-1]
        if last["role"] == "user" and last["content"].startswith("Remember"):
            return _call(model, "ToolSearch", {"query": "select:memory_update"})
        if last.get("tool_call_id") == "ToolSearch-call":
            return _call(
                model, "memory_update", {"action": "remember", "key": "fixture-tests", "note": note}
            )
        return _completion(model, {"content": "Done"})

    async with (
        _model_server(world, reply=reply) as requests,
        running_studio(world, PROVIDERS) as studio,
        studio.client() as client,
    ):
        base = f"/agent/{world.workspace_id}/local"
        first = await new_session(client, base)
        session_url = f"{base}/api/sessions/{first}"
        stream = studio.stream(
            f"{session_url}/messages",
            {
                "content": f"Remember this fixture test command: {note}",
                "options": {"model": "selected-model"},
                "tool_approvals": True,
            },
        )
        task = stream.start()
        waiting = asyncio.create_task(_wait_for_approval(stream, tool_name="memory_update"))
        done, _ = await asyncio.wait({task, waiting}, return_when=asyncio.FIRST_COMPLETED)
        if waiting not in done:
            waiting.cancel()
            await asyncio.gather(waiting, return_exceptions=True)
            pytest.fail(stream.text)
        approval = waiting.result()
        assert not memory_file.exists()
        await _answer_approval(client, session_url, approval)
        await asyncio.wait_for(task, 10)
        assert stream.events[-1]["type"] == "run_completed", stream.text
        assert note in memory_file.read_text(encoding="utf-8")

        for base in (
            f"/agent/{world.workspace_id}/local",
            f"/agent/{workspace_id_for(other.path)}/local",
            f"/dev-agent/{world.workspace_id}/local",
        ):
            session = await new_session(client, base)
            stream = studio.stream(
                f"{base}/api/sessions/{session}/messages",
                {"content": "How do we run fixture tests?", "options": {"model": "selected-model"}},
            )
            await asyncio.wait_for(stream.start(), 10)
            assert stream.events[-1]["type"] == "run_completed", stream.text

    assert "memory_update" not in _wire_tools(requests[0])
    assert "memory_update" in _wire_tools(requests[1])
    own_prompt, other_prompt, dev_prompt = (
        request["messages"][0]["content"] for request in requests[-3:]
    )
    assert '<context source="workspace_memory"' in own_prompt
    assert note in own_prompt and note not in other_prompt
    assert "Dev Studio" in dev_prompt and note not in dev_prompt


class _FakeClaude:
    def __init__(
        self, monkeypatch: pytest.MonkeyPatch, *, targets: tuple[str | None, ...] = ("local",)
    ) -> None:
        self.targets = targets
        self.review_workspace: str | None = None
        self.options: list[ClaudeAgentOptions] = []
        self.before_echo: asyncio.Event | None = None

        async def check(_verifier: CliVerifier) -> CliStatus:
            return CliStatus(path="unused-claude.exe")

        def build(config: ClaudeRuntimeConfig) -> ClaudeCodeRuntime:
            return ClaudeCodeRuntime(config, query=self.query, account_probe=self)

        monkeypatch.setattr(CliVerifier, "check", check)
        monkeypatch.setattr(agent_claude, "ClaudeCodeRuntime", build)

    async def status(self) -> AccountStatus:
        return AccountStatus(logged_in=True, auth_method="claude.ai")

    async def query(self, *, prompt: str, options: ClaudeAgentOptions) -> AsyncIterator[Message]:
        assert "PARENT_PRIVATE_CONTEXT" in prompt
        self.options.append(options)
        if CLAUDE_DELEGATE_TOOL in options.allowed_tools:
            assert isinstance(options.mcp_servers, dict)
            server = cast(McpSdkServerConfig, options.mcp_servers["host"])
            bridge = SdkMcpBridge("host", server["instance"])
            try:
                await bridge.handle(
                    {
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "initialize",
                        "params": {
                            "protocolVersion": "2025-06-18",
                            "capabilities": {},
                            "clientInfo": {"name": "fake-cli", "version": "0"},
                        },
                    }
                )
                await bridge.handle({"jsonrpc": "2.0", "method": "notifications/initialized"})
                for index, target in enumerate(self.targets, 2):
                    arguments: dict[str, Any] = {
                        "instruction": "Verify SMART parser fixture boundary cases.",
                        "references": ["smart_fixtures.json"],
                    }
                    if target is not None:
                        arguments["target"] = target
                    if self.review_workspace:
                        arguments.update(workspace=self.review_workspace, references=["change.py"])
                    tool_id = f"toolu_fixture_{index}"
                    yield SdkAssistantMessage(
                        content=[
                            ToolUseBlock(id=tool_id, name=CLAUDE_DELEGATE_TOOL, input=arguments)
                        ],
                        model="fake-claude",
                        message_id=f"fixture-message-{index}",
                    )
                    yield StreamEvent(
                        uuid="u", session_id="fixture", event={"type": "message_stop"}
                    )
                    response = await bridge.handle(
                        {
                            "jsonrpc": "2.0",
                            "id": index,
                            "method": "tools/call",
                            "params": {"name": "delegate_task", "arguments": arguments},
                        }
                    )
                    assert response is not None and "result" in response, response
                    result = response["result"]
                    if self.before_echo is not None:
                        # Cancellation interrupts the SDK before it echoes the host result.
                        self.before_echo.set()
                        await asyncio.Future[None]()
                    yield SdkUserMessage(
                        content=[
                            ToolResultBlock(
                                tool_use_id=tool_id,
                                content=result["content"],
                                is_error=result["isError"],
                            )
                        ]
                    )
            finally:
                await bridge.aclose()
        yield ResultMessage("success", 0, 0, False, 1, "fixture")


def _delegation_events(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        event
        for event in events
        if event["type"] == "tool_call_completed" and event["tool_name"] == "delegate_task"
    ]


def _delegation_result(events: list[dict[str, Any]]) -> dict[str, Any]:
    (event,) = _delegation_events(events)
    return json.loads(event["content"])


def _user_message(provider: str = "local", instruction: str = "") -> dict[str, Any]:
    message: dict[str, Any] = {"content": f"PARENT_PRIVATE_CONTEXT {instruction}".rstrip()}
    if provider == "local":
        message["options"] = {"model": "selected-model"}
        message["client_context"] = {"agent_team": True}
    else:
        message["tool_approvals"] = True
    return message


async def _wait_for_approval(
    stream: StreamingCall, index: int = 0, *, tool_name: str = "delegate_task"
) -> dict[str, Any]:
    await stream.wait_for("tool_approval_requested")
    async with asyncio.timeout(10):
        while True:
            requests = [
                event for event in stream.events if event["type"] == "tool_approval_requested"
            ]
            if len(requests) > index:
                request = requests[index]
                assert request["tool_name"] == tool_name
                return request
            await asyncio.sleep(0.01)


async def _answer_approval(
    client: httpx.AsyncClient,
    parent_path: str,
    request: dict[str, Any],
    decision: Literal["allow", "deny"] = "allow",
) -> None:
    response = await client.post(
        f"{parent_path}/runs/{request['run_id']}/approvals/{request['request_id']}",
        json={"decision": decision},
    )
    assert response.status_code == 204, response.text


@pytest.mark.parametrize("provider", ["local", "claude"])
async def test_cross_workspace_local_review(
    world: World, monkeypatch: pytest.MonkeyPatch, provider: str
) -> None:
    other = Path(world.workspace_path).parent / "review"
    other.mkdir()
    (other / "change.py").write_text("EXTERNAL_CHANGE")
    (Path(world.workspace_path) / "change.py").write_text("ORIGINAL_CHANGE")
    world.services.projects.register(str(other))
    claude = provider == "claude"
    if claude:
        _FakeClaude(monkeypatch).review_workspace = str(other)

    def reply(model: str, messages: list[dict[str, Any]]) -> Response:
        if messages[-1]["role"] == "tool":
            return _completion(model, {"content": "Reviewed."})
        if messages[0]["content"].startswith("You are the SSD Studio QA agent."):
            return _call(model, "fs_read", {"path": "change.py"})
        return _call(
            model,
            "delegate_task",
            {"instruction": "Review change.py", "references": [str(other / "change.py")]},
        )

    async with (
        _model_server(
            world, model_id="default-model" if claude else "selected-model", reply=reply
        ) as requests,
        running_studio(world, CLAUDE_PROVIDERS if claude else PROVIDERS) as studio,
        studio.client() as client,
    ):
        base = f"/agent/{world.workspace_id}/{provider}"
        parent = await new_session(client, base)
        path = f"{base}/api/sessions/{parent}"
        stream = studio.stream(path + "/messages", _user_message(provider))
        task = stream.start()
        if claude:
            approval = await _wait_for_approval(stream)
            assert json.loads(approval["details"])["workspace"] == str(other)
            assert not requests
            await _answer_approval(client, path, approval)
        await asyncio.wait_for(task, 15)
        result = _delegation_result(stream.events)
        assert result["run_status"] == "completed"
        assert result.get("target") == ("local" if claude else None)
        child = requests[0 if claude else 1]
        assert set(_wire_tools(child)) == {"fs_read", "fs_list", "fs_glob", "fs_grep"}
        assert 'References: ["change.py"]' in child["messages"][-1]["content"]
        content = requests[1 if claude else 2]["messages"][-1]["content"]
        assert "EXTERNAL_CHANGE" in content and "ORIGINAL_CHANGE" not in content


async def test_claude_delegates_to_local_default_and_keeps_child_under_parent_mount(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fixtures(world)
    claude = _FakeClaude(monkeypatch)
    async with (
        _model_server(world, model_id="default-model") as requests,
        running_studio(world, CLAUDE_PROVIDERS) as studio,
        studio.client() as client,
    ):
        base = f"/agent/{world.workspace_id}/claude"
        parent = await new_session(client, base)
        parent_path = f"{base}/api/sessions/{parent}"
        message = _user_message("claude", "Delegate the parser QA to Lab Analyzer.")
        message["options"] = {"permission_mode": "bypassPermissions"}
        stream = studio.stream(parent_path + "/messages", message)
        task = stream.start()
        request = await _wait_for_approval(stream)
        assert requests == []
        assert not any(event["type"] == "subagent_updated" for event in stream.events)
        assert json.loads(request["details"]) == {
            "target": "local",
            "label": "Lab Analyzer",
            "instruction": "Verify SMART parser fixture boundary cases.",
            "references": ["smart_fixtures.json"],
        }
        await _answer_approval(client, parent_path, request)
        await asyncio.wait_for(task, 15)

        assert stream.events[-1]["type"] == "run_completed", stream.text
        assert CLAUDE_DELEGATE_TOOL in repr(claude.options[0].system_prompt)
        assert "Lab Analyzer" in repr(claude.options[0].system_prompt)
        result = _delegation_result(stream.events)
        assert result["target"] == "local"
        assert result["status"] == "passed" and result["model_summary"] == "Independent QA summary"
        subagents = [
            event["subagent"] for event in stream.events if event["type"] == "subagent_updated"
        ]
        assert [(item["id"], item["status"]) for item in subagents] == [
            (result["child_session_id"], "running"),
            (result["child_session_id"], "completed"),
        ]
        saved_parent = (await client.get(parent_path)).json()
        call = next(event for event in stream.events if event["type"] == "tool_call_started")
        assert saved_parent["subagents"] == [
            {
                **subagents[-1],
                "label": subagents[0]["label"],
                "model": "default-model",
                "instruction": "Verify SMART parser fixture boundary cases.",
                "turn_id": saved_parent["messages"][0]["id"],
                "start_order": 0,
                "after_id": f"call:1:{call['call_id']}",
            }
        ]
        assert [request["model"] for request in requests] == ["default-model", "default-model"]
        assert "PARENT_PRIVATE_CONTEXT" not in json.dumps(requests)
        assert {tool["function"]["name"] for tool in requests[0]["tools"]} == {
            "fs_read",
            "fs_list",
            "fs_glob",
            "fs_grep",
            "qa_run_fixture",
        }

        path = f"/api/sessions/{result['child_session_id']}"
        child = await client.get(base + path)
        assert child.status_code == 200
        assert child.json()["delegation"]["parent_session_id"] == parent
        assert child.json()["delegation"]["child_run_id"] == result["child_run_id"]
        assert child.json()["delegation"]["target"] == "local"
        assert (await client.get(f"/agent/{world.workspace_id}/local{path}")).status_code == 404
        attempt = studio.stream(base + path + "/messages", _user_message("claude"))
        await asyncio.wait_for(attempt.start(), 10)
        assert attempt.status == 501


async def test_cancelling_claude_after_local_completion_keeps_child_record_before_sdk_echo(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fixtures(world)
    claude = _FakeClaude(monkeypatch)
    claude.before_echo = asyncio.Event()
    async with (
        _model_server(world, model_id="default-model") as requests,
        running_studio(world, CLAUDE_PROVIDERS) as studio,
        studio.client() as client,
    ):
        base = f"/agent/{world.workspace_id}/claude"
        parent = await new_session(client, base)
        parent_path = f"{base}/api/sessions/{parent}"
        stream = studio.stream(parent_path + "/messages", _user_message("claude"))
        task = stream.start()
        await _answer_approval(client, parent_path, await _wait_for_approval(stream))
        await asyncio.wait_for(claude.before_echo.wait(), 10)
        assert len(requests) == 2
        assert (await client.post(parent_path + "/cancel")).json() == {"cancelled": True}
        await asyncio.wait_for(task, 10)

        assert stream.events[-1]["type"] == "run_cancelled"
        result = _delegation_result(stream.events)
        assert result["run_status"] == "completed"
        assert result["status"] == "passed"
        child = (await client.get(f"{base}/api/sessions/{result['child_session_id']}")).json()
        link = child["delegation"]
        assert link["parent_session_id"] == parent
        parent_snapshot = (await client.get(parent_path)).json()
        (stored_result,) = [
            message
            for message in parent_snapshot["messages"]
            if message["role"] == "tool" and message["tool_call_id"] == link["parent_call_id"]
        ]
        assert json.loads(stored_result["content"]) == result


async def test_claude_hides_delegation_when_no_valid_local_provider_is_registered(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    claude = _FakeClaude(monkeypatch)
    providers = "providers:\n  - {id: claude, kind: claude}\n" + OTHER_PROVIDERS
    async with running_studio(world, providers) as studio, studio.client() as client:
        base = f"/agent/{world.workspace_id}/claude"
        parent = await new_session(client, base)
        stream = studio.stream(f"{base}/api/sessions/{parent}/messages", _user_message("claude"))
        await asyncio.wait_for(stream.start(), 15)
        assert stream.events[-1]["type"] == "run_completed", stream.text
        options = claude.options[0]
        assert CLAUDE_DELEGATE_TOOL not in options.allowed_tools
        assert CLAUDE_DELEGATE_TOOL not in repr(options.system_prompt)
        assert options.max_turns is None
        assert {"Agent", "Task", "Bash", "PowerShell"}.isdisjoint(options.disallowed_tools)
        assert "Outside target groups, use their native shell" in repr(options.system_prompt)


async def test_regular_claude_chat_requires_an_explicit_delegation_request_in_prompt(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    claude = _FakeClaude(monkeypatch, targets=())
    async with (
        _model_server(world, model_id="default-model") as requests,
        running_studio(world, CLAUDE_PROVIDERS) as studio,
        studio.client() as client,
    ):
        base = f"/agent/{world.workspace_id}/claude"
        parent = await new_session(client, base)
        message = _user_message("claude", "What can Lab Analyzer do?")
        stream = studio.stream(f"{base}/api/sessions/{parent}/messages", message)
        await asyncio.wait_for(stream.start(), 10)

        assert stream.events[-1]["type"] == "run_completed", stream.text
        assert "only when the current user explicitly requests or permits" in repr(
            claude.options[0].system_prompt
        )
        assert not any(event["type"] == "tool_approval_requested" for event in stream.events)
        assert requests == []


@pytest.mark.parametrize(
    "target", [None, "missing", "claude", "codex", "gateway", "disabled", "invalid"]
)
async def test_claude_rejects_an_unspecified_or_ineligible_target_before_approval(
    world: World, monkeypatch: pytest.MonkeyPatch, target: str | None
) -> None:
    _FakeClaude(monkeypatch, targets=(target,))
    async with (
        _model_server(world, model_id="default-model") as requests,
        running_studio(world, CLAUDE_PROVIDERS + OTHER_PROVIDERS) as studio,
        studio.client() as client,
    ):
        base = f"/agent/{world.workspace_id}/claude"
        parent = await new_session(client, base)
        stream = studio.stream(f"{base}/api/sessions/{parent}/messages", _user_message("claude"))
        await asyncio.wait_for(stream.start(), 10)
        assert stream.events[-1]["type"] == "run_completed", stream.text
        (refused,) = _delegation_events(stream.events)
        assert refused["is_error"]
        assert not any(event["type"] == "tool_approval_requested" for event in stream.events)
        assert requests == []


@pytest.mark.parametrize("has_approval_channel", [True, False])
async def test_claude_does_not_delegate_to_local_without_user_approval(
    world: World, monkeypatch: pytest.MonkeyPatch, has_approval_channel: bool
) -> None:
    _FakeClaude(monkeypatch)
    async with (
        _model_server(world, model_id="default-model") as requests,
        running_studio(world, CLAUDE_PROVIDERS) as studio,
        studio.client() as client,
    ):
        base = f"/agent/{world.workspace_id}/claude"
        parent = await new_session(client, base)
        parent_path = f"{base}/api/sessions/{parent}"
        message = _user_message("claude")
        message["tool_approvals"] = has_approval_channel
        stream = studio.stream(parent_path + "/messages", message)
        task = stream.start()
        if has_approval_channel:
            await _answer_approval(client, parent_path, await _wait_for_approval(stream), "deny")
        await asyncio.wait_for(task, 10)
        (refused,) = _delegation_events(stream.events)
        assert refused["is_error"]
        assert "child_session_id" not in refused["content"]
        assert requests == []


async def test_claude_runs_multiple_named_local_targets_with_separate_approvals(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fixtures(world)
    claude = _FakeClaude(monkeypatch, targets=("lab analyzer", "probe"))
    providers = (
        CLAUDE_PROVIDERS + "  - {id: probe, kind: local, label: Lab Probe, config: probe.yaml}\n"
    )
    async with (
        _model_server(world, model_id="default-model", default_model="null") as analyzer,
        _model_server(world, default_model="selected-model", config_name="probe.yaml") as probe,
        running_studio(world, providers) as studio,
        studio.client() as client,
    ):
        base = f"/agent/{world.workspace_id}/claude"
        parent = await new_session(client, base)
        parent_path = f"{base}/api/sessions/{parent}"
        message = _user_message("claude", "Delegate separate checks to Lab Analyzer and Lab Probe.")
        stream = studio.stream(parent_path + "/messages", message)
        task = stream.start()

        first = await _wait_for_approval(stream)
        assert json.loads(first["details"])["target"] == "local"
        assert analyzer == probe == []
        await _answer_approval(client, parent_path, first)
        second = await _wait_for_approval(stream, index=1)
        assert json.loads(second["details"])["target"] == "probe"
        assert len(analyzer) == 2 and probe == []
        await _answer_approval(client, parent_path, second)
        await asyncio.wait_for(task, 15)

        assert stream.events[-1]["type"] == "run_completed", stream.text
        assert "Lab Analyzer" in repr(claude.options[0].system_prompt)
        assert "Lab Probe" in repr(claude.options[0].system_prompt)
        assert [request["model"] for request in analyzer] == ["default-model", "default-model"]
        assert [request["model"] for request in probe] == ["selected-model", "selected-model"]
        results = [json.loads(event["content"]) for event in _delegation_events(stream.events)]
        assert [result["target"] for result in results] == ["local", "probe"]
        assert len({result["child_session_id"] for result in results}) == 2
        saved = (await client.get(parent_path)).json()["subagents"]
        assert {s["id"]: s["model"] for s in saved} == {
            results[0]["child_session_id"]: "default-model",
            results[1]["child_session_id"]: "selected-model",
        }
        assert all(result["status"] == "passed" for result in results)


@pytest.mark.parametrize("target", ["Lab Probe", "gateway"])
async def test_local_parent_only_delegates_to_registered_locals_after_approval(
    world: World, tmp_path: Path, target: str
) -> None:
    _fixtures(world)
    claude = tmp_path / "home" / ".claude"
    for index in range(12):
        skill = claude / "skills" / f"local-skill-{index}"
        skill.mkdir(parents=True)
        description = "Personal conventions for reviewing and testing fixture runs. " * 4
        (skill / "SKILL.md").write_text(
            f"---\ndescription: {description}\n---\nReview.", encoding="utf-8"
        )
    providers = (
        PROVIDERS
        + "  - {id: probe, kind: local, label: Lab Probe, config: probe.yaml}\n"
        + OTHER_PROVIDERS
    )
    async with (
        _model_server(world, target_override={"target": target}) as analyzer,
        _model_server(world, model_id="default-model", config_name="probe.yaml") as probe,
        running_studio(world, providers) as studio,
        studio.client() as client,
    ):
        base = f"/agent/{world.workspace_id}/local"
        parent = await new_session(client, base)
        parent_path = f"{base}/api/sessions/{parent}"
        message = _user_message("local", f"Delegate fixture QA to {target}.")
        message["options"]["permission_mode"] = "bypassPermissions"
        message["tool_approvals"] = True
        stream = studio.stream(parent_path + "/messages", message)
        task = stream.start()
        if target == "Lab Probe":
            approval = await _wait_for_approval(stream)
            assert json.loads(approval["details"])["target"] == "probe"
            assert len(analyzer) == 1 and probe == []
            await _answer_approval(client, parent_path, approval)
        await asyncio.wait_for(task, 15)

        assert stream.events[-1]["type"] == "run_completed", stream.text
        assert [request["model"] for request in analyzer] == ["selected-model", "selected-model"]
        if target == "Lab Probe":
            result = _delegation_result(stream.events)
            assert result["status"] == "passed" and result["target"] == "probe"
            assert [request["model"] for request in probe] == ["default-model", "default-model"]
            assert "PARENT_PRIVATE_CONTEXT" not in json.dumps(probe)
            child = (await client.get(f"{base}/api/sessions/{result['child_session_id']}")).json()
            assert child["delegation"]["target"] == "probe"
        else:
            (refused,) = _delegation_events(stream.events)
            assert refused["is_error"] and "registered Local LLM" in refused["content"]
            assert not any(event["type"] == "tool_approval_requested" for event in stream.events)
            assert probe == []


@pytest.mark.parametrize(
    "target_override",
    [
        {"provider": "claude", "model": "claude-sonnet"},
        {"provider": "codex", "model": "gpt-5-codex"},
        {"target": "claude"},
        {"target": "codex"},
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
        if "target" in target_override:
            assert "target" in refused["content"] or "Local LLM" in refused["content"]
        else:
            assert "invalid arguments" in refused["content"]
            assert all(f"{field}:" in refused["content"] for field in target_override)
        assert not any(event["type"] == "tool_approval_requested" for event in stream.events)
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
            "target": None,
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


@pytest.mark.parametrize("provider", ["local", "claude"])
async def test_cancelling_parent_joins_fixture_work_and_persists_link(
    world: World, monkeypatch: pytest.MonkeyPatch, provider: str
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
    if provider == "claude":
        _FakeClaude(monkeypatch)
    async with (
        _model_server(
            world, model_id="default-model" if provider == "claude" else "selected-model"
        ) as requests,
        running_studio(world, CLAUDE_PROVIDERS if provider == "claude" else PROVIDERS) as studio,
        studio.client() as client,
    ):
        base = f"/agent/{world.workspace_id}/{provider}"
        session = await new_session(client, base)
        parent_path = f"{base}/api/sessions/{session}"
        stream = studio.stream(parent_path + "/messages", _user_message(provider))
        task = stream.start()
        if provider == "claude":
            await _answer_approval(client, parent_path, await _wait_for_approval(stream))
        await asyncio.wait_for(started.wait(), 10)
        assert not task.done()
        assert len(requests) == (2 if provider == "local" else 1)

        response = await client.post(parent_path + "/cancel")
        assert response.json() == {"cancelled": True}
        assert finished.is_set()
        await asyncio.wait_for(task, 10)
        assert stream.events[-1]["type"] == "run_cancelled"
        assert len(requests) == (2 if provider == "local" else 1)
        result = _delegation_result(stream.events)
        assert result["run_status"] == "cancelled"
        parent = (await client.get(parent_path)).json()
        child_path = f"{base}/api/sessions/{result['child_session_id']}"
        link = (await client.get(child_path)).json()["delegation"]
        assert link["parent_session_id"] == session
        (stored_result,) = [
            message
            for message in parent["messages"]
            if message["role"] == "tool" and message["tool_call_id"] == link["parent_call_id"]
        ]
        assert json.loads(stored_result["content"]) == result
        assert (await client.post(child_path + "/cancel")).json() == {"cancelled": False}
        assert world.exec.calls == []
