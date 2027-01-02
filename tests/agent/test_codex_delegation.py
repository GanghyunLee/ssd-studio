"""Drive both Codex delegation routes through Studio with a fake Codex App Server."""

from __future__ import annotations

import asyncio
import json
import sys
import tomllib
from collections.abc import Iterator
from contextlib import AsyncExitStack
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from typing import Any, Literal
from unittest.mock import Mock

import agent_codex
import pytest
from agent_codex import _sdk, runtime
from openai_codex.generated.v2_all import (
    AskForApproval,
    ItemCompletedNotification,
    ItemStartedNotification,
    SkillsListResponse,
    TurnCompletedNotification,
)
from openai_codex.models import Notification

from ssd_studio.agent import hub, qa
from ssd_studio.errors import UnavailableError
from ssd_studio.services.projects import ProjectService, workspace_id_for

from .conftest import World, running_studio
from .test_delegation import (
    OTHER_PROVIDERS,
    PROVIDERS,
    _answer_approval,
    _completion,
    _delegation_events,
    _delegation_result,
    _fixtures,
    _model_server,
    _wait_for_approval,
)
from .test_hub import new_session

SOL = "gpt-6.2-sol"
ASTRA = "gpt-6.3-astra"
CODEX = "providers:\n  - {id: codex, kind: codex}\n"
CODEX_WITH_LOCAL = CODEX + PROVIDERS.split("\n", 1)[1] + OTHER_PROVIDERS
OBJECTIVE = "Review the SMART temperature boundary."
REPORT = "Conclusion: a boundary exists. Evidence: review.log:1. Unverified: physical drive."
RAW_LOG = "CHILD_PRIVATE_LOG_PAYLOAD"
PARENT_CONTEXT = "PARENT_PRIVATE_CONTEXT"
READ_TOOLS = {"fs_read", "fs_list", "fs_glob", "fs_grep"}


class FakeCodex:
    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.clients: list[Mock] = []
        self.threads: list[tuple[str, dict[str, Any]]] = []
        self.teams: dict[str, Any] = {}
        self.native_tasks: list[str] = []
        self.first_native_model = SOL
        self.turns: list[tuple[str, str, dict[str, Any]]] = []
        self.replies: dict[tuple[str, str], dict[str, Any]] = {}
        self.args: dict[str, Any] = {"instruction": OBJECTIVE, "references": ["review.log"]}
        self.parent_calls: list[tuple[str, dict[str, Any]]] = []
        self.question: dict[str, Any] | None = None
        self.child_calls: list[tuple[str, dict[str, Any]]] = []
        self.parent_shell_commands = 0
        self.child_shell_commands = 0
        self.child_read_log = False
        self.pause_child = False
        self.child_waiting = Event()
        self.child_interrupted = Event()
        self.child_model = SOL
        self.parent_model_override: str | None = None
        self.ephemeral = True
        self.child_sandbox = "readOnly"
        self.child_network = False
        self.skills: SkillsListResponse | None = None
        monkeypatch.setattr(_sdk, "CodexClient", self.connect)
        monkeypatch.setattr(runtime, "find_system_cli", lambda: Path("mock-codex.exe"))
        monkeypatch.setattr(agent_codex, "find_system_cli", lambda: Path("mock-codex.exe"))
        monkeypatch.setattr(hub, "find_system_cli", lambda: Path("mock-codex.exe"))

    def connect(self, config: Any, *, approval_handler: Any) -> Mock:
        assert "features.multi_agent=false" in config.config_overrides
        overrides = tomllib.loads("\n".join(config.config_overrides))
        team = overrides["features"]["multi_agent_v2"]
        assert overrides["features"]["multi_agent_v2_dynamic_tools"] is False
        client = Mock()
        self.clients.append(client)
        client.account_read.return_value.account.root.type = "chatgpt"
        client.model_list.return_value = SimpleNamespace(
            data=[
                SimpleNamespace(
                    model=model,
                    hidden=False,
                    is_default=model == SOL,
                    display_name=model,
                    description="Mock Codex",
                    supported_reasoning_efforts=[
                        SimpleNamespace(
                            reasoning_effort=SimpleNamespace(value=level), description=""
                        )
                        for level in ("medium", "high")
                    ],
                    default_reasoning_effort=SimpleNamespace(value="medium"),
                )
                for model in (SOL, ASTRA)
            ],
            next_cursor=None,
        )
        thread = ""
        notifications: Iterator[Notification] = iter(())

        def open_thread(params: dict[str, Any], existing: str | None = None) -> SimpleNamespace:
            nonlocal thread
            child = params.get("ephemeral", False)
            native = params["sandbox"] == "danger-full-access"
            shell = str(native or child).lower()
            for feature in ("shell_tool", "unified_exec"):
                assert f"features.{feature}={shell}" in config.config_overrides
            sandbox = "dangerFullAccess" if native else "readOnly"
            assert config.codex_bin == "mock-codex.exe"
            thread = existing or f"{'child' if child else 'parent'}-{len(self.threads)}"
            self.threads.append((thread, params))
            self.teams[thread] = team
            if not native:
                assert team is False
            if team:
                assert overrides["agents"]["default_subagent_model"] == SOL
                assert team["enabled"] and team["wait_agent_enabled"]
                assert not team["disable_native_tools"]
                assert team["expose_spawn_agent_model_overrides"]
                assert not team["expose_spawn_agent_service_tier"]
            return SimpleNamespace(
                thread=SimpleNamespace(id=thread, ephemeral=child and self.ephemeral),
                approval_policy=AskForApproval.model_validate("never"),
                sandbox=SimpleNamespace(
                    root=SimpleNamespace(
                        type=self.child_sandbox if child else sandbox,
                        network_access=child and self.child_network,
                    )
                ),
                model=self.child_model
                if child
                else (self.parent_model_override or params["model"]),
            )

        def request(
            method: str, params: dict[str, Any], **_kwargs: Any
        ) -> SimpleNamespace | SkillsListResponse:
            if method == "skills/list" and self.skills is not None:
                assert params == {"cwds": [str(config.cwd)], "forceReload": True}
                return self.skills
            if method == "config/read":
                return SimpleNamespace(
                    config=SimpleNamespace(model_extra={"mcp_servers": {"external": {}}})
                )
            raise AssertionError(method)

        def events(turn: str) -> Iterator[Notification]:
            child = thread.startswith("child-")
            calls = (
                self.child_calls if child else self.parent_calls or [("delegate_task", self.args)]
            )
            if not child and self.native_tasks:
                calls = []
                assert team
                ids = [f"worker-{i}" for i in range(len(self.native_tasks))]
                for i, prompt in enumerate([*self.native_tasks, None]):
                    if i == 0:
                        yield Notification(
                            "item/completed",
                            ItemCompletedNotification.model_validate(
                                {
                                    "threadId": thread,
                                    "turnId": turn,
                                    "completedAtMs": 0,
                                    "item": {
                                        "id": "started-0",
                                        "type": "subAgentActivity",
                                        "kind": "started",
                                        "agentThreadId": ids[0],
                                        "agentPath": "/root/ui",
                                        "model": self.first_native_model,
                                    },
                                }
                            ),
                        )
                    item = {
                        "id": f"native-{i}",
                        "type": "collabAgentToolCall",
                        "tool": "spawnAgent" if prompt else "wait",
                        "senderThreadId": thread,
                        "receiverThreadIds": [ids[i]] if prompt else ids,
                        "prompt": prompt,
                        "status": "completed",
                        "agentsStates": {}
                        if prompt
                        else {key: {"status": "completed"} for key in ids},
                    }
                    yield Notification(
                        "item/completed",
                        ItemCompletedNotification.model_validate(
                            {"threadId": thread, "turnId": turn, "completedAtMs": i, "item": item}
                        ),
                    )
            if self.question and not child:
                calls = []
                if turn == "turn-1":
                    yield Notification(
                        "item/completed",
                        ItemCompletedNotification.model_validate(
                            {
                                "threadId": thread,
                                "turnId": turn,
                                "completedAtMs": 1,
                                "item": {
                                    "id": "ask",
                                    "type": "agentMessage",
                                    "delivery": "async",
                                    "questions": [self.question],
                                    "text": f"{self.question['title']}\n- 로컬\n- WSL",
                                },
                            }
                        ),
                    )
            commands = self.child_shell_commands if child else self.parent_shell_commands
            if commands:
                read_log = child and self.child_read_log
                output = (Path(config.cwd) / "review.log").read_text() if read_log else ""
                for index in range(commands):
                    yield Notification(
                        "item/completed",
                        ItemCompletedNotification.model_validate(
                            {
                                "threadId": thread,
                                "turnId": turn,
                                "completedAtMs": index,
                                "item": {
                                    "id": f"shell-{index}",
                                    "type": "commandExecution",
                                    "status": "completed",
                                    "command": "cat review.log" if read_log else "git status",
                                    "aggregatedOutput": output,
                                    "cwd": config.cwd,
                                    "commandActions": [],
                                    "exitCode": 0,
                                },
                            }
                        ),
                    )
            if child and self.pause_child:
                self.child_waiting.set()
                assert self.child_interrupted.wait(15)
            for index, (tool, args) in enumerate(calls):
                call_id = f"{turn}-{index}"
                yield Notification(
                    "item/started",
                    ItemStartedNotification.model_validate(
                        {
                            "threadId": thread,
                            "turnId": turn,
                            "startedAtMs": 1,
                            "item": {
                                "id": call_id,
                                "type": "dynamicToolCall",
                                "status": "inProgress",
                                "tool": tool,
                                "arguments": args,
                            },
                        }
                    ),
                )
                self.replies[thread, tool] = approval_handler(
                    "item/tool/call",
                    {
                        "threadId": thread,
                        "turnId": turn,
                        "callId": call_id,
                        "tool": tool,
                        "arguments": args,
                    },
                )
            yield Notification(
                "item/completed",
                ItemCompletedNotification.model_validate(
                    {
                        "threadId": thread,
                        "turnId": turn,
                        "completedAtMs": 1,
                        "item": {
                            "id": f"{turn}-reply",
                            "type": "agentMessage",
                            "text": REPORT if child else "Parent resumed.",
                        },
                    }
                ),
            )
            yield Notification(
                "turn/completed",
                TurnCompletedNotification.model_validate(
                    {"threadId": thread, "turn": {"id": turn, "items": [], "status": "completed"}}
                ),
            )

        def start_turn(thread_id: str, text: str, params: dict[str, Any]) -> SimpleNamespace:
            nonlocal notifications
            assert thread == thread_id
            thread_params = dict(self.threads)[thread_id]
            assert (
                params["model"]
                == params["collaborationMode"]["settings"]["model"]
                == thread_params["model"]
            )
            assert params["effort"] == "high"
            if thread_params["sandbox"] == "danger-full-access" or thread_params.get("ephemeral"):
                assert "environments" not in params
            else:
                assert params["environments"] == []
            self.turns.append((thread, text, params))
            turn = f"turn-{len(self.turns)}"
            notifications = events(turn)
            return SimpleNamespace(turn=SimpleNamespace(id=turn))

        client.request.side_effect = request
        client.thread_start.side_effect = open_thread
        client.thread_resume.side_effect = lambda id_, params: open_thread(params, existing=id_)

        def interrupt(thread_id: str, _turn: str) -> None:
            if thread_id.startswith("child-"):
                self.child_interrupted.set()

        client.turn_interrupt.side_effect = interrupt
        client.turn_start.side_effect = start_turn
        client.next_turn_notification.side_effect = lambda _turn: next(notifications)
        return client


@pytest.fixture
def codex(monkeypatch: pytest.MonkeyPatch) -> FakeCodex:
    return FakeCodex(monkeypatch)


def _message(**fields: Any) -> dict[str, Any]:
    return {
        "content": PARENT_CONTEXT,
        "options": {"model": SOL},
        "tool_approvals": True,
        **fields,
    }


async def test_codex_local_codex_round_trip_uses_intervening_answer(
    world: World, codex: FakeCodex
) -> None:
    codex.native_tasks = ["Inspect workspace"]
    async with (
        _model_server(
            world, reply=lambda model, _: _completion(model, {"content": "Local result 1234"})
        ) as requests,
        running_studio(world, CODEX_WITH_LOCAL) as studio,
        studio.client() as client,
    ):
        base = f"/agent/{world.workspace_id}"
        path = f"/api/sessions/{await new_session(client, base + '/codex')}/messages"
        for provider, body in [
            ("codex", _message()),
            ("local", {"content": "Check previous result", "options": {"model": "selected-model"}}),
            ("codex", _message(content="Finish this task")),
        ]:
            response = await client.post(f"{base}/{provider}{path}", json=body)
            assert "run_completed" in response.text, response.text
        assert PARENT_CONTEXT in json.dumps(requests[0]["messages"])
        first, last = codex.turns
        assert first[0] != last[0]
        assert "Local result 1234" in last[1]
        assert last[1].endswith("Finish this task")


async def test_codex_sends_only_current_native_skill_selections(
    world: World, codex: FakeCodex
) -> None:
    cwd = await asyncio.to_thread(Path(world.workspace_path).resolve)

    def skill(name: str, folder: str, enabled: bool = True) -> dict[str, Any]:
        return {
            "name": name,
            "path": str(cwd / folder / "SKILL.md"),
            "description": "native only",
            "enabled": enabled,
            "scope": "repo",
        }

    review = skill("review", "review")
    codex.skills = SkillsListResponse.model_validate(
        {
            "data": [
                {"cwd": str(cwd.parent), "errors": [], "skills": [skill("other", "other")]},
                {
                    "cwd": str(cwd),
                    "errors": [],
                    "skills": [
                        review,
                        skill("style", "style"),
                        skill("disabled", "off", False),
                        skill("example", "example"),
                        skill("duplicate", "first"),
                        skill("duplicate", "second"),
                    ],
                },
            ]
        }
    )
    codex.args = {"instruction": "Check $review"}
    message = "/review src $style $style $disabled $other $duplicate `$example`"
    async with running_studio(world, CODEX) as studio, studio.client() as client:
        base = f"/dev-agent/{world.workspace_id}/codex"
        session = await new_session(client, base)
        stream = studio.stream(f"{base}/api/sessions/{session}/messages", _message(content=message))
        await asyncio.wait_for(stream.start(), 10)
        assert stream.events[-1]["type"] == "run_completed"
        follow_up = studio.stream(f"{base}/api/sessions/{session}/messages", _message())
        await asyncio.wait_for(follow_up.start(), 10)
        assert follow_up.events[-1]["type"] == "run_completed"
    parent = next(mock for mock in codex.clients if mock.turn_start.called)
    original, selected, mentioned = parent.turn_start.call_args_list[0].args[1]
    assert original["text"].endswith(message)
    assert selected == {"type": "skill", "name": "review", "path": review["path"]}
    assert mentioned == {"type": "skill", "name": "style", "path": str(cwd / "style/SKILL.md")}
    lookups = sum(
        call.args[0] == "skills/list"
        for mock in codex.clients
        for call in mock.request.call_args_list
    )
    assert lookups == 1
    assert "skill_load" not in str(codex.threads[0][1]["dynamicTools"])


@pytest.mark.parametrize("mount,explicit", [("dev-agent", False), ("agent", True)])
async def test_review_registered_project_with_its_own_shell_and_files(
    world: World, codex: FakeCodex, mount: str, explicit: bool
) -> None:
    current = await asyncio.to_thread(Path(world.workspace_path).resolve)
    other = current.parent / "other project"
    other.mkdir()
    (other / "review.log").write_text("EXTERNAL_CHANGE")
    (current / "review.log").write_text("ORIGINAL_CHANGE")
    codex.child_shell_commands = 1
    codex.child_read_log = True
    if explicit:
        codex.args.update(workspace=str(other))
    else:
        codex.args.update(references=[str(other / "review.log")])
    async with running_studio(world, CODEX) as studio, studio.client() as client:
        base = f"/{mount}/{world.workspace_id}/codex"
        parent = await new_session(client, base)
        path = f"{base}/api/sessions/{parent}/messages"
        project = world.services.projects.register(str(other))
        stream = studio.stream(path, _message())
        await asyncio.wait_for(stream.start(), 10)
        assert _delegation_result(stream.events)["run_status"] == "completed"
        (_, parent_params), (_, params) = codex.threads
        assert Path(parent_params["cwd"]) == current
        assert Path(params["cwd"]) == other
        assert params["ephemeral"] and params["sandbox"] == "read-only"
        assert params["model"] == SOL and params["approvalPolicy"] == "never"
        assert params["dynamicTools"] == []
        assert codex.turns[1][1] == OBJECTIVE + '\n\nReferences: ["review.log"]'
        child_id = _delegation_result(stream.events)["child_session_id"]
        record = (await client.get(f"{base}/api/sessions/{child_id}")).json()
        assert "EXTERNAL_CHANGE" in json.dumps(record["messages"])

        # The cached parent must neither retain the external workspace nor stale permissions.
        world.services.projects.unregister(project.id)
        refused = studio.stream(path, _message())
        await asyncio.wait_for(refused.start(), 10)
        assert "registered Studio" in _delegation_events(refused.events)[0]["content"]
        codex.args = {"instruction": OBJECTIVE, "references": ["review.log"]}
        follow_up = studio.stream(path, _message())
        await asyncio.wait_for(follow_up.start(), 10)
        assert _delegation_result(follow_up.events)["run_status"] == "completed"
        _, params = codex.threads[-1]
        assert Path(params["cwd"]) == current
        assert params["dynamicTools"] == []
        child_id = _delegation_result(follow_up.events)["child_session_id"]
        record = (await client.get(f"{base}/api/sessions/{child_id}")).json()
        assert "ORIGINAL_CHANGE" in json.dumps(record["messages"])


@pytest.mark.parametrize("main", [False, True])
async def test_review_registered_worktree(
    world: World, codex: FakeCodex, repo: Path, git: str, main: bool
) -> None:
    services = world.services
    services.projects = ProjectService(services.state, services.events, git=git)
    project = services.projects.register(str(repo))
    worktree = await services.projects.add_worktree(
        project.id, "review", new_branch=True, path=str(repo / ".worktrees" / "review")
    )
    if main:
        services.projects.unregister(project.id)
        services.projects.register(worktree.path)
        codex.args.update(workspace=str(repo), references=[])
    else:
        codex.args.update(references=[str(Path(worktree.path) / "README.md")])
    async with running_studio(world, CODEX) as studio, studio.client() as client:
        base = f"/dev-agent/{world.workspace_id}/codex"
        parent = await new_session(client, base)
        stream = studio.stream(f"{base}/api/sessions/{parent}/messages", _message())
        await asyncio.wait_for(stream.start(), 15)
        assert _delegation_result(stream.events)["run_status"] == "completed"
        expected = await asyncio.to_thread((repo if main else Path(worktree.path)).resolve)
        assert Path(codex.threads[-1][1]["cwd"]) == expected


@pytest.mark.parametrize("other_parent", [False, True])
async def test_failed_worktree_lookup_does_not_start_a_review_in_its_parent(
    world: World,
    codex: FakeCodex,
    repo: Path,
    git: str,
    monkeypatch: pytest.MonkeyPatch,
    other_parent: bool,
) -> None:
    services = world.services
    services.projects = ProjectService(services.state, services.events, git=git)
    project = services.projects.register(str(repo))
    container = Path(world.workspace_path) if other_parent else repo
    worktree = await services.projects.add_worktree(
        project.id, "review", new_branch=True, path=str(container / ".worktrees" / "review")
    )
    codex.args.update(references=[str(Path(worktree.path) / "README.md")])

    async def unavailable(project_id: str) -> None:
        raise UnavailableError("Git worktree list failed")

    async with running_studio(world, CODEX) as studio, studio.client() as client:
        base = f"/dev-agent/{world.workspace_id}/codex"
        parent = await new_session(client, base)
        monkeypatch.setattr(services.projects, "workspaces", unavailable)
        stream = studio.stream(f"{base}/api/sessions/{parent}/messages", _message())
        await asyncio.wait_for(stream.start(), 15)
        result = _delegation_events(stream.events)[0]
        assert result["is_error"] and "Cannot verify" in result["content"]
        assert len(codex.threads) == 1


def _link_directory(link: Path, outside: Path) -> None:
    try:
        link.symlink_to(outside, target_is_directory=True)
    except OSError:
        if sys.platform != "win32":
            pytest.skip("No directory links available")
        import _winapi

        _winapi.CreateJunction(str(outside), str(link))


async def test_registered_project_redirected_after_registration(
    world: World, codex: FakeCodex, tmp_path: Path
) -> None:
    link = tmp_path / "registered"
    link.mkdir()
    world.services.projects.register(str(link))
    link.rename(tmp_path / "original")
    outside = tmp_path / "outside"
    outside.mkdir()
    _link_directory(link, outside)
    codex.args.update(workspace=str(link))
    async with running_studio(world, CODEX) as studio, studio.client() as client:
        base = f"/dev-agent/{world.workspace_id}/codex"
        parent = await new_session(client, base)
        stream = studio.stream(f"{base}/api/sessions/{parent}/messages", _message())
        await asyncio.wait_for(stream.start(), 15)
        result = _delegation_events(stream.events)[0]
        assert result["is_error"] and "real path" in result["content"]
        assert len(codex.threads) == 1


@pytest.mark.parametrize("redirect", ["inside", "outside", "missing"])
async def test_worktree_subdirectory_cannot_redirect_the_review(
    world: World, codex: FakeCodex, repo: Path, git: str, redirect: str
) -> None:
    services = world.services
    services.projects = ProjectService(services.state, services.events, git=git)
    project = services.projects.register(str(repo))
    worktree = await services.projects.add_worktree(project.id, "review", new_branch=True)
    services.projects.unregister(project.id)
    (repo / "linked").mkdir()
    services.projects.register(str(repo / "linked"))
    target = Path(worktree.path)
    if redirect != "missing":
        destination = (target if redirect == "inside" else repo.parent) / "other"
        destination.mkdir()
        target = target / "linked"
        _link_directory(target, destination)
    codex.args.update(workspace=str(target))
    async with running_studio(world, CODEX) as studio, studio.client() as client:
        base = f"/dev-agent/{world.workspace_id}/codex"
        parent = await new_session(client, base)
        stream = studio.stream(f"{base}/api/sessions/{parent}/messages", _message())
        await asyncio.wait_for(stream.start(), 15)
        result = _delegation_events(stream.events)[0]
        expected = "subdirectory is missing" if redirect == "missing" else "real path"
        assert result["is_error"] and expected in result["content"]
        assert len(codex.threads) == 1


async def test_review_rejects_mixed_unregistered_and_escaping_paths(
    world: World, codex: FakeCodex
) -> None:
    current = Path(world.workspace_path)
    other = current.parent / "other"
    other.mkdir()
    world.services.projects.register(str(other))
    nested = other / "nested"
    nested.mkdir()
    world.services.projects.register(str(nested))
    local_nested = current / "nested"
    local_nested.mkdir()
    world.services.projects.register(str(local_nested))
    codex.parent_calls = [
        ("delegate_task", {"instruction": OBJECTIVE, **fields})
        for fields in [
            {"references": [str(other / "a"), str(current / "b")]},
            {"references": [str(other / "a"), str(nested / "b")]},
            {"references": [str(nested / "b"), str(other / "a")]},
            {"references": [str(local_nested / "x"), "nested/y"]},
            {"references": ["a", "nested/y"]},
            {"workspace": str(other), "references": ["../proj/b"]},
            {"workspace": str(other.parent)},
            {"workspace": "../other"},
        ]
    ]
    async with running_studio(world, CODEX) as studio, studio.client() as client:
        base = f"/dev-agent/{world.workspace_id}/codex"
        parent = await new_session(client, base)
        stream = studio.stream(
            f"{base}/api/sessions/{parent}/messages",
            _message(client_context={"allow_local_delegation": True}),
        )
        await asyncio.wait_for(stream.start(), 10)
        results = _delegation_events(stream.events)
        assert len(results) == len(codex.parent_calls)
        assert all(result["is_error"] for result in results)
        assert len(codex.threads) == 1


@pytest.mark.parametrize("mount", ["agent", "dev-agent"])
@pytest.mark.parametrize("worker_model", [SOL, ASTRA])
async def test_codex_native_worker_config_and_reported_models(
    world: World, codex: FakeCodex, mount: str, worker_model: str
) -> None:
    codex.native_tasks = ["Update history UI", "Adjust run timeout"]
    codex.first_native_model = worker_model
    async with running_studio(world, CODEX) as studio, studio.client() as client:
        base = f"/{mount}/{world.workspace_id}/codex"
        path = f"{base}/api/sessions/{await new_session(client, base)}"
        body = _message()
        if worker_model == ASTRA:
            body["content"] = "Use Astra only for the history UI. Also adjust the run timeout."
        stream = studio.stream(path + "/messages", body)
        await asyncio.wait_for(stream.start(), 10)
        assert stream.events[-1]["type"] == "run_completed", stream.text
        ((thread, params),) = codex.threads
        assert params["config"]["agents.max_concurrent_threads_per_session"] == 3
        assert "spawn_agent" in params["developerInstructions"]
        hint = codex.teams[thread]["multi_agent_mode_hint_text"]
        assert "proactively use spawn_agent" in hint
        assert "model=gpt-6.3-astra" in hint
        assert codex.turns[0][2]["model"] == SOL
        assert "only when this request includes Studio's team instructions" in hint
        assert "Agent team for this request only" not in str(codex.turns[0][1])
        assert codex.turns[0][2]["effort"] == "high"
        updates = [e["subagent"] for e in stream.events if e["type"] == "subagent_updated"]
        assert [u["status"] for u in updates] == [
            "running",
            "running",
            "running",
            "completed",
            "completed",
        ]
        saved = (await client.get(path)).json()["subagents"]
        assert {u["label"]: u["instruction"] for u in saved} == {
            "/root/ui": "Update history UI",
            "Adjust run timeout": "Adjust run timeout",
        }
        assert {u["label"]: u["model"] for u in saved} == {
            "/root/ui": worker_model,
            "Adjust run timeout": SOL,
        }
        assert all(u["source"] == "codex" and u["status"] == "completed" for u in saved)


async def test_codex_concurrency_is_applied_per_thread_on_shared_client(
    world: World, codex: FakeCodex
) -> None:
    codex.native_tasks = ["Inspect workspace"]
    key = "agents.max_concurrent_threads_per_session"
    async with running_studio(world, CODEX) as studio, studio.client() as client:
        base = f"/agent/{world.workspace_id}/codex"
        first, second = await new_session(client, base), await new_session(client, base)
        for session, limit in [(first, 1), (second, 8), (first, 5)]:
            body = _message(client_context={"max_subagents": limit})
            stream = studio.stream(f"{base}/api/sessions/{session}/messages", body)
            await asyncio.wait_for(stream.start(), 10)
            assert stream.events[-1]["type"] == "run_completed", stream.text
            assert codex.threads[-1][1]["config"][key] == limit


async def test_codex_teams_use_only_native_parallelism_and_reload_setting(
    world: World, codex: FakeCodex
) -> None:
    codex.native_tasks = ["Investigate history", "Propose timeout changes", "Inspect file drop"]
    async with running_studio(world, CODEX) as studio, studio.client() as client:
        base = f"/agent/{world.workspace_id}/codex"
        parent = await new_session(client, base)
        path = f"{base}/api/sessions/{parent}"
        body = _message(content="@team Inspect files", client_context={"agent_team": True})
        stream = studio.stream(path + "/messages", body)
        await asyncio.wait_for(stream.start(), 15)
        assert stream.events[-1]["type"] == "run_completed", stream.text
        ((thread, params),) = codex.threads
        hint = codex.teams[thread]["multi_agent_mode_hint_text"]
        typed = str(codex.turns[0][1])
        assert "Agent team for this request only" in typed
        assert all(role in typed for role in ("scout", "planner", "worker", "reviewer"))
        assert "wait_agent" in hint and "fork_turns=none" in hint
        assert "delegate_parallel" not in params["developerInstructions"]
        assert {"delegate_parallel", "delegate_chain"}.isdisjoint(
            tool["name"] for tool in params["dynamicTools"]
        )
        codex.native_tasks = []
        codex.parent_calls = [("terminal_list", {})]
        (world.data_dir / "providers.yaml").write_text(
            "auto_delegate: false\n" + CODEX, encoding="utf-8"
        )
        next_parent = await new_session(client, base)
        stream = studio.stream(f"{base}/api/sessions/{next_parent}/messages", _message())
        await asyncio.wait_for(stream.start(), 10)
        assert stream.events[-1]["type"] == "run_completed", stream.text
        assert len(codex.threads) == 2
        params = codex.threads[-1][1]
        assert codex.teams[codex.threads[-1][0]] is False
        assert "delegate_parallel" not in params["developerInstructions"]
        assert "delegate_parallel" not in {t["name"] for t in params["dynamicTools"]}


async def test_studio_codex_child_is_isolated_and_persisted(world: World, codex: FakeCodex) -> None:
    (Path(world.workspace_path) / "review.log").write_text(RAW_LOG)
    codex.child_read_log = True
    codex.child_shell_commands = 1
    blocked = [
        "host_exec_command",
        "fs_read",
        "fs_write",
        "terminal_run",
        "disk_inventory",
        "qa_run_fixture",
        "delegate_task",
    ]
    codex.child_calls = [(name, {}) for name in blocked]
    async with running_studio(world, CODEX) as studio, studio.client() as client:
        base = f"/agent/{world.workspace_id}/codex"
        runtime_info = (await client.get(base + "/api/runtime")).json()
        assert runtime_info["catalog"]["models"][0]["id"] == SOL, runtime_info
        parent = await new_session(client, base)
        parent_path = f"{base}/api/sessions/{parent}"
        stream = studio.stream(parent_path + "/messages", _message())
        await asyncio.wait_for(stream.start(), 10)
        assert stream.status == 200 and stream.events[-1]["type"] == "run_completed", stream.text
        result = _delegation_result(stream.events)
        assert result["run_status"] == "completed" and result["model_summary"] == REPORT
        assert RAW_LOG not in stream.text
        child_id = result["child_session_id"]
        updates = [e["subagent"] for e in stream.events if e["type"] == "subagent_updated"]
        assert [(u["source"], u["id"], u["status"]) for u in updates] == [
            ("codex_delegation", child_id, "running"),
            ("codex_delegation", child_id, "completed"),
        ]
        (parent_thread, _, _), (child_thread, prompt, _) = codex.turns
        assert parent_thread != child_thread
        assert prompt == OBJECTIVE + '\n\nReferences: ["review.log"]'
        params = dict(codex.threads)[child_thread]
        assert params["ephemeral"] and "isolatedDynamicTools" not in params
        assert "baseInstructions" not in params and "environments" not in params
        assert "native shell" in params["developerInstructions"]
        assert params["sandbox"] == "read-only" and params["approvalPolicy"] == "never"
        assert params["model"] == SOL
        assert params["config"] == {"mcp_servers.external.enabled": False}
        assert params["dynamicTools"] == []
        assert "fs_" not in params["developerInstructions"]
        assert all(not codex.replies[child_thread, t]["success"] for t in blocked)

    # Recreate the app and its runtimes to ensure the transcript is stored on disk.
    async with running_studio(world, CODEX) as studio, studio.client() as client:
        saved = (await client.get(parent_path)).json()
        assert saved["subagents"][0]["id"] == child_id
        assert saved["subagents"][0]["status"] == "completed"
        assert saved["subagents"][0]["instruction"] == OBJECTIVE
        assert saved["subagents"][0]["model"] == SOL
        history = await client.get(f"{base}/api/sessions")
        assert history.status_code == 200
        assert [session["id"] for session in history.json()["sessions"]] == [parent]
        path = f"{base}/api/sessions/{child_id}"
        child = (await client.get(path)).json()
        assert child["delegation"] == {
            "parent_session_id": parent,
            "parent_run_id": stream.events[0]["run_id"],
            "parent_call_id": _delegation_events(stream.events)[0]["call_id"],
            "child_run_id": result["child_run_id"],
            "target": None,
        }
        assert RAW_LOG in json.dumps(child["messages"])
        assert (await client.post(path + "/messages", json=_message())).status_code == 501
        assert (
            await client.post(path + "/compact", json={"options": {"model": SOL}})
        ).status_code == 501
        assert (await client.delete(path)).status_code == 204


@pytest.mark.parametrize(
    ("target", "allowed", "decision", "error"),
    [
        ("Lab Analyzer", True, "allow", None),
        ("local", True, "deny", "did not approve"),
        ("local", False, None, "explicit permission"),
        ("codex", True, None, "registered Local LLM"),
        ("disabled", True, None, "registered Local LLM"),
        ("invalid", True, None, "registered Local LLM"),
    ],
)
async def test_codex_to_local_requires_current_permission_and_approval(
    world: World,
    codex: FakeCodex,
    target: str,
    allowed: bool,
    decision: Literal["allow", "deny"] | None,
    error: str | None,
) -> None:
    _fixtures(world)
    codex.args.update(target=target, references=["smart_fixtures.json"])
    async with (
        _model_server(world, model_id="default-model") as requests,
        running_studio(world, CODEX_WITH_LOCAL) as studio,
        studio.client() as client,
    ):
        base = f"/agent/{world.workspace_id}/codex"
        parent = await new_session(client, base)
        path = f"{base}/api/sessions/{parent}"
        stream = studio.stream(
            path + "/messages",
            _message(
                content=(
                    f"Delegate the fixture review to {target}. {PARENT_CONTEXT}"
                    if allowed
                    else f"Can {target} review this? {PARENT_CONTEXT}"
                ),
                client_context={"allow_local_delegation": allowed},
            ),
        )
        task = stream.start()
        if decision is not None:
            approval = await _wait_for_approval(stream)
            assert json.loads(approval["details"])["target"] == "local"
            assert requests == []
            await _answer_approval(client, path, approval, decision=decision)
        await asyncio.wait_for(task, 10)
        assert stream.status == 200 and stream.events[-1]["type"] == "run_completed", stream.text
        if error:
            (result,) = _delegation_events(stream.events)
            assert result["is_error"] and error in result["content"]
            assert requests == []
            assert not any(e["type"] == "subagent_updated" for e in stream.events)
            return

        result = _delegation_result(stream.events)
        assert result["status"] == "passed" and result["target"] == "local"
        assert [request["model"] for request in requests] == ["default-model", "default-model"]
        assert {entry["function"]["name"] for entry in requests[0]["tools"]} == (
            READ_TOOLS | {"qa_run_fixture"}
        )
        assert PARENT_CONTEXT not in json.dumps(requests)
        child_path = f"/api/sessions/{result['child_session_id']}"
        child = (await client.get(base + child_path)).json()
        assert child["delegation"]["parent_session_id"] == parent
        assert (
            await client.get(f"/agent/{world.workspace_id}/local{child_path}")
        ).status_code == 404
        switched = f"/agent/{world.workspace_id}/local{child_path}"
        assert (
            await client.get(switched, headers={"X-Studio-Parent-Session": "other"})
        ).status_code == 404
        recording = await client.get(switched, headers={"X-Studio-Parent-Session": parent})
        assert recording.json() == child
        other = Path(world.workspace_path).parent / "other"
        other.mkdir()
        project = world.services.projects.register(str(other))
        other_base = f"/agent/{workspace_id_for(project.path)}/codex"
        assert (await client.get(other_base + child_path)).status_code == 404
        # The previously approved permission does not carry forward on this thread.
        follow_up = studio.stream(path + "/messages", _message())
        await asyncio.wait_for(follow_up.start(), 10)
        assert "explicit permission" in _delegation_events(follow_up.events)[0]["content"]
        assert len(requests) == 2


@pytest.mark.parametrize("mount", ["agent", "dev-agent"])
async def test_codex_parent_and_child_can_read_past_fifty_calls(
    world: World, codex: FakeCodex, mount: str
) -> None:
    codex.child_shell_commands = 51
    codex.parent_shell_commands = 51
    async with running_studio(world, CODEX) as studio, studio.client() as client:
        base = f"/{mount}/{world.workspace_id}/codex"
        session = await new_session(client, base)
        stream = studio.stream(f"{base}/api/sessions/{session}/messages", _message())
        await asyncio.wait_for(stream.start(), 20)
        assert stream.events[-1]["type"] == "run_completed"
        result = _delegation_result(stream.events)
        assert result["run_status"] == "completed"
        child = (await client.get(f"{base}/api/sessions/{result['child_session_id']}")).json()
        names = [m["tool_name"] for m in child["messages"] if m["role"] == "tool"]
        assert names == ["codex_shell"] * 51
        assert len(codex.turns) == 2
        completed = [e["tool_name"] for e in stream.events if e["type"] == "tool_call_completed"]
        assert completed == ["codex_shell"] * 51 + ["delegate_task"]


@pytest.mark.parametrize("mount", ["agent", "dev-agent"])
async def test_codex_can_use_studio_tools_past_fifty_calls(
    world: World, codex: FakeCodex, mount: str
) -> None:
    codex.parent_calls = [("terminal_list", {})] * 51
    async with running_studio(world, CODEX) as studio, studio.client() as client:
        base = f"/{mount}/{world.workspace_id}/codex"
        session = await new_session(client, base)
        stream = studio.stream(f"{base}/api/sessions/{session}/messages", _message())
        await asyncio.wait_for(stream.start(), 20)
        assert stream.events[-1]["type"] == "run_completed", stream.events[-1]
        calls = [e for e in stream.events if e["type"] == "tool_call_completed"]
        assert len(calls) == 51
        assert all(e["tool_name"] == "terminal_list" and not e["is_error"] for e in calls)


async def test_dev_codex_can_use_studio_tools_after_fifty_native_commands(
    world: World, codex: FakeCodex
) -> None:
    codex.parent_shell_commands = 50
    codex.parent_calls = [("terminal_list", {})]
    async with running_studio(world, CODEX) as studio, studio.client() as client:
        base = f"/dev-agent/{world.workspace_id}/codex"
        session = await new_session(client, base)
        stream = studio.stream(f"{base}/api/sessions/{session}/messages", _message())
        await asyncio.wait_for(stream.start(), 10)
        assert stream.events[-1]["type"] == "run_completed"
        tools = [e["tool_name"] for e in stream.events if e["type"] == "tool_call_completed"]
        assert tools == ["codex_shell"] * 50 + ["terminal_list"]


@pytest.mark.parametrize("mount", ["agent", "dev-agent"])
async def test_codex_choice_popup_round_trip(world: World, codex: FakeCodex, mount: str) -> None:
    title = '배포할까요?"="예", "어디서 빌드할까요?'
    codex.question = {"title": title, "options": ["로컬", "WSL"]}
    async with running_studio(world, CODEX) as studio, studio.client() as client:
        base = f"/{mount}/{world.workspace_id}/codex"
        session = await new_session(client, base)
        path = f"{base}/api/sessions/{session}"
        call = studio.stream(f"{path}/messages", _message(user_input=True))
        task = call.start()
        await call.wait_for("user_input_requested")
        event = next(e for e in call.events if e["type"] == "user_input_requested")
        assert event["tool_name"] == "AskUserQuestion"
        question = event["request"]["questions"][0]
        assert question["question"] == title
        assert [o["label"] for o in question["options"]] == ["로컬", "WSL"]
        answer = await client.post(
            f"{path}/runs/{event['run_id']}/inputs/{event['request_id']}",
            json={"action": "answer", "answers": {title: "WSL"}},
        )
        assert answer.status_code == 204
        await asyncio.wait_for(task, 10)
        assert call.events[-1]["type"] == "run_completed"
        assert title not in "".join(e["text"] for e in call.events if e["type"] == "text_delta")
        ((thread, params),) = codex.threads
        assert params["config"]["features.default_mode_request_user_input"] is True
        assert params["config"]["mcp_servers.external.enabled"] is False
        assert "request_user_input_async" in params["developerInstructions"]
        assert [(t, p["model"]) for t, _, p in codex.turns] == [(thread, SOL), (thread, SOL)]
        completed = next(e for e in call.events if e["type"] == "tool_call_completed")
        assert completed["content"] == codex.turns[1][1]
        assert json.loads(codex.turns[1][1]) == {
            "answers": [{"assistant_question": title, "user_answer": "WSL"}]
        }


@pytest.mark.parametrize("mount", ["agent", "dev-agent"])
async def test_codex_workspace_fixes_native_access_and_can_select_astra(
    world: World, codex: FakeCodex, mount: str
) -> None:
    async with running_studio(world, CODEX) as studio, studio.client() as client:
        base = f"/{mount}/{world.workspace_id}/codex"
        catalog = (await client.get(f"{base}/api/runtime")).raise_for_status().json()["catalog"]
        assert {model["id"] for model in catalog["models"]} == {SOL, ASTRA}
        assert catalog["defaults"]["model"] == SOL
        assert catalog["defaults"]["effort"] == "high"
        assert catalog["defaults"].get("permission_mode") is None
        assert catalog["permission_modes"] == []
        session = await new_session(client, base)
        path = f"{base}/api/sessions/{session}/messages"

        for mode in ("default", "plan", "bypassPermissions"):
            stale = {"content": "old client", "options": {"model": SOL, "permission_mode": mode}}
            assert (await client.post(path, json=stale)).status_code == 422
        native = studio.stream(path, {"content": "Work locally", "options": {"model": ASTRA}})
        await asyncio.wait_for(native.start(), 10)
        assert native.events[-1]["type"] == "run_completed"
        parent_id, parent_params = codex.threads[0]
        assert (parent_params["sandbox"], parent_params["approvalPolicy"]) == (
            "danger-full-access",
            "never",
        )
        assert parent_params["model"] == ASTRA
        assert "environments" not in parent_params
        assert not any(t["name"].startswith("fs_") for t in parent_params["dynamicTools"])

        grouped = studio.stream(
            path,
            {
                "content": "Work on the target group",
                "options": {"model": ASTRA},
                "client_context": {
                    "target_group": {
                        "name": "Lab",
                        "environments": [{"id": "wsl:Ubuntu", "version": None}],
                        "consoles": [],
                    }
                },
            },
        )
        await asyncio.wait_for(grouped.start(), 10)
        (grouped_id, grouped_params) = next(
            row for row in codex.threads[1:] if row[0].startswith("parent-")
        )
        assert grouped_id != parent_id
        group_input = codex.turns[-1][1]
        if mount == "agent":
            assert "Selected target group (1 targets): Lab" in group_input
        else:
            assert "Target groups are unavailable in Dev Studio" in group_input
        assert grouped_params["sandbox"] == "read-only"
        assert grouped_params["environments"] == []
        assert (
            "no host tools for direct workspace file access"
            in grouped_params["developerInstructions"]
        )
        assert not any(t["name"].startswith("fs_") for t in grouped_params["dynamicTools"])
        assert "unavailable for target groups" in _delegation_events(grouped.events)[0]["content"]

        codex.parent_model_override = SOL
        turns_before = len(codex.turns)
        fresh_session = await new_session(client, base)
        mismatch = studio.stream(
            f"{base}/api/sessions/{fresh_session}/messages",
            {
                "content": "Do not fall back",
                "options": {"model": ASTRA},
            },
        )
        await asyncio.wait_for(mismatch.start(), 10)
        assert mismatch.events[-1]["type"] == "run_failed"
        assert len(codex.turns) == turns_before


@pytest.mark.parametrize(
    "mismatch",
    [
        "missing-request",
        "wrong-request",
        "persistent",
        "sandbox",
        "network",
        "child-model",
        "unsupported-cli",
    ],
)
async def test_codex_delegation_fails_closed(
    world: World, codex: FakeCodex, mismatch: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    codex.ephemeral = mismatch != "persistent"
    codex.child_network = mismatch == "network"
    if mismatch == "sandbox":
        codex.child_sandbox = "dangerFullAccess"
    if mismatch == "child-model":
        codex.child_model = "wrong-model"
    elif mismatch == "unsupported-cli":
        monkeypatch.setattr(hub, "find_system_cli", lambda: None)
    body = _message()
    if mismatch == "missing-request":
        del body["options"]
    elif mismatch == "wrong-request":
        body["options"]["model"] = "wrong-model"
    async with running_studio(world, CODEX) as studio, studio.client() as client:
        base = f"/agent/{world.workspace_id}/codex"
        parent = await new_session(client, base)
        stream = studio.stream(f"{base}/api/sessions/{parent}/messages", body)
        await asyncio.wait_for(stream.start(), 10)
        if mismatch.endswith("request"):
            assert stream.status == 422 and codex.turns == []
        elif mismatch == "unsupported-cli":
            assert "unknown tool" in _delegation_events(stream.events)[0]["content"]
            ((thread, params),) = codex.threads
            assert thread == "parent-0"
            assert all(tool["name"] != "delegate_task" for tool in params["dynamicTools"])
            assert "delegate_task" not in params["developerInstructions"]
        else:
            assert _delegation_result(stream.events)["run_status"] == "failed"
            assert [thread for thread, _, _ in codex.turns] == ["parent-0"]


@pytest.mark.parametrize("child_kind", ["codex", "local"])
async def test_reconnect_and_cancel_joins_the_child_and_tool(
    world: World,
    codex: FakeCodex,
    monkeypatch: pytest.MonkeyPatch,
    child_kind: str,
) -> None:
    started, finished = Event(), Event()
    original_fixture = qa._run_fixture

    def fixture(root: qa.WorkspaceRoot, manifest: str, stop: Event) -> qa.VerificationEvidence:
        started.set()
        try:
            assert stop.wait(10)
            return original_fixture(root, manifest, stop)
        finally:
            finished.set()

    local = child_kind == "local"
    async with AsyncExitStack() as stack:
        if local:
            _fixtures(world)
            monkeypatch.setattr(qa, "_run_fixture", fixture)
            codex.args.update(target="local", references=["smart_fixtures.json"])
            await stack.enter_async_context(_model_server(world, model_id="default-model"))
        else:
            codex.pause_child = True
            started, finished = codex.child_waiting, codex.child_interrupted
        studio = await stack.enter_async_context(
            running_studio(world, CODEX_WITH_LOCAL if local else CODEX)
        )
        client = await stack.enter_async_context(studio.client())
        base = f"/agent/{world.workspace_id}/codex"
        parent = await new_session(client, base)
        path = f"{base}/api/sessions/{parent}"
        stream = studio.stream(
            path + "/messages",
            _message(reconnect=True, client_context={"allow_local_delegation": local}),
        )
        task = stream.start()
        if local:
            await _answer_approval(client, path, await _wait_for_approval(stream))
        assert await asyncio.to_thread(started.wait, 10)
        await stream.wait_for("subagent_updated")
        child_id = next(
            e["subagent"]["id"] for e in stream.events if e["type"] == "subagent_updated"
        )
        child_path = f"{base}/api/sessions/{child_id}"
        parent_run = stream.events[0]["run_id"]
        stream.disconnect()
        await asyncio.wait_for(task, 10)

        async with studio.client() as reconnected:
            response = await reconnected.get(path + "/run")
            assert response.json()["run"]["run_id"] == parent_run
            child = (await reconnected.get(child_path)).json()
            assert child["delegation"]["parent_run_id"] == parent_run and child["messages"]
            assert (await reconnected.post(child_path + "/cancel")).json() == {"cancelled": False}
            assert (await reconnected.delete(child_path)).status_code == 501
            assert not finished.is_set()
            resumed = studio.stream(f"{path}/runs/{parent_run}/events", {})
            resumed.scope["method"] = "GET"
            resumed_task = resumed.start()
            await resumed.wait_for("subagent_updated")
            response = await reconnected.post(path + "/cancel")
            assert response.json() == {"cancelled": True} and finished.is_set()
            await asyncio.wait_for(resumed_task, 10)
            assert resumed.events[-1]["type"] == "run_cancelled"

        parent_record = (await client.get(path)).json()
        assert parent_record["subagents"][0]["status"] == "stopped"
        child_result = next(
            json.loads(msg["content"])
            for msg in parent_record["messages"]
            if msg["role"] == "tool"
            and msg["tool_call_id"] == child["delegation"]["parent_call_id"]
        )
        assert (
            child_result["run_status"] == "cancelled"
            and child_result["child_session_id"] == child_id
        )
        assert (await client.get(child_path)).json()["delegation"] == child["delegation"]
        # Catalog clients may stay idle, but both model streams had their SDK clients closed.
        used = [client for client in codex.clients if client.turn_start.called]
        assert len(used) == (1 if local else 2) and all(client.close.called for client in used)
