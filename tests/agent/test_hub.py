"""AgentHub와 `/agent` 디스패처: 실제 앱 팩토리·인증을 거친 HTTP 요청으로 검증한다.

LLM은 `MockLLMProvider`로 바꾼다(`builds`). 마지막 두 테스트만 agent-loom의 실제 조립 함수를 쓴다.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import threading
from collections.abc import AsyncIterator, Iterable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, cast
from unittest.mock import AsyncMock, Mock

import agent_claude
import httpx
import httpx2
import pytest
from agent_claude import AccountStatus, CliAccountProbe, CliStatus, CliVerifier
from agent_claude import _catalog_state as claude_catalog
from agent_claude import _client as claude_client
from agent_claude._models import DiscoveredModels
from agent_core import Session
from agent_core.llm import LLMRequest, LLMStreamEvent
from agent_core.session.models import ProviderContinuation
from agent_core.steering import RunSteering
from agent_core.testing import MockLLMProvider, text_response, tool_call_response
from agent_openai import OpenAICompatibleProvider
from agent_server.composition import ComposedService
from claude_agent_sdk import ClaudeAgentOptions, ClaudeSDKClient, Transport

from ssd_studio.agent import hub as hub_module
from ssd_studio.agent.hub import MAX_STEPS, AgentApp, AgentHub, provider_settings
from ssd_studio.agent.mount import (
    CREDENTIAL_ENV,
    STUDIO_PRINCIPAL,
    AgentDispatcher,
    KeyProtection,
    StudioAuthenticator,
)
from ssd_studio.agent.prompt import load_prompt
from ssd_studio.agent.providers import (
    ClaudeProvider,
    CodexProvider,
    LocalProvider,
    OpenAIProvider,
    ProviderCatalog,
    parse_providers,
)
from ssd_studio.agent.scope import WorkspaceScope
from ssd_studio.agent.worktree_runs import Checkout, WorktreeRuns, checkout_command
from ssd_studio.api.auth import StudioAuth
from ssd_studio.errors import ConflictError, InvalidRequestError, NotFoundError, UnavailableError
from ssd_studio.models import CommandResult, Workspace

from .conftest import PORT, PROVIDERS_YAML, FakeBuilds, StreamingCall, Studio, World, running_studio

TWO_PROVIDERS = """\
providers:
  - {id: a, kind: openai, base_url: "http://127.0.0.1:9/v1", model: m, no_api_key: true}
  - {id: b, kind: openai, base_url: "http://127.0.0.1:9/v1", model: m, no_api_key: true}
"""


async def test_worktree_proof_timeout_releases_tool_event(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    [source] = await world.services.projects.workspaces(world.project.id)
    cancelled = asyncio.Event()
    release = asyncio.Event()

    async def stalled(*args):
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()
            await release.wait()

    monkeypatch.setattr(world.services.projects, "worktree_by_root", stalled)
    monkeypatch.setattr("ssd_studio.agent.worktree_runs._PROOF_TIMEOUT", 0.01)
    runs = WorktreeRuns(source, world.services)
    runs.start("session", "run", frozenset({source.id}))
    event = {"run_id": "run", "call_id": "c", "tool_name": "Bash"}
    start = dict(event, type="tool_call_started", arguments='{"command":"git worktree add ../one"}')
    done = dict(event, type="tool_call_completed", content="", is_error=False)
    await runs._frame(json.dumps(start).encode(), starting=True)
    try:
        await asyncio.wait_for(runs._frame(json.dumps(done).encode(), starting=True), 2)
        await asyncio.wait_for(cancelled.wait(), 2)
        assert runs._proofs and runs.get("session", "run") is None
    finally:
        release.set()
        await asyncio.gather(*runs._proofs, return_exceptions=True)
    assert not runs._proofs and runs.get("session", "run") is None


def make_hub(world: World, yaml: str, *, max_apps: int = 8) -> AgentHub:
    world.data_dir.mkdir(parents=True, exist_ok=True)
    path = world.data_dir / "providers.yaml"
    path.write_text(yaml, encoding="utf-8")
    return AgentHub(
        world.services,
        data_dir=world.data_dir,
        authenticator=StudioAuthenticator(StudioAuth(port=PORT)),
        providers=ProviderCatalog(path),
        max_apps=max_apps,
    )


async def finished(slot: AgentApp) -> None:
    """앱 정리는 전용 Task가 한다. 그 Task가 끝나기를 기다린다."""
    assert slot.worker is not None
    await asyncio.wait_for(slot.worker, 5)


async def new_session(client: httpx.AsyncClient, base: str) -> str:
    response = await client.post(f"{base}/api/sessions")
    assert response.status_code == 201, response.text
    return response.json()["id"]


# --- Run 전체 흐름 ---


def test_worktree_match_uses_explicit_local_paths(tmp_path: Path) -> None:
    root = tmp_path / "project"
    expected = Checkout(tmp_path / "my tree", "feature/x")
    shell = "powershell.exe -Command \"git worktree add -b feature/x '../my tree' HEAD\""
    assert checkout_command("codex_shell", {"command": shell}, root) == expected
    quoted = 'git worktree add "../one\'"'
    assert checkout_command("bash", {"command": quoted}, root) == Checkout(
        tmp_path / "one'", "one'"
    )
    assert checkout_command("bash", {"command": shell, "run_in_background": True}, root) is None
    for args, branch, ref in [
        ("../linked", "linked", None),
        ("../linked feature/x", "feature/x", "feature/x"),
        ("--detach ../linked", None, None),
    ]:
        assert checkout_command("bash", {"command": f"git worktree add {args}"}, root) == Checkout(
            tmp_path / "linked", branch, ref
        )
    assert (
        checkout_command(
            "bash",
            {
                "command": 'git -C .. worktree add -b feature/x "my tree"',
                "cwd": str(root),
            },
            root,
        )
        == expected
    )
    for tool, command in [
        ("terminal_run", "git worktree add ../ambiguous"),
        ("Bash", "echo git worktree add ../linked"),
        ("Bash", 'echo /bin/bash -c "git worktree add ../linked"'),
        ("Bash", 'echo ok && /bin/bash -c "git worktree add ../linked"'),
        ("Bash", "git worktree add $HOME/linked"),
        ("Bash", 'git worktree add -b two "../my tree"-2'),
        ("Bash", "git -C ~/repo worktree add --detach ../linked HEAD"),
        ("Bash", "git worktree add ../linked && git status"),
        ("codex_shell", "git worktree list"),
    ]:
        assert checkout_command(tool.lower(), {"command": command}, root) is None


@pytest.mark.parametrize("replayed", [None, "one", "two"])
@pytest.mark.parametrize(
    "second", ["add ../two", "add ../one", 'add "../one"-2', '"add" "../two"-2']
)
async def test_worktree_follow_rejects_multiple_parallel_checkouts(
    world: World, monkeypatch: pytest.MonkeyPatch, replayed: str | None, second: str
) -> None:
    [source] = await world.services.projects.workspaces(world.project.id)
    targets = [
        source.model_copy(update={"id": name, "kind": "worktree", "branch": name})
        for name in ("one", "two")
    ]
    lookup = AsyncMock(side_effect=targets)
    monkeypatch.setattr(world.services.projects, "worktree_by_root", lookup)
    runs = WorktreeRuns(source, world.services)
    runs.start("session", "run", frozenset({source.id}))

    async def emit(kind: str, **data: object) -> None:
        frame = json.dumps({"type": kind, "run_id": "run", **data})
        await runs._frame(frame.encode(), starting=data.get("call_id") != replayed)

    for name, args in (("one", "add ../one"), ("two", second)):
        if name == replayed:
            args = args.replace(" ", " --detach ", 1)
        await emit(
            "tool_call_started",
            call_id=name,
            tool_name="Bash",
            arguments=json.dumps({"command": f"git worktree {args}"}),
        )
    await emit("tool_call_completed", call_id="one", content="", is_error=False)
    assert bool(runs.get("session", "run")) == (replayed != "one")
    await emit("tool_call_completed", call_id="one", content="", is_error=False)
    assert lookup.await_count == (0 if replayed == "one" else 1)
    await emit("tool_call_completed", call_id="two", content="", is_error=False)
    await emit("run_completed")
    assert lookup.await_count <= 1
    assert runs.get("session", "run") is None


async def test_worktree_replay_ignores_invalid_tool_arguments(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    [source] = await world.services.projects.workspaces(world.project.id)
    runs = WorktreeRuns(source, world.services)
    runs.start("s", "r")
    get_environment = Mock()
    monkeypatch.setattr(world.services.environments, "get", get_environment)
    target = source.model_copy(update={"id": "ok", "kind": "worktree", "branch": "ok"})
    monkeypatch.setattr(world.services.projects, "worktree_by_root", AsyncMock(return_value=target))
    event = {
        "type": "tool_call_started",
        "run_id": "r",
        "tool_name": "exec_command",
    }
    for i, arguments in enumerate(
        [
            '{"command": "git worktree add',
            "[" * 2000,
            '{"command":"git worktree add ../w","environment_id":null}',
        ]
    ):
        event.update(call_id=str(i), arguments=arguments)
        await runs._frame(json.dumps(event).encode(), starting=False)
    get_environment.assert_not_called()
    assert runs.get("s", "r") is None
    event.update(call_id="ok", tool_name="Bash", arguments='{"command":"git worktree add ../ok"}')
    await runs._frame(json.dumps(event).encode(), starting=False)
    completed = dict(event, type="tool_call_completed", is_error=False, content="")
    await runs._frame(json.dumps(completed).encode(), starting=False)
    assert runs.get("s", "r") is not None


@pytest.mark.parametrize("first,failed", [(True, False), (False, False), (False, True)])
@pytest.mark.parametrize("relative", [True, False])
@pytest.mark.parametrize("bound", [True, False])
async def test_unverified_terminal_add_cannot_select_a_worktree(
    world: World,
    monkeypatch: pytest.MonkeyPatch,
    first: bool,
    failed: bool,
    relative: bool,
    bound: bool,
) -> None:
    [source] = await world.services.projects.workspaces(world.project.id)
    world.terminals.add("t1", workspace_id=source.id if bound else None, title="git")
    target = source.model_copy(update={"id": "one", "kind": "worktree", "branch": "one"})
    monkeypatch.setattr(world.services.projects, "worktree_by_root", AsyncMock(return_value=target))
    runs = WorktreeRuns(source, world.services)
    runs.start("s", "r")

    async def emit(kind: str, call_id: str, **data: object) -> None:
        event = {"type": kind, "run_id": "r", "call_id": call_id, **data}
        await runs._frame(json.dumps(event).encode(), starting=True)

    await emit(
        "tool_call_started",
        "a",
        tool_name="Bash",
        arguments=json.dumps({"command": "git worktree add ../one"}),
    )
    root = Path(source.path).parent / "two"
    args = "../two" if relative else f'--no-track -b feat "{root}" origin/main'
    await emit(
        "tool_call_started",
        "b",
        tool_name="terminal_run",
        arguments=json.dumps({"terminal_id": "t1", "command": f"git worktree add {args}"}),
    )
    for call_id in "ba" if first else "ab":
        code = 1 if failed and call_id == "b" else 0
        await emit(
            "tool_call_completed",
            call_id,
            is_error=False,
            content=f"Target: shell [local]\nExit code: {code}",
        )
    assert bool(runs.get("s", "r")) == failed


@pytest.mark.parametrize("case", ["gap", "overlap", "closed_terminal"])
async def test_worktree_follow_requires_continuous_unique_evidence(
    world: World, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    [source] = await world.services.projects.workspaces(world.project.id)
    runs = WorktreeRuns(source, world.services)
    target = source.model_copy(update={"id": "new", "kind": "worktree", "branch": "one"})
    started = asyncio.Event()
    release = asyncio.Event()

    async def lookup(*_: object) -> Workspace:
        started.set()
        await release.wait()
        return target

    monkeypatch.setattr(world.services.projects, "worktree_by_root", lookup)
    forward = runs.observe(AsyncMock(), starting=True)

    async def emit(seq: int, kind: str, **data: object) -> None:
        event = json.dumps({"type": kind, "run_id": "run", **data})
        body = f"id: {seq}\nevent: {kind}\ndata: {event}\n\n".encode()
        await forward({"type": "http.response.body", "body": body})

    await emit(1, "run_started", session_id="s")
    await emit(
        2,
        "tool_call_started",
        tool_name="Bash",
        call_id="a",
        arguments=json.dumps({"command": "git worktree add ../one"}),
    )
    pending = asyncio.create_task(
        emit(3, "tool_call_completed", call_id="a", content="", is_error=False)
    )
    await asyncio.wait_for(started.wait(), 5)
    if case != "closed_terminal":
        release.set()
        await pending
        assert runs.get("s", "run")
    forward = runs.observe(AsyncMock(), starting=False, run_id="run", replay_through=5)
    if case == "closed_terminal":
        await emit(
            4,
            "tool_call_started",
            tool_name="terminal_run",
            call_id="b",
            arguments=json.dumps(
                {
                    "terminal_id": "closed",
                    "command": f'git worktree add "{Path(source.path).parent / "two"}"',
                }
            ),
        )
        await emit(
            5,
            "tool_call_completed",
            call_id="b",
            is_error=False,
            content="Target: shell [local]\nExit code: 0",
        )
        release.set()
        await pending
    elif case == "overlap":
        await emit(3, "tool_call_completed", call_id="a", content="", is_error=False)
        await emit(4, "text_delta", text="done")
        await emit(5, "text_delta", text=".")
    await emit(6, "run_completed")
    assert bool(runs.get("s", "run")) == (case == "overlap")


async def test_worktree_reconnect_checks_host_and_pins_branch(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    [source] = await world.services.projects.workspaces(world.project.id)
    target = source.model_copy(update={"id": "new", "kind": "worktree", "branch": None})
    lookup = AsyncMock(return_value=target)
    monkeypatch.setattr(world.services.projects, "worktree_by_root", lookup)
    runs = WorktreeRuns(source, world.services)
    runs.start("session", "old")
    runs.remember("session", "request", frozenset({source.id}))
    runs.remember("session", "request", frozenset({source.id, target.id}))
    runs.resume("session", "current", "request")
    forward = runs.observe(AsyncMock(), starting=False, replay_through=2, run_id="current")
    sequence = 0
    frames: list[bytes] = []

    async def emit(kind: str, **data: object) -> None:
        nonlocal sequence
        sequence += 1
        event = json.dumps({"type": kind, "run_id": "current", **data})
        body = f"id: {sequence}\nevent: {kind}\ndata: {event}\n\n".encode()
        frames.append(body)
        await forward({"type": "http.response.body", "body": body})

    async def command(environment: str, result: str) -> None:
        call_id = f"call-{sequence}"
        await emit(
            "tool_call_started",
            call_id=call_id,
            tool_name="host_exec_command",
            arguments=json.dumps(
                {"environment_id": environment, "command": "git worktree add -d ../w"}
            ),
        )
        await emit("tool_call_completed", call_id=call_id, content=result, is_error=False)

    success = "Target: shell [local], cwd=.\nExit code: 0 (42 ms)"
    await command("powershell", success)
    lookup.assert_not_awaited()
    await command("ssh:lab", success)
    await command("powershell", "Exit code: 0")
    await command("powershell", "Target: [local] [remote: lab]\nExit code: 0")
    await command("powershell", "Target: shell [local]\nExit code: 01")
    lookup.assert_not_awaited()
    # The original call also arrives on the live stream during reconnect.
    live = runs.observe(AsyncMock(), starting=True, run_id="current")
    await live({"type": "http.response.body", "body": frames[1]})
    runs.start("session", "current")
    lookup.return_value = target.model_copy(update={"branch": "changed"})
    await emit("run_completed")
    proof = runs.get("session", "current")
    assert proof and proof.completed and proof.target == target
    assert proof.before == frozenset({source.id})
    lookup.assert_awaited_once()
    tagged = target.model_copy(update={"head": "deadbeef"})
    lookup.return_value = tagged
    git = AsyncMock(side_effect=[b"refs/tags/v1.0\n", b"deadbeef\n"])
    monkeypatch.setattr(world.services.projects, "run_review_git", git)
    assert await runs._lookup(Checkout(Path(source.path), None, "HEAD"), replay=True) is None
    assert await runs._lookup(Checkout(Path(source.path), None, "deadbeef"), replay=True) is None
    tag = Checkout(Path(source.path), "v1.0", "v1.0", Path(source.path))
    assert await runs._lookup(Checkout(Path(source.path), None, "HEAD")) is None
    assert await runs._lookup(tag) == tagged
    lookup.return_value = tagged.model_copy(update={"branch": "v1.0"})
    assert await runs._lookup(tag, replay=True) is None
    lookup.return_value = tagged
    git.side_effect = [b"deadbeef\n"]
    checkout = checkout_command(
        "bash",
        {"command": "git -C other worktree add --detach ../linked HEAD"},
        Path(source.path),
    )
    assert checkout and await runs._lookup(checkout) == tagged
    assert git.await_args and git.await_args.args[0] == Path(source.path) / "other"


@pytest.mark.parametrize(
    ("dev", "disconnect", "detached"),
    [(True, False, False), (False, False, False), (False, True, False), (True, False, True)],
)
async def test_continue_session_in_registered_worktree(
    studio: Studio,
    builds: FakeBuilds,
    monkeypatch: pytest.MonkeyPatch,
    dev: bool,
    disconnect: bool,
    detached: bool,
) -> None:
    if disconnect:

        def reconnectable_build(settings: Any, **kwargs: Any) -> ComposedService:
            return builds(
                settings.model_copy(update={"reconnect_grace": 30, "run_retention": 30}), **kwargs
            )

        monkeypatch.setattr(hub_module, "build_agent_service", reconnectable_build)
    git = shutil.which("git")
    if not git:
        pytest.skip("Git required")
    world = studio.world
    root = Path(world.workspace_path)
    monkeypatch.setattr(world.services.projects, "_git", git)

    def command(*args: str) -> None:
        subprocess.run([git, "-C", str(root), *args], check=True, capture_output=True)

    command("init", "-b", "main")
    command(
        "-c",
        "user.name=test",
        "-c",
        "user.email=test@example.com",
        "commit",
        "--allow-empty",
        "-m",
        "base",
    )
    scoped = root / "sub"
    scoped.mkdir()
    (scoped / "README").write_text("test", encoding="utf-8")
    command("add", "sub")
    command("-c", "user.name=test", "-c", "user.email=test@example.com", "commit", "-m", "sub")
    project = world.services.projects.register(str(scoped))
    [source] = await world.services.projects.workspaces(project.id)
    world.terminals.add("t1", workspace_id=source.id, title="git")
    checkout = root.parent / "linked"
    flags = ["--detach"] if detached else ["-b", "feature/x"]

    def create_checkout(*_: object) -> CommandResult:
        command("worktree", "add", *flags, str(checkout))
        return CommandResult(output="done", exit_code=0)

    world.terminals.on_run = create_checkout
    mount = "/dev-agent" if dev else "/agent"
    base = f"{mount}/{source.id}/mock"
    builds.script = lambda: [
        tool_call_response(
            "terminal_run",
            {"terminal_id": "t1", "command": f'git worktree add {" ".join(flags)} "{checkout}"'},
            "c1",
        ),
        text_response("continued"),
    ]
    endpoint = "/api/studio/agent/worktree-session"

    def disable_delegation() -> None:
        config = world.data_dir / "providers.yaml"
        config.write_text(
            "auto_delegate: false\n" + config.read_text(encoding="utf-8"), encoding="utf-8"
        )

    async with studio.client() as client:
        session = await new_session(client, base)
        message = f"{base}/api/sessions/{session}"
        call = studio.stream(
            f"{message}/messages",
            {"content": "new worktree", "tool_approvals": True, "reconnect": disconnect},
        )
        task = call.start()
        await call.wait_for("tool_approval_requested")
        approval = next(e for e in call.events if e["type"] == "tool_approval_requested")
        if disconnect:
            call.disconnect()
            await task
        approved = await client.post(
            f"{message}/runs/{approval['run_id']}/approvals/{approval['request_id']}",
            json={"decision": "allow"},
        )
        assert approved.status_code == 204
        await task
        if disconnect:
            slot = await studio.hub.acquire(source.id, "mock")
            try:
                service = cast(Any, slot.asgi).state.studio_service
                handle = await service.attach_run(STUDIO_PRINCIPAL, session, approval["run_id"])
                await asyncio.wait_for(handle.wait(), 10)
            finally:
                studio.hub.release(slot)
            disable_delegation()
            started, fail = asyncio.Event(), asyncio.Event()

            async def failed_refresh(*args, **kwargs):
                started.set()
                await fail.wait()
                raise ConflictError("changed")

            with monkeypatch.context() as patch:
                patch.setattr(studio.hub, "_build", failed_refresh)
                refreshing = asyncio.create_task(
                    studio.hub.acquire(source.id, "mock", starts_run=True)
                )
                await asyncio.wait_for(started.wait(), 5)
                reader = asyncio.create_task(studio.hub.acquire(source.id, "mock"))
                await asyncio.sleep(0)
                fail.set()
                with pytest.raises(ConflictError):
                    await refreshing
                restored = await asyncio.wait_for(reader, 5)
                assert restored is slot
                studio.hub.release(restored)
            assert (await client.get(f"{message}/run")).json()["run"]["run_id"] == approval[
                "run_id"
            ]
            assert studio.hub._apps[source.id, "mock"] is slot
            # A different chat starts with the new tools before the first one reconnects.
            builds.script = lambda: [text_response("other")]
            other = await new_session(client, base)
            start_refresh = studio.hub._build
            recovering = []

            async def reconnect_during_build(*args, **kwargs):
                recovering.append(
                    asyncio.create_task(
                        studio.hub.worktree_target(
                            STUDIO_PRINCIPAL,
                            project.id,
                            source.id,
                            "mock",
                            session,
                            approval["run_id"],
                        )
                    )
                )
                await asyncio.sleep(0)
                return await start_refresh(*args, **kwargs)

            with monkeypatch.context() as patch:
                patch.setattr(studio.hub, "_build", reconnect_during_build)
                response = await client.post(
                    f"{base}/api/sessions/{other}/messages", json={"content": "other"}
                )
            assert response.status_code == 200 and "run_completed" in response.text
            recovered, fresh = await asyncio.wait_for(recovering[0], 5)
            assert fresh and Path(recovered.path) == checkout / "sub"
            assert not studio.hub._apps[source.id, "mock"].auto_delegate
            await finished(slot)
            retained = (await client.get(f"{message}/run")).json()["run"]
            assert retained["run_id"] == approval["run_id"]
            assert retained["terminal"]["type"] == "run_completed"
        _, target = await world.services.projects.workspaces(project.id)
        assert Path(target.path) == checkout / "sub"
        destination = f"{mount}/{target.id}/mock/api/sessions"
        run = next(e for e in call.events if e["type"] == "run_started")
        body = {
            "dev": dev,
            "workspace_id": source.id,
            "project_id": source.project_id,
            "session_id": session,
            "provider_id": "mock",
            "run_id": run["run_id"],
        }
        async with studio.client(login=False) as anonymous:
            assert (await anonymous.post(endpoint, json=body)).status_code == 401
        response = await client.post("/api/studio/agent/worktree-target", json=body)
        assert response.json() == {
            "target_id": target.id,
            "branch": target.branch,
            "fresh": True,
        }, response.text
        lookup = body.copy()
        body.update(target_id=target.id, branch=target.branch)
        for invalid in (
            {"branch": "wrong"},
            {"target_id": source.id},
            {"dev": not dev},
            {"run_id": "fake"},
        ):
            assert (await client.post(endpoint, json=body | invalid)).status_code in (404, 409)
        hub = studio.app.state.dev_hub if dev else studio.hub
        if not dev and not disconnect:
            # Refresh only the delegation tools after the checkout, before continuation.
            disable_delegation()

            async def fail_with_live_proof(*args, **kwargs):
                assert (project.id, source.id, "mock") not in hub._completed
                raise ConflictError("changed")

            with monkeypatch.context() as patch:
                patch.setattr(hub, "_build", fail_with_live_proof)
                with pytest.raises(ConflictError):
                    await hub.acquire(source.id, "mock", starts_run=True)
            assert (project.id, source.id, "mock") not in hub._completed
            refreshed = await hub.acquire(source.id, "mock", project_id=project.id, starts_run=True)
            assert not refreshed.auto_delegate
            hub.release(refreshed)
        if detached:
            previous = hub._apps[source.id, "mock"]
            hub._close(previous)
            await finished(previous)
            entered, resume = asyncio.Event(), asyncio.Event()
            build = hub._build

            async def delayed_start(*args, **kwargs):
                app = await build(*args, **kwargs)
                lifespan = app.router.lifespan_context

                @asynccontextmanager
                async def paused(app) -> AsyncIterator[None]:
                    async with lifespan(app):
                        entered.set()
                        await resume.wait()
                        yield

                app.router.lifespan_context = paused
                return app

            with monkeypatch.context() as patch:
                patch.setattr(hub, "_build", delayed_start)
                starting = asyncio.create_task(
                    hub.acquire(source.id, "mock", project_id=project.id)
                )
                try:
                    await asyncio.wait_for(entered.wait(), 10)
                    pending = await asyncio.wait_for(
                        client.post("/api/studio/agent/worktree-target", json=lookup), 3
                    )
                    assert pending.json()["target_id"] == target.id
                finally:
                    resume.set()
                    hub.release(await asyncio.wait_for(starting, 10))
            restored = await client.post("/api/studio/agent/worktree-target", json=lookup)
            assert restored.json() == pending.json()
        resolve = AsyncMock(wraps=world.services.projects.resolve_workspace)
        if disconnect:
            slot = await hub.acquire(target.id, "mock", project_id=project.id)
            store = cast(Any, slot.asgi).state.studio_sessions
            save = store.save
            hub.release(slot)
            committed, finish_save = asyncio.Event(), asyncio.Event()
            saved_ids: list[str] = []

            async def delayed_save(session: Session) -> None:
                await save(session)
                saved_ids.append(session.id)
                committed.set()
                await finish_save.wait()

            with monkeypatch.context() as patch:
                patch.setattr(store, "save", delayed_save)
                copying = asyncio.create_task(client.post(endpoint, json=body))
                try:
                    await asyncio.wait_for(committed.wait(), 5)
                    copying.cancel()
                    await asyncio.sleep(0)
                    assert not copying.done()
                finally:
                    finish_save.set()
                    with pytest.raises(asyncio.CancelledError):
                        await asyncio.wait_for(copying, 5)
            retried = await client.post(endpoint, json=body)
            assert retried.status_code == 200, retried.text
            assert saved_ids == [retried.json()["session_id"]]
            hub._close(slot)
            await finished(slot)
        with monkeypatch.context() as patch:
            patch.setattr(world.services.projects, "resolve_workspace", resolve)
            response = await client.post(endpoint, json=body)
        assert response.status_code == 200, response.text
        resolve.assert_awaited_with(target.id, project_id=project.id)
        next_id = response.json()["session_id"]
        assert next_id != session
        original = (await client.get(message)).json()
        evicted = hub._apps[target.id, "mock"]
        hub._close(evicted)
        await finished(evicted)
        resolve.reset_mock()
        with monkeypatch.context() as patch:
            patch.setattr(world.services.projects, "resolve_workspace", resolve)
            moved = (
                await client.get(
                    f"{destination}/{next_id}", headers={"X-Studio-Project": project.id}
                )
            ).json()
        resolve.assert_awaited_once_with(target.id, project_id=project.id)
        assert moved["messages"] == original["messages"] and len(moved["messages"]) == 4
        assert (await client.post(endpoint, json=body)).json() == response.json()
        builds.script = lambda: [text_response("continued")]
        follow = studio.stream(f"{destination}/{next_id}/messages", {"content": "continue"})
        await follow.start()
        assert target.path in str(builds.llms[-1].requests[-1].system)
        assert (await client.get(message)).json()["messages"] == original["messages"]


@pytest.mark.parametrize("mount", ["agent", "dev-agent", "db-agent", "excel-agent"])
async def test_provider_switch_keeps_one_conversation(
    world: World, builds: FakeBuilds, mount: str
) -> None:
    builds.script = lambda: [text_response("answer"), text_response("final")]
    a, b = [f"/{mount}/{world.workspace_id}/{name}" for name in ("a", "b")]
    async with running_studio(world, TWO_PROVIDERS) as studio, studio.client() as client:
        session = await new_session(client, a)
        path = f"/api/sessions/{session}"
        for provider, text in [(a, "first"), (b, "continue"), (a, "finish")]:
            response = await client.post(f"{provider}{path}/messages", json={"content": text})
            assert response.status_code == 200 and "run_completed" in response.text, response.text
        assert [m.content for m in builds.llms[1].requests[0].messages] == [
            "first",
            "answer",
            "continue",
        ]
        assert [m.content for m in builds.llms[0].requests[-1].messages] == [
            "first",
            "answer",
            "continue",
            "answer",
            "finish",
        ]
        for provider in (a, b):
            assert len((await client.get(provider + path)).json()["messages"]) == 6
        if mount in ("agent", "dev-agent"):
            history = (await client.get(b + "/api/sessions")).json()["sessions"]
            assert [item["id"] for item in history] == [session]
        assert (await client.delete(b + path)).status_code == 204
        assert (await client.get(a + path)).status_code == 404


async def test_previous_provider_history_survives_restart_and_provider_removal(
    world: World, builds: FakeBuilds, monkeypatch: pytest.MonkeyPatch
) -> None:
    builds.script = lambda: [text_response("answer")]
    async with running_studio(world) as studio, studio.client() as client:
        session = await new_session(client, studio.base)
        path = f"/api/sessions/{session}/messages"
        response = await client.post(studio.base + path, json={"content": "original"})
        assert "run_completed" in response.text
    directory = world.data_dir / "sessions" / world.workspace_id
    original_store = hub_module.SQLiteSessionStore(directory / "mock.sqlite3")
    saved = await original_store.get(session)
    assert saved is not None
    saved.continuation = ProviderContinuation(
        provider="mock",
        session_id=session,
        tenant_id=saved.tenant_id,
        user_id=saved.user_id,
        directory="test",
        auth=None,
        through_message_id=saved.messages[-1].id,
        provider_session_id="previous-thread",
    )
    await original_store.save(saved)
    async with running_studio(world, TWO_PROVIDERS) as studio, studio.client() as client:
        base = f"/agent/{world.workspace_id}/a"
        result = await client.get(base + "/api/sessions")
        assert [entry["id"] for entry in result.json()["sessions"]] == [session]
        llm = builds.llms[-1]
        stream = llm.stream
        snapshots: list[Session | None] = []

        async def observe(request: LLMRequest) -> AsyncIterator[LLMStreamEvent]:
            snapshots.append(await original_store.get(session))
            async for event in stream(request):
                yield event

        monkeypatch.setattr(llm, "stream", observe)
        response = await client.post(base + path, json={"content": "follow-up"})
        assert "run_completed" in response.text
        assert snapshots == [saved.model_copy(update={"continuation": None})]
        assert [m.content for m in builds.llms[-1].requests[0].messages] == [
            "original",
            "answer",
            "follow-up",
        ]
    original = await original_store.get(session)
    assert original and len(original.messages) == 4 and original.continuation is None
    assert await hub_module.SQLiteSessionStore(directory / "a.sqlite3").get(session) is None


async def test_dev_hub_shares_shell_state_and_isolates_sessions(
    studio: Studio, builds: FakeBuilds
) -> None:
    world = studio.world
    world.terminals.add("shared", "ssh:lab", workspace_id=world.workspace_id)
    world.terminals.add("serial", workspace_id=world.workspace_id, vm_id="test")
    world.terminals.add("hidden", workspace_id=world.workspace_id, artifact_id="other")
    assert studio.app.state.dev_hub.terminal_inputs is studio.hub.terminal_inputs
    dev = f"/dev-agent/{world.workspace_id}/mock"
    async with studio.client(login=False) as anonymous:
        denied = await anonymous.post(f"{dev}/api/sessions")
        assert denied.status_code == 401 and denied.json()["error"]["code"] == "unauthenticated"
        assert not builds.llms

    address = "http://localhost:3000/test"
    builds.script = lambda: [
        tool_call_response("preview_open", {"url": address}, "show"),
        text_response("Requested preview."),
    ]
    async with studio.client() as client:
        session_id = await new_session(client, dev)
        call = studio.stream(
            f"{dev}/api/sessions/{session_id}/messages",
            {"content": "Preview", "client_context": {"active_terminal_id": "shared"}},
        )
        await asyncio.wait_for(call.start(), 10)
        event = next(e for e in call.events if e["type"] == "tool_call_completed")
        assert not event["is_error"] and json.loads(event["content"])["url"] == address
        assert (await client.get(f"{dev}/api/sessions/{session_id}")).status_code == 200
        assert (await client.get(f"{studio.base}/api/sessions/{session_id}")).status_code == 404
        ssd_id = await new_session(client, studio.base)
        assert (await client.get(f"{dev}/api/sessions/{ssd_id}")).status_code == 404
    system = builds.llms[0].requests[0].system
    assert system and "Dev Studio runtime context" in system
    assert "the user is viewing this terminal" in system
    for term in ("SSD Studio", "Artifacts of this", "serial |", "hidden |", "disk", "VM status"):
        assert term not in system


async def test_run_with_tool_approval_through_the_http_surface(
    studio: Studio, builds: FakeBuilds
) -> None:
    world = studio.world
    world.terminals.add("t1", workspace_id=world.workspace_id, title="build")
    world.terminals.on_run = lambda *_: CommandResult(output="compiled\n", exit_code=0)
    builds.script = lambda: [
        tool_call_response("terminal_run", {"terminal_id": "t1", "command": "make all"}, "call1"),
        text_response("빌드가 끝났다."),
    ]

    async with studio.client() as client:
        session_id = await new_session(client, studio.base)
        call = studio.stream(
            f"{studio.base}/api/sessions/{session_id}/messages",
            {
                "content": "빌드해 줘",
                "tool_approvals": True,
                "client_context": {"active_terminal_id": "t1"},
            },
        )
        task = call.start()
        # 승인 요청이 Run이 끝나기 전에 도착한다(SSE가 버퍼링되지 않는다).
        await call.wait_for("tool_approval_requested")
        assert call.status == 200 and not task.done()
        assert world.terminals.commands == []
        request = next(e for e in call.events if e["type"] == "tool_approval_requested")
        assert request["tool_name"] == "terminal_run"
        assert json.loads(request["details"]) == {
            "작업": "터미널에서 명령 실행",
            "대상": "PowerShell · 로컬 PC",
            "터미널": "build (t1)",
            "명령": "make all",
        }

        approved = await client.post(
            f"{studio.base}/api/sessions/{session_id}/runs/{request['run_id']}"
            f"/approvals/{request['request_id']}",
            json={"decision": "allow"},
        )
        assert approved.status_code == 204, approved.text
        await asyncio.wait_for(task, 10)

        events = call.events
        assert [e["type"] for e in events if e["type"].startswith(("run_", "tool_"))] == [
            "run_started",
            "tool_call_started",
            "tool_approval_requested",
            "tool_approval_resolved",
            "tool_call_completed",
            "run_completed",
        ]
        completed = next(e for e in events if e["type"] == "tool_call_completed")
        assert completed["is_error"] is False
        assert completed["content"].splitlines() == [
            'Target: terminal "build" [id t1] — PowerShell [local]',
            "Exit code: 0",
            "Output:",
            "compiled",
        ]
        assert world.terminals.commands == [("t1", "make all", 120.0)]

        # 대화 기록은 Workspace·Provider별 DB에 남는다.
        stored = await client.get(f"{studio.base}/api/sessions/{session_id}")
        assert [m["role"] for m in stored.json()["messages"]] == [
            "user",
            "assistant",
            "tool",
            "assistant",
        ]
    assert (world.data_dir / "sessions" / world.workspace_id / "mock.sqlite3").is_file()

    # 모델이 받은 것: 도메인 프롬프트, 실행 환경 Context(사용자가 보는 터미널), SSD Studio Tool.
    first = builds.llms[0].requests[0]
    assert first.system is not None
    assert load_prompt("domain").strip()[:200] in first.system
    assert "SSD Studio runtime context" in first.system
    assert (
        "- t1 | build | PowerShell | local | running | none | the user is viewing this terminal"
        in first.system
    )
    names = {tool.name for tool in first.tools}
    assert {"terminal_run", "exec_command", "artifact_run", "fs_read"} <= names


STUDIO_COMMAND_TOOLS = {
    "terminal_open",
    "terminal_run",
    "terminal_send_input",
    "exec_command",
    "artifact_run",
}


async def test_plan_mode_and_plan_approval_through_the_http_surface(
    studio: Studio, builds: FakeBuilds
) -> None:
    """계획 모드는 읽기 전용 Tool만 쓰고, 계획 카드 승인 뒤 같은 Run이 일반 모드로 이어진다."""
    world = studio.world
    world.terminals.add("t1", workspace_id=world.workspace_id, title="build")
    world.terminals.on_run = lambda *_: CommandResult(output="compiled\n", exit_code=0)
    builds.interactive = True
    make_all = {"terminal_id": "t1", "command": "make all"}
    builds.script = lambda: [
        tool_call_response("terminal_list", {}, "c1"),
        # 계획 모드에서 보내지 않은 명령 Tool을 모델이 불러도 실행하지 않는다.
        tool_call_response("terminal_run", make_all, "c2"),
        tool_call_response("ExitPlanMode", {"plan": "1. make all을 실행한다."}, "c3"),
        tool_call_response("terminal_run", make_all, "c4"),
        text_response("빌드가 끝났다."),
    ]

    async with studio.client() as client:
        runtime = (await client.get(f"{studio.base}/api/runtime")).json()["catalog"]
        modes = {mode["id"]: mode["label"] for mode in runtime["permission_modes"]}
        assert modes == {"default": "일반", "bypassPermissions": "모두 허용", "plan": "계획"}

        session_id = await new_session(client, studio.base)
        runs = f"{studio.base}/api/sessions/{session_id}/runs"
        call = studio.stream(
            f"{studio.base}/api/sessions/{session_id}/messages",
            {
                "content": "빌드 계획을 세워 줘",
                "tool_approvals": True,
                "user_input": True,
                "options": {"permission_mode": "plan"},
            },
        )
        task = call.start()
        await call.wait_for("user_input_requested")
        assert world.terminals.commands == []
        request = next(e for e in call.events if e["type"] == "user_input_requested")
        assert request["tool_name"] == "ExitPlanMode"
        plan = request["request"]
        assert plan["plan"] == "1. make all을 실행한다."
        # 이어 갈 모드는 Studio가 노출한 모드에서 계획만 뺀 것이다.
        assert [mode["id"] for mode in plan["modes"]] == ["default", "bypassPermissions"]
        assert plan["default_mode"] == "default"

        answer = f"{runs}/{request['run_id']}/inputs/{request['request_id']}"
        invalid = await client.post(answer, json={"action": "approve", "mode": "plan"})
        assert invalid.status_code == 422, invalid.text
        approved = await client.post(answer, json={"action": "approve", "mode": "default"})
        assert approved.status_code == 204, approved.text
        again = await client.post(answer, json={"action": "approve", "mode": "default"})
        assert again.status_code == 409, again.text

        # "일반"으로 이어 가므로 명령 Tool은 다시 승인 카드로 묻는다.
        await call.wait_for("tool_approval_requested")
        approval = next(e for e in call.events if e["type"] == "tool_approval_requested")
        allowed = await client.post(
            f"{runs}/{approval['run_id']}/approvals/{approval['request_id']}",
            json={"decision": "allow"},
        )
        assert allowed.status_code == 204, allowed.text
        await asyncio.wait_for(task, 10)

    events = call.events
    watched = {
        "user_input_requested",
        "user_input_resolved",
        "permission_mode_changed",
        "tool_approval_requested",
        "run_completed",
    }
    assert [e["type"] for e in events if e["type"] in watched] == [
        "user_input_requested",
        "user_input_resolved",
        "permission_mode_changed",
        "tool_approval_requested",
        "run_completed",
    ]
    assert next(e for e in events if e["type"] == "permission_mode_changed")["mode"] == "default"
    results = {e["call_id"]: e for e in events if e["type"] == "tool_call_completed"}
    assert results["c1"]["is_error"] is False and "id=t1" in results["c1"]["content"]
    assert results["c2"]["is_error"] is True and "read-only" in results["c2"]["content"]
    assert results["c4"]["is_error"] is False
    assert world.terminals.commands == [("t1", "make all", 120.0)]

    # 계획 모드 요청에는 읽기 전용 Tool과 계획 도구만, 승인 뒤 요청에는 명령 Tool이 보인다.
    requests = builds.llms[0].requests
    planning = {tool.name for tool in requests[0].tools}
    assert {"terminal_list", "terminal_read", "artifact_list", "ExitPlanMode"} <= planning
    assert not planning & STUDIO_COMMAND_TOOLS
    executing = {tool.name for tool in requests[3].tools}
    assert executing >= STUDIO_COMMAND_TOOLS and "ExitPlanMode" not in executing


async def test_question_card_answer_through_the_http_surface(
    studio: Studio, builds: FakeBuilds
) -> None:
    builds.interactive = True
    question = {
        "question": "어느 터미널에서 빌드할까요?",
        "header": "터미널",
        "options": [
            {"label": "build", "description": "기존 터미널"},
            {"label": "새 터미널", "description": "새로 연다"},
        ],
        "multiSelect": False,
    }
    builds.script = lambda: [
        tool_call_response("AskUserQuestion", {"questions": [question]}, "q1"),
        text_response("알겠다."),
    ]
    async with studio.client() as client:
        session_id = await new_session(client, studio.base)
        call = studio.stream(
            f"{studio.base}/api/sessions/{session_id}/messages",
            {"content": "빌드해 줘", "tool_approvals": True, "user_input": True},
        )
        task = call.start()
        await call.wait_for("user_input_requested")
        request = next(e for e in call.events if e["type"] == "user_input_requested")
        assert request["tool_name"] == "AskUserQuestion"
        answered = await client.post(
            f"{studio.base}/api/sessions/{session_id}/runs/{request['run_id']}"
            f"/inputs/{request['request_id']}",
            json={"action": "answer", "answers": {question["question"]: "build"}},
        )
        assert answered.status_code == 204, answered.text
        await asyncio.wait_for(task, 10)
    result = next(e for e in call.events if e["type"] == "tool_call_completed")
    assert result["is_error"] is False
    assert f'"{question["question"]}"="build"' in result["content"]


async def test_runs_without_user_input_do_not_offer_questions(
    studio: Studio, builds: FakeBuilds
) -> None:
    builds.interactive = True
    builds.script = lambda: [text_response("네.")]
    async with studio.client() as client:
        session_id = await new_session(client, studio.base)
        call = studio.stream(
            f"{studio.base}/api/sessions/{session_id}/messages", {"content": "안녕"}
        )
        await asyncio.wait_for(call.start(), 10)
    names = {tool.name for tool in builds.llms[0].requests[0].tools}
    assert "TodoWrite" in names and not names & {"AskUserQuestion", "ExitPlanMode"}


async def test_denied_approval_does_not_run_the_command(studio: Studio, builds: FakeBuilds) -> None:
    world = studio.world
    builds.script = lambda: [
        tool_call_response("exec_command", {"environment_id": "ssh:lab", "command": "reboot"}),
        text_response("알겠다."),
    ]
    async with studio.client() as client:
        session_id = await new_session(client, studio.base)
        call = studio.stream(
            f"{studio.base}/api/sessions/{session_id}/messages",
            {"content": "재부팅", "tool_approvals": True},
        )
        task = call.start()
        await call.wait_for("tool_approval_requested")
        request = next(e for e in call.events if e["type"] == "tool_approval_requested")
        denied = await client.post(
            f"{studio.base}/api/sessions/{session_id}/runs/{request['run_id']}"
            f"/approvals/{request['request_id']}",
            json={"decision": "deny"},
        )
        assert denied.status_code == 204
        await asyncio.wait_for(task, 10)
    completed = next(e for e in call.events if e["type"] == "tool_call_completed")
    assert completed["is_error"] is True
    assert world.exec.calls == []


@pytest.mark.parametrize(
    "changed_yaml",
    [
        "providers: []\n",
        "providers: [unclosed",
        PROVIDERS_YAML.replace("label: Mock", "enabled: false"),
    ],
    ids=["removed", "unreadable", "disabled"],
)
async def test_a_pending_approval_can_be_answered_after_its_provider_goes_away(
    studio: Studio, builds: FakeBuilds, changed_yaml: str
) -> None:
    world = studio.world
    builds.script = lambda: [
        tool_call_response("exec_command", {"environment_id": "powershell", "command": "dir"}),
        text_response("끝"),
    ]
    async with studio.client() as client:
        session_id = await new_session(client, studio.base)
        call = studio.stream(
            f"{studio.base}/api/sessions/{session_id}/messages",
            {"content": "dir", "tool_approvals": True},
        )
        task = call.start()
        await call.wait_for("tool_approval_requested")
        request = next(e for e in call.events if e["type"] == "tool_approval_requested")

        (world.data_dir / "providers.yaml").write_text(changed_yaml, encoding="utf-8")
        # 진행 중인 Run의 승인 요청은 그 Run을 가진 앱에 닿는다.
        approved = await client.post(
            f"{studio.base}/api/sessions/{session_id}/runs/{request['run_id']}"
            f"/approvals/{request['request_id']}",
            json={"decision": "allow"},
        )
        assert approved.status_code == 204, approved.text
        await asyncio.wait_for(task, 10)
        assert '"run_completed"' in call.text and len(world.exec.calls) == 1
        # Run이 끝나면 바뀐 설정이 적용된다.
        after = await client.post(f"{studio.base}/api/sessions")
        assert after.status_code in (404, 503)
    assert len(builds.llms) == 1


async def test_runs_without_an_approval_channel_cannot_run_commands(
    studio: Studio, builds: FakeBuilds
) -> None:
    builds.script = lambda: [
        tool_call_response("exec_command", {"environment_id": "powershell", "command": "dir"}),
        text_response("끝"),
    ]
    async with studio.client() as client:
        session_id = await new_session(client, studio.base)
        response = await client.post(
            f"{studio.base}/api/sessions/{session_id}/messages", json={"content": "dir"}
        )
    assert response.status_code == 200
    assert '"tool_approval_requested"' not in response.text
    assert studio.world.exec.calls == []


async def test_client_disconnect_cancels_the_run(studio: Studio, builds: FakeBuilds) -> None:
    builds.script = lambda: [text_response("x" * 4000), text_response("다음")]
    builds.delay = 0.05
    async with studio.client() as client:
        session_id = await new_session(client, studio.base)
        path = f"{studio.base}/api/sessions/{session_id}/messages"
        call = studio.stream(path, {"content": "긴 답"})
        task = call.start()
        await call.wait_for("text_delta")
        call.disconnect()
        await asyncio.wait_for(task, 10)
        assert '"run_completed"' not in call.text
        seen = len(builds.llms[0].requests)
        # Run이 정리됐으므로 같은 세션에 바로 다음 메시지를 보낼 수 있다(진행 중이면 409다).
        builds.delay = 0
        again = await client.post(path, json={"content": "다시"})
        assert again.status_code == 200 and '"run_completed"' in again.text
        assert len(builds.llms[0].requests) == seen + 1
    slot = await studio.hub.acquire(studio.world.workspace_id, "mock")
    studio.hub.release(slot)
    assert slot.active == 0


async def test_detached_deletion_keeps_app_busy(
    studio: Studio, builds: FakeBuilds, monkeypatch: pytest.MonkeyPatch
) -> None:
    entered, release = asyncio.Event(), asyncio.Event()
    slot = await studio.hub.acquire(studio.world.workspace_id, "mock")
    app = cast(Any, slot.asgi)
    service = app.state.studio_service
    store = app.state.studio_sessions
    session = await service.create_session(STUDIO_PRINCIPAL)
    delete = store.delete
    deleted = asyncio.Event()

    async def blocked(session_id: str) -> None:
        entered.set()
        await release.wait()
        await delete(session_id)
        deleted.set()

    monkeypatch.setattr(store, "delete", blocked)
    request = asyncio.create_task(service.delete_session(STUDIO_PRINCIPAL, session.id))
    try:
        await asyncio.wait_for(entered.wait(), 5)
        request.cancel()
        with pytest.raises(asyncio.CancelledError):
            await request
        studio.hub.release(slot)
        assert slot.active == 0 and slot.busy and studio.hub.has_active_work
    finally:
        release.set()
    await asyncio.wait_for(deleted.wait(), 5)
    assert await store.get(session.id) is None
    assert not slot.busy


async def test_detached_run_survives_provider_changes_and_cache_pressure(
    studio: Studio, builds: FakeBuilds, monkeypatch: pytest.MonkeyPatch
) -> None:
    def reconnectable_build(settings: Any, **kwargs: Any) -> ComposedService:
        return builds(settings.model_copy(update={"reconnect_grace": 30}), **kwargs)

    monkeypatch.setattr(hub_module, "build_agent_service", reconnectable_build)
    monkeypatch.setattr(studio.hub, "_max_apps", 1)
    builds.script = lambda: [
        tool_call_response("exec_command", {"environment_id": "powershell", "command": "dir"}),
    ]
    async with studio.client() as client:
        session_id = await new_session(client, studio.base)
        session = f"{studio.base}/api/sessions/{session_id}"
        assert not studio.hub.has_active_work
        call = studio.stream(
            f"{session}/messages", {"content": "dir", "reconnect": True, "tool_approvals": True}
        )
        task = call.start()
        await call.wait_for("tool_approval_requested")
        call.disconnect()
        await asyncio.wait_for(task, 10)

        settings = studio.hub.providers.path
        config = settings.read_text(encoding="utf-8").replace("label: Mock", "label: Renamed Mock")
        settings.write_text(
            config + "  - {id: second, kind: openai, base_url: 'http://127.0.0.1:9/v1', "
            "model: mock-model, no_api_key: true}\n",
            encoding="utf-8",
        )
        assert (
            await client.get(f"/agent/{studio.world.workspace_id}/second/api/health")
        ).is_success

        slot = await studio.hub.acquire(studio.world.workspace_id, "mock")
        studio.hub.release(slot)
        assert slot.active == 0
        assert studio.hub.has_active_work
        response = await client.post(f"{session}/cancel")
        assert response.status_code == 202 and response.json()["cancelled"]


# --- 인증 ---


async def test_requests_without_a_session_are_rejected_before_any_runtime_is_built(
    studio: Studio, builds: FakeBuilds
) -> None:
    async with studio.client(login=False) as client:
        for method, path in (
            ("GET", "/api/studio/agent/providers"),
            ("GET", f"{studio.base}/api/health"),
            ("POST", f"{studio.base}/api/sessions"),
            ("GET", "/agent/unknown/mock/api/sessions"),
        ):
            response = await client.request(method, path)
            assert response.status_code == 401, path
            assert response.json()["error"]["code"] == "unauthenticated"
    assert builds.llms == []


async def test_cross_origin_requests_are_forbidden(studio: Studio, builds: FakeBuilds) -> None:
    async with studio.client() as client:
        for headers in ({"origin": "http://evil.example"}, {"host": "evil.example"}):
            response = await client.post(f"{studio.base}/api/sessions", headers=headers)
            assert response.status_code == 403, headers
            response = await client.get("/api/studio/agent/providers", headers=headers)
            assert response.status_code == 403, headers
    assert builds.llms == []


async def test_the_agent_app_itself_checks_the_studio_session(
    studio: Studio, builds: FakeBuilds
) -> None:
    # 디스패처 앞의 검사와 별개로, agent-loom 앱의 Authenticator도 같은 세션 검사를 한다.
    slot = await studio.hub.acquire(studio.world.workspace_id, "mock")
    try:
        transport = httpx.ASGITransport(app=slot.asgi)
        async with httpx.AsyncClient(
            transport=transport, base_url=f"http://127.0.0.1:{PORT}"
        ) as client:
            assert (await client.post("/api/sessions")).status_code == 401
            evil = {"cookie": studio.cookie, "origin": "http://evil.example"}
            assert (await client.post("/api/sessions", headers=evil)).status_code == 403
            ok = await client.post("/api/sessions", headers={"cookie": studio.cookie})
            assert ok.status_code == 201
            listed = await client.get("/api/sessions", headers={"cookie": studio.cookie})
            assert listed.status_code == 200
    finally:
        studio.hub.release(slot)


# --- 주소 해석 ---


async def test_unknown_workspace_and_provider_are_404(studio: Studio, builds: FakeBuilds) -> None:
    workspace_id = studio.world.workspace_id
    async with studio.client() as client:
        missing_workspace = await client.get("/agent/nope/mock/api/health")
        assert missing_workspace.status_code == 404
        assert "Workspace" in missing_workspace.json()["error"]["message"]

        missing_provider = await client.get(f"/agent/{workspace_id}/codex/api/health")
        assert missing_provider.status_code == 404
        assert missing_provider.json()["error"]["code"] == "provider_not_found"

        for path in ("/agent/", f"/agent/{workspace_id}", f"/agent/{workspace_id}/"):
            assert (await client.get(path)).status_code == 404, path
        # 하위 앱에 없는 경로는 하위 앱이 404로 답한다.
        assert (await client.get(f"{studio.base}/api/nope")).status_code == 404
        assert (await client.get(f"{studio.base}/api/health")).json() == {"status": "ok"}
    # 없는 Workspace는 앱을 만들지 않고, 실패는 캐시에 남지 않는다.
    assert len(builds.llms) == 1


async def test_a_transient_workspace_lookup_failure_is_503_and_spares_running_apps(
    studio: Studio, builds: FakeBuilds, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = studio.world
    resolve = world.services.projects.resolve_workspace
    failing = True

    async def flaky(workspace_id: str) -> Any:
        if failing:
            raise UnavailableError("git worktree list 실패: fatal: index file corrupt")
        return await resolve(workspace_id)

    monkeypatch.setattr(world.services.projects, "resolve_workspace", flaky)
    builds.script = lambda: [
        tool_call_response("exec_command", {"environment_id": "powershell", "command": "dir"}),
        text_response("끝"),
    ]
    async with studio.client() as client:
        # 조회 실패는 "없는 Workspace"(404)가 아니다.
        response = await client.get(f"{studio.base}/api/health")
        assert response.status_code == 503
        assert response.json()["error"] == {
            "code": "unavailable",
            "message": "git worktree list 실패: fatal: index file corrupt",
        }
        assert builds.llms == []
        # 실패는 캐시하지 않는다.
        failing = False
        session_id = await new_session(client, studio.base)

        # 앱이 뜬 뒤에는 조회가 실패해도 진행 중인 Run과 그 앱에 영향이 없다.
        call = studio.stream(
            f"{studio.base}/api/sessions/{session_id}/messages",
            {"content": "dir", "tool_approvals": True},
        )
        task = call.start()
        await call.wait_for("tool_approval_requested")
        failing = True
        request = next(e for e in call.events if e["type"] == "tool_approval_requested")
        approved = await client.post(
            f"{studio.base}/api/sessions/{session_id}/runs/{request['run_id']}"
            f"/approvals/{request['request_id']}",
            json={"decision": "allow"},
        )
        assert approved.status_code == 204, approved.text
        await asyncio.wait_for(task, 10)
        assert '"run_completed"' in call.text
        # 유휴가 된 뒤에도 같은 앱을 쓴다(Workspace를 다시 조회하지 않는다).
        assert (await client.get(f"{studio.base}/api/health")).status_code == 200
    assert len(builds.llms) == 1 and builds.closed == []


async def test_unavailable_provider_is_503_with_the_reason(
    studio: Studio, builds: FakeBuilds, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = f"/agent/{studio.world.workspace_id}/nokey/api/health"
    async with studio.client() as client:
        response = await client.get(path)
        assert response.status_code == 503
        assert response.json() == {
            "error": {
                "code": "provider_unavailable",
                "message": "환경 변수 SSD_STUDIO_TEST_MISSING_KEY가 설정되지 않았다.",
            }
        }
        assert builds.llms == []
        # 실패를 캐시하지 않으므로 고치면 다음 요청부터 된다.
        monkeypatch.setenv("SSD_STUDIO_TEST_MISSING_KEY", "sk-test-value")
        assert (await client.get(path)).status_code == 200
    key = builds.settings[0].openai_api_key
    assert key is not None and key.get_secret_value() == "sk-test-value"


async def test_claude_api_key_auth_without_its_variable_is_unavailable_not_a_build_error(
    world: World, builds: FakeBuilds, monkeypatch: pytest.MonkeyPatch
) -> None:
    class VerifiedCli:
        def __init__(self, cli_path: Path | None = None, *, system_cli_only: bool = False) -> None:
            pass

        async def check(self) -> CliStatus:
            return CliStatus(path="C:/bin/claude.exe")

    monkeypatch.setattr(agent_claude, "CliVerifier", VerifiedCli)
    monkeypatch.delenv("SSD_STUDIO_TEST_CLAUDE_KEY", raising=False)
    monkeypatch.setenv("AGENT_CLAUDE_API_KEY", "sk-agent-env")
    hub = make_hub(
        world,
        "providers:\n"
        "  - {id: c, kind: claude, auth: api_key, api_key_env: SSD_STUDIO_TEST_CLAUDE_KEY}\n",
    )
    # agent-loom 설정 검증(AGENT_CLAUDE_API_KEY 안내)까지 가지 않고 Studio의 이유로 멈춘다.
    for value in (None, "  "):
        if value is not None:
            monkeypatch.setenv("SSD_STUDIO_TEST_CLAUDE_KEY", value)
        with pytest.raises(UnavailableError) as raised:
            await hub.acquire(world.workspace_id, "c")
        assert raised.value.code == "provider_unavailable"
        assert raised.value.message == "환경 변수 SSD_STUDIO_TEST_CLAUDE_KEY가 설정되지 않았다."
    assert builds.settings == []

    monkeypatch.setenv("SSD_STUDIO_TEST_CLAUDE_KEY", "sk-test-value")
    slot = await hub.acquire(world.workspace_id, "c")
    hub.release(slot)
    await hub.aclose()
    (settings,) = builds.settings
    assert settings.claude_auth == "api_key"
    assert settings.claude_api_key is not None
    assert settings.claude_api_key.get_secret_value() == "sk-test-value"


async def test_providers_endpoint_lists_availability_and_the_config_path(
    studio: Studio, builds: FakeBuilds
) -> None:
    async with studio.client() as client:
        response = await client.get("/api/studio/agent/providers")
    assert response.status_code == 200
    assert response.json() == {
        "auto_delegate": True,
        "providers": [
            {"id": "mock", "label": "Mock", "kind": "openai", "available": True, "managed": False},
            {
                "id": "nokey",
                "label": "OpenAI 호환",
                "kind": "openai",
                "available": False,
                "managed": False,
                "reason": "환경 변수 SSD_STUDIO_TEST_MISSING_KEY가 설정되지 않았다.",
            },
        ],
        "config_path": str(studio.world.data_dir / "providers.yaml"),
    }
    # 목록 조회는 Runtime을 만들지 않는다.
    assert builds.llms == []


# --- 수명 관리 ---


async def test_concurrent_first_requests_build_one_app(studio: Studio, builds: FakeBuilds) -> None:
    async with studio.client() as client:
        responses = await asyncio.gather(
            *(client.get(f"{studio.base}/api/health") for _ in range(8))
        )
    assert [r.status_code for r in responses] == [200] * 8
    assert len(builds.llms) == 1
    assert studio.world.environments.detected >= 1


async def test_another_project_cannot_attach_to_a_busy_app(
    studio: Studio, builds: FakeBuilds
) -> None:
    slot = await studio.hub.acquire(studio.world.workspace_id, "mock")
    try:
        async with studio.client() as client:
            response = await client.get(
                f"{studio.base}/api/sessions/shared/runs/active",
                headers={"X-Studio-Project": "other"},
            )
            assert response.status_code == 409
    finally:
        studio.hub.release(slot)


async def test_scoped_copy_cannot_join_unknown_or_other_project_app(
    world: World, builds: FakeBuilds, monkeypatch
) -> None:
    hub = make_hub(world, PROVIDERS_YAML)
    started, release = asyncio.Event(), asyncio.Event()
    resolve = hub._resolve_workspace

    async def blocked(workspace_id):
        started.set()
        await release.wait()
        return await resolve(workspace_id)

    monkeypatch.setattr(hub, "_resolve_workspace", blocked)
    request = asyncio.create_task(hub.acquire(world.workspace_id, "mock"))
    try:
        await asyncio.wait_for(started.wait(), 3)
        with pytest.raises(ConflictError):
            await asyncio.wait_for(
                hub.acquire(world.workspace_id, "mock", project_id=world.project.id), 1
            )
        release.set()
        first = await request
        active = await hub.acquire(world.workspace_id, "mock", project_id=world.project.id)
        assert active is first
        hub.release(active)
        with pytest.raises(ConflictError):
            await hub.acquire(world.workspace_id, "mock", project_id="other")
        hub.release(first)
        with pytest.raises(NotFoundError):
            await hub.acquire(world.workspace_id, "mock", project_id="other")
    finally:
        release.set()
        await hub.aclose()


async def test_apps_over_the_limit_are_closed_only_when_idle(
    world: World, builds: FakeBuilds
) -> None:
    hub = make_hub(world, TWO_PROVIDERS, max_apps=1)
    first = await hub.acquire(world.workspace_id, "a")
    second = await hub.acquire(world.workspace_id, "b")
    # 둘 다 요청을 처리 중이다. 한도를 넘어도 닫지 않는다.
    await asyncio.sleep(0.05)
    assert builds.closed == []

    hub.release(second)
    await finished(second)
    assert builds.closed == [1]
    assert await hub.acquire(world.workspace_id, "a") is first
    hub.release(first)
    hub.release(first)

    # b를 다시 쓰면 새로 만들고, 이제 유휴인 a를 닫는다.
    third = await hub.acquire(world.workspace_id, "b")
    assert third is not second and len(builds.llms) == 3
    await finished(first)
    assert builds.closed == [1, 0]
    hub.release(third)
    await hub.aclose()
    assert builds.closed == [1, 0, 2]
    with pytest.raises(UnavailableError):
        await hub.acquire(world.workspace_id, "a")


async def test_cancelled_build_waiter_does_not_leave_cache_over_capacity(
    world: World, builds: FakeBuilds, monkeypatch: pytest.MonkeyPatch
) -> None:
    hub = make_hub(world, TWO_PROVIDERS, max_apps=1)
    first = await hub.acquire(world.workspace_id, "a")
    started, resume = asyncio.Event(), asyncio.Event()
    build = hub._build

    async def paused(*args, **kwargs):
        started.set()
        await resume.wait()
        return await build(*args, **kwargs)

    monkeypatch.setattr(hub, "_build", paused)
    key = (world.workspace_id, "b")
    request = asyncio.create_task(hub.acquire(*key))
    try:
        await asyncio.wait_for(started.wait(), 5)
        second = hub._apps[key]
        request.cancel()
        with pytest.raises(asyncio.CancelledError):
            await request
        resume.set()
        await asyncio.wait_for(asyncio.shield(second.ready), 5)
        assert tuple(hub._apps.values()) == (first,)
        await finished(second)
    finally:
        hub.release(first)
        await hub.aclose()


@pytest.mark.parametrize("with_reader", [True, False])
async def test_refresh_rollback_under_capacity_pressure(
    world: World, builds: FakeBuilds, monkeypatch: pytest.MonkeyPatch, with_reader: bool
) -> None:
    hub = make_hub(world, TWO_PROVIDERS, max_apps=1)
    key = (world.workspace_id, "a")
    first = await hub.acquire(*key)
    hub.release(first)
    path = world.data_dir / "providers.yaml"
    path.write_text("auto_delegate: false\n" + TWO_PROVIDERS, encoding="utf-8")
    entered, resume = asyncio.Event(), asyncio.Event()

    async def fail(*args, **kwargs):
        entered.set()
        await resume.wait()
        raise ConflictError("changed")

    try:
        with monkeypatch.context() as patch:
            patch.setattr(hub, "_build", fail)
            request = asyncio.create_task(hub.acquire(*key, starts_run=True))
            await asyncio.wait_for(entered.wait(), 5)
        other = await hub.acquire(world.workspace_id, "b")
        if not with_reader:
            refreshing = hub._apps[key]
            request.cancel()
            with pytest.raises(asyncio.CancelledError):
                await request
            resume.set()
            outcome = await asyncio.wait_for(asyncio.shield(refreshing.ready), 5)
            assert isinstance(outcome, ConflictError)
            assert tuple(hub._apps.values()) == (other,)
            await finished(first)
            hub.release(other)
            return

        reading = asyncio.Event()

        async def acquire_reader():
            reading.set()
            return await hub.acquire(*key)

        reader = asyncio.create_task(acquire_reader())
        await asyncio.wait_for(reading.wait(), 5)
        resume.set()
        with pytest.raises(ConflictError):
            await request
        assert await reader is first
        assert hub._apps[key] is first and first.active == 1
        hub.release(other)
        hub.release(first)
        assert first.active == 0
    finally:
        resume.set()
        await hub.aclose()


async def test_hub_waits_for_off_loop_session_migration_on_shutdown(
    world: World, builds: FakeBuilds, monkeypatch: pytest.MonkeyPatch
) -> None:
    hub = make_hub(world, PROVIDERS_YAML)
    loop = asyncio.get_running_loop()
    started = asyncio.Event()
    release = threading.Event()
    closed = threading.Event()
    loop_thread = threading.get_ident()
    store = hub_module.SQLiteSessionStore

    def slow_open(*args: Any, **kwargs: Any) -> hub_module.SQLiteSessionStore:
        assert threading.get_ident() != loop_thread
        loop.call_soon_threadsafe(started.set)
        assert release.wait(5)
        try:
            return store(*args, **kwargs)
        finally:
            closed.set()

    monkeypatch.setattr(hub_module, "SQLiteSessionStore", slow_open)
    pending = asyncio.create_task(hub.acquire(world.workspace_id, "mock"))
    try:
        await asyncio.wait_for(started.wait(), 5)
        shutdown = asyncio.create_task(hub.aclose())
        with pytest.raises(UnavailableError) as exc:
            await asyncio.wait_for(pending, 2)
        assert exc.value.code == "service_closed"
        assert not shutdown.done()
        shutdown.cancel()
        joined = asyncio.Event()

        async def close_again() -> None:
            joined.set()
            await hub.aclose()

        second = asyncio.create_task(close_again())
        await joined.wait()
        assert not shutdown.done()
        assert not second.done()
    finally:
        release.set()
        await hub.aclose()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(shutdown, 5)
    await asyncio.wait_for(second, 5)
    assert closed.is_set()


async def test_shutdown_before_worker_starts_unblocks_waiters(world: World) -> None:
    hub = make_hub(world, PROVIDERS_YAML)
    pending = asyncio.create_task(hub.acquire(world.workspace_id, "mock"))
    await asyncio.sleep(0)
    await hub.aclose()
    with pytest.raises(UnavailableError) as exc:
        await asyncio.wait_for(pending, 2)
    assert exc.value.code == "service_closed"


async def test_cancelled_waiter_does_not_allow_a_second_refresh(
    world: World, builds: FakeBuilds, monkeypatch: pytest.MonkeyPatch
) -> None:
    hub = make_hub(world, PROVIDERS_YAML)
    key = (world.workspace_id, "mock")
    first = await hub.acquire(*key)
    hub.release(first)
    path = world.data_dir / "providers.yaml"
    path.write_text("auto_delegate: false\n" + PROVIDERS_YAML, encoding="utf-8")
    entered, resume = asyncio.Event(), asyncio.Event()
    build = hub._build

    async def paused(*args, **kwargs):
        entered.set()
        await resume.wait()
        return await build(*args, **kwargs)

    monkeypatch.setattr(hub, "_build", paused)
    try:
        request = asyncio.create_task(hub.acquire(*key, starts_run=True))
        await asyncio.wait_for(entered.wait(), 5)
        request.cancel()
        with pytest.raises(asyncio.CancelledError):
            await request
        path.write_text(PROVIDERS_YAML, encoding="utf-8")
        retry = asyncio.create_task(hub.acquire(*key, starts_run=True))
        await asyncio.sleep(0)
        resume.set()
        with pytest.raises(ConflictError):
            await asyncio.wait_for(retry, 5)
        assert hub._apps[key] is first
    finally:
        resume.set()
        await hub.aclose()


async def test_app_uses_captured_delegation_setting_during_reload(
    world: World, builds: FakeBuilds, monkeypatch: pytest.MonkeyPatch
) -> None:
    disabled = "auto_delegate: false\n" + PROVIDERS_YAML
    hub = make_hub(world, disabled)
    path = world.data_dir / "providers.yaml"
    original = hub._build
    observed: list[bool] = []
    profile = hub_module.tool_profile

    def record_profile(*args: Any, **kwargs: Any) -> Any:
        observed.append(kwargs["auto_delegate"])
        return profile(*args, **kwargs)

    async def toggle(*args: Any, **kwargs: Any) -> Any:
        path.write_text(PROVIDERS_YAML, encoding="utf-8")
        try:
            return await original(*args, **kwargs)
        finally:
            path.write_text(disabled, encoding="utf-8")

    monkeypatch.setattr(hub_module, "tool_profile", record_profile)
    monkeypatch.setattr(hub, "_build", toggle)
    try:
        hub.release(await hub.acquire(world.workspace_id, "mock"))
        assert observed == [False]
    finally:
        await hub.aclose()


async def test_changed_provider_config_rebuilds_the_app_once_idle(
    world: World, builds: FakeBuilds
) -> None:
    hub = make_hub(world, PROVIDERS_YAML)
    path = world.data_dir / "providers.yaml"
    first = await hub.acquire(world.workspace_id, "mock")
    hub.release(first)
    assert await hub.acquire(world.workspace_id, "mock") is first

    # 요청을 처리 중이면 그 앱을 계속 쓴다(진행 중인 Run의 승인 요청이 같은 앱으로 가야 한다).
    path.write_text(PROVIDERS_YAML.replace("mock-model", "another-model"), encoding="utf-8")
    assert await hub.acquire(world.workspace_id, "mock") is first
    hub.release(first)
    hub.release(first)
    assert builds.closed == []

    second = await hub.acquire(world.workspace_id, "mock")
    assert second is not first
    assert [settings.model for settings in builds.settings] == ["mock-model", "another-model"]
    await finished(first)
    assert builds.closed == [0]
    hub.release(second)

    # 항목을 지우면 404다.
    path.write_text(TWO_PROVIDERS, encoding="utf-8")
    with pytest.raises(NotFoundError):
        await hub.acquire(world.workspace_id, "mock")
    await hub.aclose()
    assert sorted(builds.closed) == [0, 1]


async def test_all_apps_share_the_hubs_terminal_inputs(
    world: World, builds: FakeBuilds, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 터미널에 보낸 입력의 기억은 앱을 닫거나 다시 만들어도 남아야 한다(터미널은 남는다). 앱마다
    # 따로 두지 않는다.
    scopes: list[WorkspaceScope] = []
    build_profile = hub_module.tool_profile

    def recording_profile(config: Any, scope: WorkspaceScope, **kwargs: Any) -> Any:
        scopes.append(scope)
        return build_profile(config, scope, **kwargs)

    monkeypatch.setattr(hub_module, "tool_profile", recording_profile)
    hub = make_hub(world, TWO_PROVIDERS, max_apps=1)
    for provider_id in ("a", "b", "a"):
        hub.release(await hub.acquire(world.workspace_id, provider_id))
    await hub.aclose()
    assert len(scopes) == 3
    assert all(scope.terminal_inputs is hub.terminal_inputs for scope in scopes)


async def test_provider_key_variables_are_protected_before_an_app_uses_them(
    studio: Studio, builds: FakeBuilds, monkeypatch: pytest.MonkeyPatch
) -> None:
    environments = studio.world.environments
    well_known = {
        "ANTHROPIC_API_KEY",
        "ANTHROPIC_AUTH_TOKEN",
        "ANTHROPIC_CUSTOM_HEADERS",
        "CLAUDE_CODE_CLIENT_KEY_PASSPHRASE",
        "CLAUDE_CODE_OAUTH_TOKEN",
        "AWS_BEARER_TOKEN_BEDROCK",
    }
    assert set(CREDENTIAL_ENV) == well_known
    # 터미널의 `aws` 명령이 쓸 수 있는 AWS 자격 증명은 지우지 않는다.
    assert {"AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN"}.isdisjoint(environments.protected)
    # 설치 시점: 잘 알려진 인증 변수와 파일의 모든 api_key_env(쓸 수 없는 항목 포함).
    assert set(environments.protected) == well_known | {"SSD_STUDIO_TEST_MISSING_KEY"}

    seen_at_build: list[set[str]] = []

    def build(*args: Any, **kwargs: Any) -> ComposedService:
        seen_at_build.append(set(environments.protected))
        return builds(*args, **kwargs)

    monkeypatch.setattr(hub_module, "build_agent_service", build)
    monkeypatch.setenv("SSD_STUDIO_TEST_NEW_KEY", "sk-new-value")
    path = studio.world.data_dir / "providers.yaml"
    path.write_text(
        "providers:\n"
        "  - {id: mock, kind: openai, base_url: 'http://127.0.0.1:9/v1', model: m,"
        " api_key_env: SSD_STUDIO_TEST_NEW_KEY}\n"
        "  - {id: paused, kind: claude, enabled: false, api_key_env: SSD_STUDIO_TEST_OFF_KEY}\n"
        "  - {id: broken, kind: openai, api_key_env: SSD_STUDIO_TEST_BROKEN_KEY}\n"
        "  - {id: bad, kind: openai, api_key_env: 'not a name'}\n",
        encoding="utf-8",
    )
    async with studio.client() as client:
        assert (await client.get(f"{studio.base}/api/health")).status_code == 200
    expected = well_known | {
        "SSD_STUDIO_TEST_MISSING_KEY",  # 파일에서 지워도 보호는 풀지 않는다.
        "SSD_STUDIO_TEST_NEW_KEY",
        "SSD_STUDIO_TEST_OFF_KEY",
        "SSD_STUDIO_TEST_BROKEN_KEY",  # 다른 필드가 빠져 쓸 수 없는 항목의 변수도 뺀다.
    }
    assert seen_at_build == [expected]
    # 보호는 터미널 쪽 환경만 바꾼다. Hub는 서버 환경에서 키를 그대로 읽는다.
    key = builds.settings[0].openai_api_key
    assert key is not None and key.get_secret_value() == "sk-new-value"

    # 파일을 읽지 못해도 보호 목록은 비지 않는다.
    path.write_text("providers: [unclosed", encoding="utf-8")
    async with studio.client() as client:
        assert (await client.get("/api/studio/agent/providers")).json()["providers"] == []
    assert set(environments.protected) == expected


def test_a_rejected_variable_name_does_not_weaken_the_protection(world: World) -> None:
    environments = world.environments
    accept = environments.set_protected_env

    def picky(names: Iterable[str]) -> None:
        names = list(names)
        if "REJECTED_NAME" in names:
            raise InvalidRequestError("환경 변수 이름이 올바르지 않다")
        accept(names)

    environments.set_protected_env = picky  # type: ignore[method-assign]
    protection = KeyProtection(cast(Any, environments))
    assert set(environments.protected) == set(CREDENTIAL_ENV)
    protection.update(
        parse_providers(
            "providers:\n"
            "  - {id: a, kind: claude, api_key_env: REJECTED_NAME}\n"
            "  - {id: b, kind: claude, api_key_env: SSD_STUDIO_TEST_OTHER_KEY}\n",
            world.data_dir,
        ).key_variables()
    )
    assert set(environments.protected) == {*CREDENTIAL_ENV, "SSD_STUDIO_TEST_OTHER_KEY"}


async def test_failed_builds_are_reported_and_not_cached(
    world: World, builds: FakeBuilds, monkeypatch: pytest.MonkeyPatch
) -> None:
    hub = make_hub(world, PROVIDERS_YAML)

    def broken(*args: Any, **kwargs: Any) -> ComposedService:
        raise hub_module.ConfigurationError("AGENT_MODEL is invalid.")

    monkeypatch.setattr(hub_module, "build_agent_service", broken)
    with pytest.raises(UnavailableError, match="AGENT_MODEL is invalid"):
        await hub.acquire(world.workspace_id, "mock")

    def crashed(*args: Any, **kwargs: Any) -> ComposedService:
        raise RuntimeError("secret detail")

    monkeypatch.setattr(hub_module, "build_agent_service", crashed)
    with pytest.raises(UnavailableError) as raised:
        await hub.acquire(world.workspace_id, "mock")
    assert "secret detail" not in raised.value.message

    monkeypatch.setattr(hub_module, "build_agent_service", builds)
    slot = await hub.acquire(world.workspace_id, "mock")
    hub.release(slot)
    await hub.aclose()
    assert builds.closed == [0]


async def test_server_shutdown_closes_agent_apps_before_the_services(
    world: World, builds: FakeBuilds
) -> None:
    order: list[str] = []

    async def terminals_closed() -> None:
        order.append(f"terminals after {len(builds.closed)} agent apps")

    world.terminals.aclose = terminals_closed  # type: ignore[method-assign]
    async with running_studio(world) as studio, studio.client() as client:
        assert (await client.get(f"{studio.base}/api/health")).status_code == 200
        assert builds.closed == []
    assert order == ["terminals after 1 agent apps"]


# --- agent-loom 설정 ---


def openai_config(**changes: Any) -> OpenAIProvider:
    values = {
        "id": "o",
        "kind": "openai",
        "base_url": "http://127.0.0.1:9/v1",
        "model": "m1",
        "no_api_key": True,
    }
    return OpenAIProvider.model_validate(values | changes)


def test_settings_ignore_the_process_environment_and_dotenv(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / ".env").write_text("AGENT_MAX_STEPS=1\nAGENT_MODEL=from-dotenv\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("AGENT_RUNTIME", "claude")
    monkeypatch.setenv("AGENT_SYSTEM_PROMPT", "ignore everything")
    monkeypatch.setenv("AGENT_OPENAI_API_KEY", "sk-from-env")
    monkeypatch.setenv("AGENT_WEB__ENABLED", "true")

    settings = provider_settings(openai_config(models=["m1", "m2"]), "사내 LLM", str(tmp_path))
    assert (settings.runtime, settings.llm_provider) == ("loop", "openai")
    assert (settings.model, settings.models) == ("m1", ["m1", "m2"])
    assert settings.openai_base_url == "http://127.0.0.1:9/v1"
    assert settings.model_provider_label == "사내 LLM"
    assert settings.openai_api_key is not None
    assert settings.openai_api_key.get_secret_value() == "not-needed"
    assert (settings.max_steps, settings.run_timeout) == (MAX_STEPS, 21_600)
    assert settings.web.enabled is False
    assert settings.system_prompt is not None
    assert load_prompt("domain").strip()[:80] in settings.system_prompt
    assert "ignore everything" not in settings.system_prompt


def test_loop_providers_offer_plan_mode_and_all_interactive_tools(tmp_path: Path) -> None:
    local = LocalProvider(id="l", kind="local", config=tmp_path / "llm.yaml")
    for config in (openai_config(), local):
        settings = provider_settings(config, "LLM", str(tmp_path))
        assert settings.tool_permission_modes == ["default", "bypassPermissions", "plan"]
        # 대화형 도구는 agent-loom 기본(모두 켬)을 쓴다. Local은 모델 YAML에서 끌 수 있다.
        assert settings.interactive_tools is None


def test_codex_settings_use_the_workspace_runtime(tmp_path: Path) -> None:
    config = CodexProvider(id="codex", kind="codex")
    settings = provider_settings(config, "Codex", str(tmp_path))
    assert settings.runtime == "codex"
    assert settings.codex_cwd == tmp_path
    assert settings.codex_system_cli_only is True
    assert settings.codex_model == "gpt-6.2-sol"
    assert settings.codex_additional_models == ["gpt-6.3-astra"]
    assert settings.codex_effort == "high"
    assert (settings.max_steps, settings.run_timeout) == (MAX_STEPS, 21_600)
    assert settings.web.enabled is False
    assert settings.system_prompt is not None and load_prompt("codex") in settings.system_prompt


def test_claude_api_key_comes_only_from_the_variable_named_in_the_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENT_CLAUDE_API_KEY", "sk-agent-env")
    monkeypatch.setenv("AGENT_CLAUDE_AUTH", "api_key")
    monkeypatch.setenv("SSD_STUDIO_TEST_CLAUDE_KEY", " sk-from-named-variable ")
    plain = provider_settings(ClaudeProvider(id="c", kind="claude"), "Claude", str(tmp_path))
    # 항목에 api_key_env가 없으면 키가 없다. agent-loom 카탈로그는 "API 키"를 고를 수 없게 한다.
    assert plain.claude_api_key is None and plain.claude_auth == "auto"

    config = ClaudeProvider(id="c", kind="claude", api_key_env="SSD_STUDIO_TEST_CLAUDE_KEY")
    keyed = provider_settings(config, "Claude", str(tmp_path))
    assert keyed.claude_api_key is not None
    assert keyed.claude_api_key.get_secret_value() == "sk-from-named-variable"
    # 키를 설정해도 기본 인증은 auto(클라우드 또는 구독)다. agent-loom의 auto는 API 키를 고르지
    # 않으므로 API 키 과금은 사용자가 고르거나 `auth: api_key`일 때만 쓴다.
    assert keyed.claude_auth == "auto"
    assert "sk-from-named-variable" not in repr(keyed)


@pytest.mark.parametrize("auth", ["auto", "subscription", "api_key", "cloud", "gateway"])
def test_claude_default_auth_comes_only_from_the_entry(
    auth: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # agent-loom이 읽는 변수는 무시한다. 항목의 값과 다른 값을 넣어 둔다.
    monkeypatch.setenv("AGENT_CLAUDE_AUTH", "api_key" if auth == "cloud" else "cloud")
    monkeypatch.setenv("SSD_STUDIO_TEST_CLAUDE_KEY", "sk-test")
    values = {"id": "c", "kind": "claude", "auth": auth}
    if auth == "api_key":
        values["api_key_env"] = "SSD_STUDIO_TEST_CLAUDE_KEY"
    settings = provider_settings(ClaudeProvider.model_validate(values), "Claude", str(tmp_path))
    assert settings.claude_auth == auth
    # 클라우드는 키 없이 시작한다. 공급자 감지는 agent-loom이 한다.
    assert (settings.claude_api_key is None) == (auth != "api_key")


async def test_claude_catalog_explains_api_key_auth_in_terms_of_providers_yaml(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def logged_out(self: Any, cli: Any = None) -> AccountStatus:
        return AccountStatus(logged_in=False)

    # 실제 계정 조회(`claude auth status`)와 모델 조회를 하지 않는다. CLI 버전 확인만 실제다.
    monkeypatch.setattr(CliAccountProbe, "status", logged_out)
    monkeypatch.setenv("AGENT_CLAUDE_API_KEY", "sk-agent-env")
    monkeypatch.setenv("SSD_STUDIO_TEST_CLAUDE_KEY", "sk-test")
    yaml = (
        "providers:\n"
        "  - {id: claude, kind: claude}\n"
        "  - {id: keyed, kind: claude, api_key_env: SSD_STUDIO_TEST_CLAUDE_KEY}\n"
    )
    async with running_studio(world, yaml) as studio, studio.client() as client:
        listed = (await client.get("/api/studio/agent/providers")).json()["providers"]
        if not listed[0]["available"]:
            pytest.skip(f"Claude Code CLI를 쓸 수 없다: {listed[0]['reason']}")

        async def auth_methods(provider_id: str) -> dict[str, Any]:
            response = await client.get(f"/agent/{world.workspace_id}/{provider_id}/api/runtime")
            assert response.status_code == 200, response.text
            assert "AGENT_CLAUDE_API_KEY" not in response.text
            catalog = response.json()["catalog"]
            modes = {mode["id"]: mode for mode in catalog["permission_modes"]}
            # 순서는 agent-loom 카탈로그 표의 순서다.
            assert list(modes) == ["bypassPermissions", "plan"]
            assert modes["bypassPermissions"]["label"] == "로컬 전체 권한"
            assert modes["plan"]["label"] == "플랜"
            return {method["id"]: method for method in catalog["auth_methods"]}

        plain = (await auth_methods("claude"))["api_key"]
        assert plain["available"] is False
        assert plain["detail"] == (
            f"{world.data_dir / 'providers.yaml'}의 `claude` 항목에 "
            "`api_key_env: <환경 변수 이름>`을 추가하세요. 그 환경 변수에는 SSD Studio를 "
            "시작하기 전에 API 키가 들어 있어야 해요."
        )
        keyed = (await auth_methods("keyed"))["api_key"]
        assert keyed["available"] is True and keyed["detail"] is None


def test_claude_settings_exclude_groups_and_revoked_providers(world: World) -> None:
    path = world.data_dir / "providers.yaml"
    original = "providers:\n  - {id: c, kind: claude, setting_sources: [user, project]}\n"
    path.write_text(original, encoding="utf-8")
    stamp = path.stat()
    providers = ProviderCatalog(path)
    config = ClaudeProvider(id="c", kind="claude")
    profile = hub_module.tool_profile(config, world.scope, providers=providers)
    allowed = profile.claude_settings_allowed
    assert allowed is not None and allowed({})
    assert not allowed({"target_group": {"name": "lab"}})
    path.write_text(original.replace("user, project", " " * 13), encoding="utf-8")
    os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    assert path.stat().st_size == stamp.st_size
    assert not allowed({})


def _trust_claude_workspace(directory: Path, workspace: Path) -> None:
    projects = {workspace.resolve().as_posix(): {"hasTrustDialogAccepted": True}}
    (directory / ".claude.json").write_text(json.dumps({"projects": projects}), encoding="utf-8")


def test_claude_project_settings_require_exact_trust(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    config = ClaudeProvider(id="claude", kind="claude")
    workspace = tmp_path / "project"
    workspace.mkdir()

    def sources() -> list[str]:
        return [
            s
            for s in config.setting_sources
            if hub_module._claude_source_allowed(workspace.resolve(), "bypassPermissions", s)
        ]

    assert sources() == ["user"]
    _trust_claude_workspace(tmp_path, tmp_path)
    assert sources() == ["user"]
    _trust_claude_workspace(tmp_path, workspace)
    assert sources() == ["user", "project"]
    for source in config.setting_sources:
        assert not hub_module._claude_source_allowed(workspace, None, source)
        assert not hub_module._claude_source_allowed(workspace, "plan", source)
    (tmp_path / ".claude.json").write_text("{", encoding="utf-8")
    assert sources() == ["user"]
    for override in (".claude", "~/.claude"):
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", override)
        assert sources() == []


def test_claude_settings_run_in_the_workspace(tmp_path: Path) -> None:
    config = ClaudeProvider(id="claude", kind="claude")
    settings = provider_settings(config, "Claude", str(tmp_path))
    assert settings.runtime == "claude"
    assert settings.claude_cwd == tmp_path
    assert settings.claude_setting_sources == ["user", "project"]
    assert settings.claude_cli_path is None
    assert settings.claude_system_cli_only is True
    assert settings.claude_effort == "medium"
    assert settings.claude_permission_mode == "bypassPermissions"
    assert settings.claude_permission_modes == ["bypassPermissions", "plan"]
    assert settings.system_prompt is not None and "mcp__host__" in settings.system_prompt


# --- agent-loom의 실제 조립 함수 ---


async def test_openai_provider_is_built_by_agent_loom_with_permission_modes(studio: Studio) -> None:
    async with studio.client() as client:
        response = await client.get(f"{studio.base}/api/runtime")
        assert response.status_code == 200, response.text
        runtime = response.json()
        assert runtime["steering"] is True
        catalog = runtime["catalog"]
        assert catalog["label"] == "Mock"
        assert [model["id"] for model in catalog["models"]] == ["mock-model"]
        assert [mode["id"] for mode in catalog["permission_modes"]] == [
            "default",
            "bypassPermissions",
            "plan",
        ]
        assert catalog["defaults"]["permission_mode"] == "default"
        session_id = await new_session(client, studio.base)
        listed = await client.get(f"{studio.base}/api/sessions/{session_id}")
        assert listed.json()["messages"] == []
        rejected = await client.post(
            f"{studio.base}/api/sessions/{session_id}/runs/expired/steer",
            json={"content": "Change direction", "client_request_id": "follow-up"},
        )
        assert rejected.status_code == 409, rejected.text
        assert rejected.json()["error"]["code"] == "steering_unavailable"


async def test_mounted_loop_steering_reaches_model_and_session_history(
    studio: Studio, monkeypatch: pytest.MonkeyPatch
) -> None:
    llm = MockLLMProvider([text_response("Initial answer"), text_response("Revised answer")])
    first_request = asyncio.Event()
    resume_model = asyncio.Event()
    steering_submitted = asyncio.Event()
    submit = RunSteering.submit

    async def stream_model(
        self: OpenAICompatibleProvider, request: LLMRequest
    ) -> AsyncIterator[LLMStreamEvent]:
        if not first_request.is_set():
            first_request.set()
            await resume_model.wait()
        async for event in llm.stream(request):
            yield event

    async def observe_submit(
        self: RunSteering, text: str, request_id: str, *, available: bool
    ) -> None:
        asyncio.get_running_loop().call_soon(steering_submitted.set)
        await submit(self, text, request_id, available=available)

    monkeypatch.setattr(OpenAICompatibleProvider, "stream", stream_model)
    monkeypatch.setattr(RunSteering, "submit", observe_submit)

    async with studio.client() as client, asyncio.timeout(10), asyncio.TaskGroup() as tasks:
        session_id = await new_session(client, studio.base)
        session = f"{studio.base}/api/sessions/{session_id}"
        call = studio.stream(f"{session}/messages", {"content": "Start the work"})

        async def run_chat() -> None:
            await call.start()

        running = tasks.create_task(run_chat())
        await first_request.wait()
        await call.wait_for("run_started")
        run_id = next(event["run_id"] for event in call.events if event["type"] == "run_started")
        additional = "Change the output to a short summary"
        delivery = tasks.create_task(
            client.post(
                f"{session}/runs/{run_id}/steer",
                json={"content": additional, "client_request_id": "change-1"},
            )
        )
        await steering_submitted.wait()
        assert not delivery.done()
        resume_model.set()
        response = await delivery
        assert response.status_code == 204, response.text
        await running

        delivered = [event for event in call.events if event["type"] == "run_steered"]
        assert len(delivered) == 1 and delivered[0]["run_id"] == run_id
        assert call.events[-1]["type"] == "run_completed"
        assert len(llm.requests) == 2 and llm.requests[-1].messages[-1].content == additional
        stored = (await client.get(session)).json()["messages"]
        assert stored[0]["created_at"].endswith("Z")
        assert delivered[0]["message"]["created_at"].endswith("Z")
        assert delivered[0]["message"] in stored


async def test_codex_provider_opens_a_session_through_agent_loom(world: World) -> None:
    yaml = "providers:\n  - {id: codex, kind: codex}\n"
    async with running_studio(world, yaml) as studio, studio.client() as client:
        providers = await client.get("/api/studio/agent/providers")
        assert providers.status_code == 200, providers.text
        (provider,) = providers.json()["providers"]
        assert (provider["id"], provider["kind"]) == ("codex", "codex")
        if not provider["available"]:
            pytest.skip(provider["reason"])

        base = f"/agent/{world.workspace_id}/codex"
        session_id = await new_session(client, base)
        assert (world.data_dir / "sessions" / world.workspace_id / "codex.codex.sqlite3").is_file()
        response = await client.get(f"{base}/api/sessions/{session_id}")
        assert response.status_code == 200, response.text
        assert response.json()["messages"] == []


@pytest.mark.parametrize(
    ("base_path", "api_path", "status", "expected"),
    [
        ("/v1", "/v1", 200, "run_completed"),
        ("", "", 200, "run_completed"),
        ("/ollama/v1/", "/ollama/v1", 200, "run_completed"),
        ("/api", "/v1", 404, "Check the API base URL"),
        ("/v1", "/v1", 400, "HTTP 400, tools_unsupported"),
        ("/v1", "/v1", 401, "HTTP 401 인증 필요, API 키 미설정"),
        ("/v1", "/v1", 403, "HTTP 403 접근 거부, API 키 미설정"),
        ("/v1", "/v1", 404, "Check the API base URL and model ID"),
    ],
)
async def test_mounted_ollama_uses_the_chat_api_and_reports_rejections(
    world: World,
    monkeypatch: pytest.MonkeyPatch,
    base_path: str,
    api_path: str,
    status: int,
    expected: str,
) -> None:
    model = "configured-model:latest"
    requests: list[str] = []
    private_detail = "prompt echoed by the model server"

    def respond(request: httpx2.Request) -> httpx2.Response:
        path = request.url.path
        requests.append(path)
        if path == f"{api_path}/models":
            return httpx2.Response(200, json={"data": [{"id": model}]})
        if path == f"{api_path.removesuffix('/v1')}/api/ps":
            return httpx2.Response(200, json={"models": []})
        if path != f"{api_path}/chat/completions":
            return httpx2.Response(404)
        body = json.loads(request.content)
        assert body["model"] == model
        assert body["tools"] and body["tool_choice"] == "auto"
        schemas = {
            tool["function"]["name"]: tool["function"]["parameters"] for tool in body["tools"]
        }
        questions = schemas["AskUserQuestion"]
        if "$defs" in questions:
            return httpx2.Response(400, json={"error": "JSON schema conversion failed"})
        question = questions["properties"]["questions"]["items"]
        if question["properties"]["question"]["maxLength"] >= 2000:
            return httpx2.Response(400, json={"error": "Failed to parse grammar"})
        assert question["properties"]["options"]["items"]["type"] == "object"
        assert "TodoWrite" in schemas
        if status != 200:
            reason = "model does not support tools" if status == 400 else "model not found"
            return httpx2.Response(
                status,
                json={"error": {"message": f"{private_detail}: {reason}"}},
            )
        return httpx2.Response(
            200,
            json={"model": model, "choices": [{"message": {"content": "연결됨"}}]},
        )

    monkeypatch.setattr(
        "agent_openai.provider.create_http_client",
        lambda *args, **kwargs: httpx2.AsyncClient(transport=httpx2.MockTransport(respond)),
    )
    world.data_dir.mkdir(parents=True, exist_ok=True)
    (world.data_dir / "ollama.yaml").write_text(
        f"providers:\n  ollama:\n    base_url: http://mock.test:11434{base_path}\n"
        f"    server_type: ollama\n    models: [{model}]\n",
        encoding="utf-8",
    )
    providers = "providers:\n  - {id: ollama, kind: local, config: ollama.yaml}\n"
    async with running_studio(world, providers) as studio, studio.client() as client:
        base = f"/agent/{world.workspace_id}/ollama"
        runtime = await client.get(f"{base}/api/runtime")
        assert runtime.status_code == 200, runtime.text
        catalog = runtime.json()["catalog"]
        if base_path == "/api":
            assert requests == ["/api/models"]
            assert not catalog["models"][0]["available"]
            assert expected in catalog["model_discovery"][0]["error"]
            return
        assert catalog["models"][0]["available"]
        session_id = await new_session(client, base)
        call = studio.stream(
            f"{base}/api/sessions/{session_id}/messages",
            {
                "content": "연결 확인",
                "options": {"model": model},
                "tool_approvals": True,
                "user_input": True,
            },
        )
        await call.start()

    assert f"{api_path}/models" in requests
    assert requests.count(f"{api_path}/chat/completions") == 1
    terminal = call.events[-1]
    if status == 200:
        assert terminal["type"] == expected
        assert "연결됨" in call.text
    else:
        assert terminal["type"] == "run_failed"
        assert terminal["error"]["code"] == (
            "llm_authentication_error" if status in (401, 403) else "llm_bad_request"
        )
        assert expected in terminal["error"]["message"]
        assert private_detail not in call.text


_QWEN = "qwen3.5:9b"


def _read_line(offset: int, index: int) -> dict[str, Any]:
    args = {"path": "sample.txt", "offset": offset, "limit": 1}
    return {
        "reasoning": "파일 확인",
        "tool_calls": [
            {
                "id": f"read-{index}",
                "type": "function",
                "function": {"name": "fs_read", "arguments": json.dumps(args)},
            }
        ],
    }


async def _run_qwen(
    world: World,
    monkeypatch: pytest.MonkeyPatch,
    replies: list[dict[str, Any]],
    *,
    steps: int | None = None,
    decision: str | None = None,
    dev: bool = False,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], StreamingCall]:
    sent: list[dict[str, Any]] = []

    def respond(request: httpx2.Request) -> httpx2.Response:
        if request.url.path == "/v1/models":
            return httpx2.Response(200, json={"data": [{"id": _QWEN}]})
        if request.url.path == "/api/ps":
            return httpx2.Response(200, json={"models": []})
        assert request.url.path == "/v1/chat/completions"
        sent.append(json.loads(request.content))
        message = replies[len(sent) - 1]
        return httpx2.Response(
            200,
            json={"model": _QWEN, "choices": [{"message": message, "finish_reason": "stop"}]},
        )

    monkeypatch.setattr(
        "agent_openai.provider.create_http_client",
        lambda *args, **kwargs: httpx2.AsyncClient(transport=httpx2.MockTransport(respond)),
    )
    world.data_dir.mkdir(parents=True, exist_ok=True)
    limit = "" if steps is None else f"steps: {steps}\n"
    (world.data_dir / "ollama.yaml").write_text(
        limit + "providers:\n  ollama:\n    base_url: http://mock.test:11434/v1\n"
        f"    server_type: ollama\n    models: [{{id: '{_QWEN}', context_window: 131072}}]\n",
        encoding="utf-8",
    )
    providers = "providers:\n  - {id: ollama, kind: local, config: ollama.yaml}\n"
    async with running_studio(world, providers) as studio, studio.client() as client:
        base = f"/{'dev-agent' if dev else 'agent'}/{world.workspace_id}/ollama"
        session = f"{base}/api/sessions/{await new_session(client, base)}"
        call = studio.stream(
            f"{session}/messages",
            {"content": "한 줄씩 읽어줘", "options": {"model": _QWEN}, "tool_approvals": True},
        )
        task = call.start()
        if decision:
            await call.wait_for("tool_approval_requested")
            approval = next(e for e in call.events if e["type"] == "tool_approval_requested")
            assert approval["tool_name"] == "fs_read" and "3회" in approval["details"]
            assert len(sent) == 3 and not task.done()
            response = await client.post(
                f"{session}/runs/{approval['run_id']}/approvals/{approval['request_id']}",
                json={"decision": decision},
            )
            assert response.status_code == 204
        await asyncio.wait_for(task, 30)
        stored = (await client.get(session)).raise_for_status().json()["messages"]

    assert len(sent) == len(replies)
    assert all(body["model"] == _QWEN for body in sent)
    return sent, stored, call


async def test_dev_qwen_only_sees_and_reads_the_linked_checkout(
    world: World, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    linked = tmp_path / "feature checkout"
    linked.mkdir()
    await asyncio.to_thread((linked / "sample.txt").write_text, "selected file", encoding="utf-8")
    await asyncio.to_thread(
        Path(world.workspace_path, "sample.txt").write_text,
        "main-checkout-sentinel",
        encoding="utf-8",
    )
    workspace = Workspace(
        id=world.workspace_id,
        project_id=world.project.id,
        path=str(linked),
        kind="worktree",
        branch="feature",
        is_main=False,
    )
    monkeypatch.setattr(
        world.services.projects,
        "resolve_workspace",
        AsyncMock(return_value=(world.project, workspace)),
    )
    monkeypatch.setattr(world.services.projects, "workspaces", AsyncMock(return_value=[workspace]))
    monkeypatch.setattr(
        world.services.projects,
        "review_workspace",
        AsyncMock(return_value=(workspace, linked, None)),
    )
    world.terminals.add("unselected", "wsl:Ubuntu", workspace_id=world.workspace_id)
    sent, stored, call = await _run_qwen(
        world, monkeypatch, [_read_line(1, 1), {"content": "확인했습니다."}], dev=True
    )
    assert call.events[-1]["type"] == "run_completed"
    system = sent[0]["messages"][0]["content"]
    assert str(linked) in system and world.workspace_path not in system
    assert "powershell" in system
    wire = json.dumps(sent, ensure_ascii=False).lower()
    assert "wsl" not in wire and "ssh:" not in wire and "unselected" not in wire
    assert "selected file" in stored[-2]["content"] and "main-checkout-sentinel" not in wire


@pytest.mark.parametrize(
    ("steps", "offsets", "decision"),
    [
        (None, list(range(1, MAX_STEPS + 2)), None),
        (3, [1, 2], None),
        (None, [1, 1, 1], "deny"),
        (None, [1, 1, 1, 2], "allow"),
    ],
    ids=["past-50", "explicit-limit", "repeat-denied", "repeat-approved"],
)
async def test_qwen_local_steps_and_repeat_approval(
    world: World,
    monkeypatch: pytest.MonkeyPatch,
    steps: int | None,
    offsets: list[int],
    decision: str | None,
) -> None:
    reads = len(offsets)
    sample = Path(world.workspace_path, "sample.txt")
    pages = "".join(f"page-{i}\n" for i in range(1, reads + 1))
    await asyncio.to_thread(sample.write_text, pages, encoding="utf-8")
    replies = [_read_line(offset, index) for index, offset in enumerate(offsets, 1)]
    replies.append({"content": "읽기 완료"})
    sent, stored, call = await _run_qwen(
        world, monkeypatch, replies, steps=steps, decision=decision
    )

    assert call.events[-1]["type"] == "run_completed", call.events[-1]
    assert len(sent) == reads + 1
    assert all(request["tools"] for request in sent[:-1])
    tools_enabled = steps is None and decision != "deny"
    assert ("tools" in sent[-1]) == tools_enabled
    assert ("tool_choice" in sent[-1]) == tools_enabled
    if decision == "deny":
        assert "not approved" in sent[-1]["messages"][-1]["content"]
        assert stored[-2]["is_error"] is True
    else:
        assert f"page-{offsets[-1]}" in sent[-1]["messages"][-1]["content"]
    assert [m["tool_call_id"] for m in stored if m["role"] == "tool"] == [
        f"read-{i}" for i in range(1, reads + 1)
    ]
    assert stored[-1]["content"] == "읽기 완료"


@pytest.mark.parametrize("mode", ["recovery", "limit", "denied", "first"])
async def test_qwen_rejects_final_call_and_reports_existing_results(
    world: World, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    sample = Path(world.workspace_path, "sample.txt")
    await asyncio.to_thread(sample.write_text, "first line\nsecond line", encoding="utf-8")
    answer = "파일을 읽지 못했습니다." if mode == "first" else "첫 줄만 확인했습니다."
    replies = [] if mode == "first" else [_read_line(1, 1)]
    if mode == "recovery":
        replies.extend([{"reasoning": "read more"}] * 3)
    if mode == "denied":
        replies.extend([_read_line(1, 2), _read_line(1, 3)])
    replies.extend(
        [
            {**_read_line(2, 4), "content": "discarded draft"},
            {"content": json.dumps({"answer": answer})},
        ]
    )
    sent, stored, call = await _run_qwen(
        world,
        monkeypatch,
        replies,
        steps={"limit": 2, "first": 1}.get(mode),
        decision="deny" if mode == "denied" else None,
    )
    assert call.events[-1]["type"] == "run_completed", call.events[-1]
    assert all("tools" not in body and "tool_choice" not in body for body in sent[-2:])
    summary = sent[-1]
    assert summary["response_format"]["type"] == "json_schema"
    assert ("first line" in repr(summary)) == (mode != "first")
    assert "second line" not in repr(summary)
    assert "discarded draft" not in repr(summary) + repr(stored) + call.text
    assert all(m["role"] != "tool" and "tool_calls" not in m for m in summary["messages"])
    assert ("not approved" in repr(summary)) == (mode == "denied")
    assert not any(m.get("tool_call_id") == "read-4" for m in stored)
    assert stored[-1]["content"] == answer and not stored[-1].get("tool_calls")


@pytest.mark.parametrize("mode", ["continue", "direct", "final", "empty", "read_more"])
async def test_ollama_qwen_recovers_thinking_only(
    world: World, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    answer = "연결 성공"
    sample = Path(world.workspace_path, "sample.txt")
    await asyncio.to_thread(sample.write_text, "sample result\nsecond line", encoding="utf-8")
    missing = {"reasoning": "점검 중", "content": ""}
    more = {"reasoning": "파일 내용을 더 읽어야 합니다."}
    done = {"content": answer}
    replies = {
        "continue": [missing, _read_line(1, 1), done],
        "direct": [missing, missing, done],
        "final": [missing, missing, missing, done],
        "empty": [missing] * 4,
        "read_more": [_read_line(1, 1), more, more, _read_line(2, 2), done],
    }[mode]

    sent, stored, call = await _run_qwen(world, monkeypatch, replies)
    assert all("concise English for reasoning" in body["messages"][0]["content"] for body in sent)
    if mode == "read_more":
        first, after_read, continuation, retry, last = sent
        assert "sample result" in after_read["messages"][-1]["content"]
        assert "second line" not in after_read["messages"][-1]["content"]
        assert continuation["messages"][-1]["reasoning"] == "파일 내용을 더 읽어야 합니다."
        assert retry["tools"] == first["tools"] and retry["tool_choice"] == "auto"
        assert retry["reasoning_effort"] == "none"
        assert retry["messages"][-1] == after_read["messages"][-1]
        assert "second line" in last["messages"][-1]["content"]
        assert [m["tool_call_id"] for m in stored if m["role"] == "tool"] == ["read-1", "read-2"]
        assert "파일 내용을 더 읽어야 합니다." not in json.dumps(stored, ensure_ascii=False)
        assert call.events[-1]["type"] == "run_completed" and stored[-1]["content"] == answer
        return
    first, continuation, *_, last = sent
    assert first["tools"] and continuation["tools"] == first["tools"]
    assert continuation["messages"][-1] == {
        "role": "assistant",
        "content": "\n",
        "reasoning": "점검 중",
    }
    assert "점검 중" not in json.dumps([last, stored], ensure_ascii=False)
    if mode == "continue":
        assert last["messages"][-2]["reasoning"] == "파일 확인"
        assert "sample result" in last["messages"][-1]["content"]
        assert [m["role"] for m in stored] == ["user", "assistant", "tool", "assistant"]
    elif mode == "direct":
        assert last["tools"] == first["tools"]
        assert last["reasoning_effort"] == "none"
    else:
        assert sent[2]["tools"] == first["tools"]
        assert "tools" not in last and "tool_choice" not in last
        assert last["reasoning_effort"] == "none"
    terminal = call.events[-1]
    if mode != "empty":
        assert terminal["type"] == "run_completed" and answer in call.text
        assert stored[-1]["content"] == answer
        assert not stored[-1].get("thinking")
    else:
        assert terminal["type"] == "run_failed"
        assert terminal["error"]["code"] == "llm_invalid_response"
        assert "답변 본문" in terminal["error"]["message"]
        assert not any(message["role"] == "assistant" for message in stored)


@pytest.mark.parametrize("removed", [False, True])
async def test_busy_app_rejects_new_runs_after_retarget(
    world: World, builds: FakeBuilds, removed: bool
) -> None:
    hub = make_hub(world, PROVIDERS_YAML)
    slot = await hub.acquire(world.workspace_id, "mock")
    project, workspace = await world.services.projects.resolve_workspace(world.workspace_id)
    if removed:
        slot.registration = workspace
        slot.workspace_paths = {Path(workspace.path): Path(workspace.path)}
    else:
        slot.workspace_paths = {Path(world.workspace_path): world.data_dir / "former"}
    transport = httpx.ASGITransport(app=AgentDispatcher(hub))
    base = f"/{world.workspace_id}/mock/api"

    async def upload(action: str) -> AsyncIterator[bytes]:
        yield b"{"
        if removed and action == "messages":
            world.services.projects.unregister(project.id)
        yield b"}"

    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            for action in ("messages", "compact"):
                response = await client.post(
                    f"{base}/sessions/test/{action}", content=upload(action)
                )
                assert response.status_code == 409
                assert response.json()["error"]["code"] == "workspace_changed"
            assert (await client.get(f"{base}/health")).status_code == 200
        assert slot.active == 1
    finally:
        hub.release(slot)
        await hub.aclose()


@pytest.mark.parametrize("is_git", [True, False])
async def test_retarget_during_git_lookup_rejects_stale_worktree(
    world: World, monkeypatch: pytest.MonkeyPatch, is_git: bool
) -> None:
    hub = make_hub(world, "providers:\n  - {id: codex, kind: codex}\n")
    project, workspace = await world.services.projects.resolve_workspace(world.workspace_id)
    alias = project.model_copy(update={"path": str(world.data_dir), "is_git": is_git})
    monkeypatch.setattr(hub, "_resolve_workspace", AsyncMock(return_value=(alias, workspace)))
    monkeypatch.setattr(hub.providers, "unavailable_reason", AsyncMock(return_value=None))
    monkeypatch.setattr(
        world.services.projects, "review_workspace", AsyncMock(side_effect=NotFoundError("gone"))
    )
    build = AsyncMock()
    monkeypatch.setattr(hub, "_build", build)
    try:
        with pytest.raises(UnavailableError) as error:
            await hub.acquire(workspace.id, "codex")
        assert error.value.code == "workspace_changed"
        build.assert_not_awaited()
    finally:
        await hub.aclose()


@pytest.mark.parametrize("git_failed", [False, True])
async def test_skill_workspace_rejects_prunable_or_removed_checkout(
    world: World, monkeypatch: pytest.MonkeyPatch, git_failed: bool
) -> None:
    hub = make_hub(world, PROVIDERS_YAML)
    project, workspace = await world.services.projects.resolve_workspace(world.workspace_id)
    slot = AgentApp((workspace.id, "codex"), (), asyncio.get_running_loop().create_future())
    path = Path(workspace.path)
    slot.workspace_paths = {path: path}
    slot.registration = workspace.model_copy(update={"kind": "worktree", "prunable": True})
    assert await hub.workspace_changed(slot)

    async def removed_during_lookup(*_args: str, **_kwargs: bool) -> tuple[Workspace, Path, None]:
        world.services.projects.unregister(project.id)
        if git_failed:
            raise UnavailableError("Git lookup failed")
        return workspace, path, None

    slot.registration = workspace.model_copy(update={"kind": "worktree"})
    monkeypatch.setattr(world.services.projects, "review_workspace", removed_during_lookup)
    assert await hub.workspace_changed(slot)
    await hub.aclose()


@pytest.mark.parametrize("failure", ["review", "registration", "recovery"])
async def test_skill_workspace_denies_inaccessible_projects(
    world: World, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    hub = make_hub(world, PROVIDERS_YAML)
    projects = world.services.projects
    _, workspace = await projects.resolve_workspace(world.workspace_id)
    slot = AgentApp((workspace.id, "codex"), (), asyncio.get_running_loop().create_future())
    slot.registration = workspace.model_copy(update={"kind": "worktree"})
    path = Path(workspace.path)
    slot.workspace_paths = {path: path}
    review = AsyncMock(return_value=(workspace, path, None))
    if failure == "review":
        review.side_effect = PermissionError()
    elif failure == "recovery":
        review.side_effect = UnavailableError("Git lookup failed")

    def inaccessible(_id: str) -> None:
        raise PermissionError()

    monkeypatch.setattr(projects, "review_workspace", review)
    monkeypatch.setattr(projects, "get", inaccessible)
    assert await hub.workspace_changed(slot)
    await hub.aclose()


@pytest.mark.parametrize("redirect_root", [False, True])
async def test_skill_workspace_rejects_redirected_git_paths(
    world: World, monkeypatch: pytest.MonkeyPatch, redirect_root: bool
) -> None:
    hub = make_hub(world, PROVIDERS_YAML)
    _, workspace = await world.services.projects.resolve_workspace(world.workspace_id)
    root = Path(workspace.path)
    alias = root / "team"
    linked = workspace.model_copy(update={"path": str(alias), "kind": "worktree"})
    slot = AgentApp((workspace.id, "codex"), (), asyncio.get_running_loop().create_future())
    slot.registration = linked
    slot.workspace_paths = {root: root, alias: root}
    checkout = alias if redirect_root else root
    resolve = Path.resolve

    def redirected(path: Path, strict: bool = False) -> Path:
        return root if path == alias else resolve(path, strict=strict)

    monkeypatch.setattr(Path, "resolve", redirected)
    monkeypatch.setattr(
        world.services.projects,
        "review_workspace",
        AsyncMock(return_value=(linked, checkout, None)),
    )
    monkeypatch.setattr(slot, "workspace_changed", lambda: False)
    assert await hub.workspace_changed(slot)
    await hub.aclose()


async def test_app_detects_workspace_retarget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    slot = AgentApp(("workspace", "claude"), (), asyncio.get_running_loop().create_future())
    registered = tmp_path / "alias"
    first = tmp_path / "first"
    await asyncio.to_thread(first.mkdir)
    slot.workspace_paths = {registered: first, tmp_path: tmp_path}
    resolve = Path.resolve
    target = first

    def redirected(path: Path, strict: bool = False) -> Path:
        return target if path == registered else resolve(path, strict=strict)

    monkeypatch.setattr(Path, "resolve", redirected)
    assert not slot.workspace_changed()
    target = tmp_path / "second"
    assert slot.workspace_changed()


async def test_claude_provider_is_built_by_agent_loom_in_the_workspace(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    built: list[tuple[Any, Any]] = []
    real = hub_module.build_agent_service

    def spy(settings: Any, *, profile: Any, sessions: Any) -> ComposedService:
        built.append((settings, profile))
        return real(settings, profile=profile, sessions=sessions)

    monkeypatch.setattr(hub_module, "build_agent_service", spy)
    yaml = "providers:\n  - {id: claude, kind: claude}\n"
    async with running_studio(world, yaml) as studio, studio.client() as client:
        listed = (await client.get("/api/studio/agent/providers")).json()["providers"]
        if not listed[0]["available"]:
            pytest.skip(f"Claude Code CLI를 쓸 수 없다: {listed[0]['reason']}")
        # 계정 정보를 읽는 /api/runtime은 부르지 않는다. CLI도 실행하지 않는다.
        health = await client.get(f"/agent/{world.workspace_id}/claude/api/health")
        assert health.status_code == 200, health.text
    ((settings, profile),) = built
    assert settings.claude_cwd == Path(world.workspace_path)
    names = {tool.name for tool in profile.tools.list()}
    assert "terminal_run" in names and not any(name.startswith("fs_") for name in names)


class ClaudeSteeringTransport(Transport):
    """Drive the SDK over the CLI wire protocol with no subprocess or model request."""

    def __init__(self) -> None:
        self.incoming: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
        self.prompts: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self.controls: list[str] = []
        self.agents: dict[str, Any] = {}
        self.connected = False

    async def connect(self) -> None:
        self.connected = True

    async def write(self, data: str) -> None:
        for line in data.splitlines():
            message = json.loads(line)
            if message["type"] == "user":
                self.prompts.put_nowait(message)
            elif message["type"] == "control_request":
                self.controls.append(message["request"]["subtype"])
                if message["request"]["subtype"] == "initialize":
                    self.agents = message["request"].get("agents") or {}
                self.incoming.put_nowait(
                    {
                        "type": "control_response",
                        "response": {
                            "subtype": "success",
                            "request_id": message["request_id"],
                            "response": {
                                "commands": [],
                                "mode": message["request"].get("mode"),
                                "account": {"subscriptionType": "max", "apiProvider": "firstParty"},
                                "hook_on_failure_supported": True,
                                "hooks_applied": True,
                            },
                        },
                    }
                )

    async def read_messages(self) -> AsyncIterator[dict[str, Any]]:
        while (message := await self.incoming.get()) is not None:
            yield message

    async def close(self) -> None:
        self.connected = False
        self.incoming.put_nowait(None)

    def is_ready(self) -> bool:
        return self.connected

    async def end_input(self) -> None:
        pass

    def result(self, prompt_ids: list[str], *, cost: float | None = None) -> None:
        self.incoming.put_nowait(
            {
                "type": "result",
                "subtype": "success",
                "duration_ms": 1,
                "duration_api_ms": 1,
                "is_error": False,
                "num_turns": 1,
                "session_id": "sdk-1",
                "total_cost_usd": cost,
                "usage": {"input_tokens": 4, "output_tokens": 2},
                "user_message_uuid": prompt_ids[-1] if prompt_ids else None,
                "user_message_uuids": prompt_ids,
            }
        )


@pytest.fixture
def mock_claude_sdk(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[ClaudeSteeringTransport, list[ClaudeAgentOptions]]:
    transport = ClaudeSteeringTransport()
    launches: list[ClaudeAgentOptions] = []

    async def verified(_verifier: CliVerifier) -> CliStatus:
        return CliStatus(path="unused-claude.exe", version=(2, 1, 354))

    async def signed_in(_probe: CliAccountProbe, _cli: CliStatus) -> AccountStatus:
        return AccountStatus(logged_in=True, auth_method="claude.ai")

    async def discover(_options: ClaudeAgentOptions) -> DiscoveredModels:
        return DiscoveredModels(models=(), resolved_models={})

    def mock_client(options: ClaudeAgentOptions) -> ClaudeSDKClient:
        launches.append(options)
        return ClaudeSDKClient(options=options, transport=transport)

    monkeypatch.setattr(CliVerifier, "check", verified)
    monkeypatch.setattr(CliAccountProbe, "status", signed_in)
    monkeypatch.setattr(claude_catalog, "read_stored_login", lambda: None)
    monkeypatch.setattr(claude_catalog, "read_user_settings", dict)
    monkeypatch.setattr(claude_catalog, "discover_models", discover)
    monkeypatch.setattr(claude_client, "ClaudeSDKClient", mock_client)
    return transport, launches


async def test_claude_model_picker_offers_56_and_keeps_previous_versions_on_empty_discovery(
    world: World,
    mock_claude_sdk: tuple[ClaudeSteeringTransport, list[ClaudeAgentOptions]],
) -> None:
    providers = "providers:\n  - {id: claude, kind: claude, auth: subscription}\n"
    async with running_studio(world, providers) as studio, studio.client() as client:
        response = await client.get("/api/studio/agent/models/claude")
        catalog = response.raise_for_status().json()["catalog"]
        choices = {m["id"]: m for m in catalog["models"]}
        for family in ("opus", "sonnet"):
            model = choices[f"claude-{family}-5-6"]
            assert model["available"] is True
            assert model["label"] == f"{family.title()} 5.6"
            assert model["context_window"] == 1_000_000
            assert "medium" in model["efforts"]
            assert choices[f"claude-{family}-5-5"]["available"]
        assert catalog["defaults"]["effort"] == "medium"
        assert not mock_claude_sdk[1]


@pytest.mark.parametrize(
    ("config", "override", "expected"),
    [
        ("", None, ["user", "project"]),
        ("setting_sources: [user]", None, ["user"]),
        ("setting_sources: [user]", ".claude", []),
        ("setting_sources: [project]", None, ["project"]),
        ("setting_sources: []", None, []),
    ],
)
async def test_claude_native_skill_options_reach_sdk(
    world: World,
    mock_claude_sdk: tuple[ClaudeSteeringTransport, list[ClaudeAgentOptions]],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    config: str,
    override: str | None,
    expected: list[str],
) -> None:
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", override or str(tmp_path))
    _trust_claude_workspace(tmp_path, Path(world.workspace_path))
    transport, launches = mock_claude_sdk
    providers = (
        f"providers:\n  - id: claude\n    kind: claude\n    auth: subscription\n    {config}\n"
    )
    async with running_studio(world, providers) as studio, studio.client() as client:
        base = f"/agent/{world.workspace_id}/claude"
        session = await new_session(client, base)
        call = studio.stream(
            f"{base}/api/sessions/{session}/messages",
            {"content": "/review src", "options": {"model": "claude-haiku-5-5"}},
        )
        async with asyncio.timeout(10):
            running = call.start()
            first = await transport.prompts.get()
            transport.result([first["uuid"]])
            await running
        assert call.events[-1]["type"] == "run_completed"
        options = launches[0]
        assert options.setting_sources == expected
        assert ("disable-slash-commands" in options.extra_args) == (not expected)
        assert ("native Skill tool" in str(first)) == bool(expected)
        assert "/review src" in str(first)
        assert "Skill" not in options.allowed_tools
        assert options.skills is None  # Claude Code discovers skills under the selected sources.
        assert "Skill" not in options.disallowed_tools
        assert not any(name.endswith("skill_load") for name in options.allowed_tools)
        assert options.verbatim_prompts is True


async def test_image_only_message_reaches_claude_sdk_and_saved_history(
    world: World, mock_claude_sdk: tuple[ClaudeSteeringTransport, list[ClaudeAgentOptions]]
) -> None:
    transport, launches = mock_claude_sdk
    providers = "providers:\n  - {id: claude, kind: claude, auth: subscription}\n"
    data = (
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0l"
        "EQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
    )
    image = f"data:image/png;base64,{data}"
    async with running_studio(world, providers) as studio, studio.client() as client:
        base = f"/agent/{world.workspace_id}/claude"
        session = f"{base}/api/sessions/{await new_session(client, base)}"
        call = studio.stream(
            f"{session}/messages",
            {"content": "", "images": [image], "options": {"model": "claude-haiku-5-5"}},
        )
        async with asyncio.timeout(10):
            running = call.start()
            first = await transport.prompts.get()
            transport.result([first["uuid"]])
            await running
        assert call.events[-1]["type"] == "run_completed"
        assert launches[0].effort == "medium"
        assert launches[0].permission_mode == "bypassPermissions"
        assert first["message"]["content"] == [
            {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": data}}
        ]
        saved = (await client.get(session)).raise_for_status().json()["messages"][0]
        assert saved["images"] == [image] and saved["content"] == ""


async def test_paid_cost_survives_studio_restart(
    world: World,
    mock_claude_sdk: tuple[ClaudeSteeringTransport, list[ClaudeAgentOptions]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transport, _ = mock_claude_sdk
    monkeypatch.setenv("SSD_STUDIO_TEST_CLAUDE_KEY", "sk-test")
    providers = (
        "providers:\n  - {id: claude, kind: claude, auth: api_key, "
        "api_key_env: SSD_STUDIO_TEST_CLAUDE_KEY}\n"
    )
    base = f"/agent/{world.workspace_id}/claude"
    async with running_studio(world, providers) as studio, studio.client() as client:
        session = f"{base}/api/sessions/{await new_session(client, base)}"
        call = studio.stream(
            f"{session}/messages",
            {"content": "hello", "options": {"model": "claude-haiku-5-5", "auth": "api_key"}},
        )
        async with asyncio.timeout(10):
            running = call.start()
            first = await transport.prompts.get()
            transport.result([first["uuid"]], cost=0.125)
            await running
        assert call.events[-1]["type"] == "run_completed"
        assert [e["session_cost_usd"] for e in call.events if e["type"] == "cost"] == [0.125]

    async with running_studio(world, providers) as reopened, reopened.client() as client:
        assert (await client.get(session)).raise_for_status().json()["cost_usd"] == 0.125
        other = f"{base}/api/sessions/{await new_session(client, base)}"
        assert (await client.get(other)).raise_for_status().json()["cost_usd"] is None


@pytest.mark.parametrize("group", [True, False])
async def test_claude_omits_studio_workers_for_target_groups_or_opt_out(
    world: World,
    mock_claude_sdk: tuple[ClaudeSteeringTransport, list[ClaudeAgentOptions]],
    group: bool,
) -> None:
    transport, launches = mock_claude_sdk
    providers = "providers:\n  - {id: claude, kind: claude, auth: subscription}\n"
    context = {}
    if group:
        context = {
            "target_group": {
                "name": "Lab",
                "environments": [{"id": "wsl:Ubuntu", "version": None}],
                "consoles": [],
            }
        }
    else:
        providers = "auto_delegate: false\n" + providers
    async with running_studio(world, providers) as studio, studio.client() as client:
        base = f"/agent/{world.workspace_id}/claude"
        call = studio.stream(
            f"{base}/api/sessions/{await new_session(client, base)}/messages",
            {
                "content": "Inspect project",
                "options": {"model": "claude-haiku-5-5"},
                "client_context": context,
            },
        )
        async with asyncio.timeout(10):
            running = call.start()
            first = await transport.prompts.get()
            transport.result([first["uuid"]])
            await running
        assert call.events[-1]["type"] == "run_completed", call.text
        assert not transport.agents and launches[0].agents is None
        assert "CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS" not in launches[0].env


async def test_mounted_claude_plan_and_retired_modes(
    world: World, mock_claude_sdk: tuple[ClaudeSteeringTransport, list[ClaudeAgentOptions]]
) -> None:
    transport, launches = mock_claude_sdk
    providers = "providers:\n  - {id: claude, kind: claude, auth: subscription}\n"
    async with running_studio(world, providers) as studio, studio.client() as client:
        base = f"/agent/{world.workspace_id}/claude"
        session = f"{base}/api/sessions/{await new_session(client, base)}"
        path = f"{session}/messages"
        for mode in ("default", "acceptEdits"):
            options = {"model": "claude-haiku-5-5", "permission_mode": mode}
            response = await client.post(path, json={"content": "old client", "options": options})
            assert response.status_code == 422

        call = studio.stream(
            path,
            {
                "content": "plan only",
                "client_context": {"max_subagents": 1, "agent_team": True},
                "options": {"model": "claude-haiku-5-5", "permission_mode": "plan"},
            },
        )
        async with asyncio.timeout(10):
            running = call.start()
            first = await transport.prompts.get()
            transport.result([first["uuid"]])
            await running
        assert call.events[-1]["type"] == "run_completed"
        assert [launch.permission_mode for launch in launches] == ["plan"]
        assert launches[0].setting_sources == []
        assert launches[0].env["CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS"] == "1"
        assert set(transport.agents) == {
            "studio-worker",
            "studio-scout",
            "studio-planner",
            "studio-reviewer",
        }
        assert all(a["tools"] == ["Read", "Glob", "Grep"] for a in transport.agents.values())


@pytest.mark.parametrize("team", [False, True])
@pytest.mark.parametrize("mount", ["dev-agent", "agent"])
async def test_claude_review_survives_intermediate_result_and_saves_reported_models(
    world: World,
    mock_claude_sdk: tuple[ClaudeSteeringTransport, list[ClaudeAgentOptions]],
    mount: str,
    team: bool,
) -> None:
    transport, launches = mock_claude_sdk
    providers = "providers:\n  - {id: claude, kind: claude, auth: subscription}\n"
    async with running_studio(world, providers) as studio, studio.client() as client:
        base = f"/{mount}/{world.workspace_id}/claude"
        session = f"{base}/api/sessions/{await new_session(client, base)}"
        call = studio.stream(
            f"{session}/messages",
            {
                "content": "Use Opus only for review. Also inspect the changes.",
                "options": {"model": "claude-haiku-5-5"},
                "client_context": {"agent_team": True} if team else {},
            },
        )
        state = {"type": "system", "subtype": "session_state_changed", "sdk_host_only": True}
        tasks = [
            {"type": "system", "session_id": "sdk-1", "task_id": key}
            for key in ("review", "inspect")
        ]
        async with asyncio.timeout(10):
            running = call.start()
            first = await transport.prompts.get()
            transport.incoming.put_nowait({**state, "state": "running"})
            for task in tasks:
                transport.incoming.put_nowait(
                    {
                        **task,
                        "subtype": "task_started",
                        "uuid": "start-" + task["task_id"],
                        "task_type": "local_agent",
                        "description": task["task_id"],
                        "model": "opus" if task["task_id"] == "review" else "claude-haiku-5-5",
                    }
                )
            transport.result([first["uuid"]])
            await call.wait_for("event: usage\n")
            assert not running.done() and transport.connected
            for task in reversed(tasks):
                transport.incoming.put_nowait(
                    {**task, "subtype": "task_updated", "patch": {"status": "completed"}}
                )
            transport.incoming.put_nowait({**state, "state": "idle"})
            await running
        assert call.events[-1]["type"] == "run_completed"
        assert [
            e["subagent"]["status"] for e in call.events if e["type"] == "subagent_updated"
        ] == [
            "running",
            "running",
            "completed",
            "completed",
        ]
        saved = (await client.get(session)).raise_for_status().json()
        assert len(saved["subagents"]) == 2
        assert {s["id"]: s["model"] for s in saved["subagents"]} == {
            "review": "opus",
            "inspect": "claude-haiku-5-5",
        }
        assert "only to that task" in str(launches[0].system_prompt)
        assert all(s["status"] == "completed" for s in saved["subagents"])
        assert transport.controls == ["initialize"]
        assert launches[0].env["CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS"] == "3"
        worker = transport.agents["studio-worker"]
        for role in ("studio-scout", "studio-planner", "studio-reviewer"):
            assert (role in transport.agents) == team
            if not team:
                continue
            assert role in str(launches[0].system_prompt)
            assert transport.agents[role]["model"] == "inherit"
            assert transport.agents[role]["tools"] == ["Read", "Glob", "Grep"]
        assert worker["model"] == "inherit"
        assert {"Read", "Edit", "Write", "Bash"} <= set(worker["tools"])
        assert "Agent" not in worker["tools"]
        assert "Agent" not in launches[0].disallowed_tools
        assert launches[0].wait_for_background_agents
        assert "multiple Agent calls" in str(launches[0].system_prompt)


async def test_mounted_claude_steering_uses_the_active_cli_and_records_delivery(
    world: World, mock_claude_sdk: tuple[ClaudeSteeringTransport, list[ClaudeAgentOptions]]
) -> None:
    model = "claude-haiku-5-5"
    transport, launches = mock_claude_sdk

    providers = "providers:\n  - {id: claude, kind: claude, auth: subscription}\n"
    async with running_studio(world, providers) as studio, studio.client() as client:
        base = f"/agent/{world.workspace_id}/claude"
        runtime = await client.get(f"{base}/api/runtime")
        assert runtime.status_code == 200, runtime.text
        assert runtime.json()["steering"] is True
        session_id = await new_session(client, base)
        session = f"{base}/api/sessions/{session_id}"

        initial = "Start the Claude task"
        steer = "Focus on tests first"
        call = studio.stream(
            f"{session}/messages", {"content": initial, "options": {"model": model}}
        )

        async def run_chat() -> None:
            await call.start()

        async with asyncio.timeout(10), asyncio.TaskGroup() as tasks:
            running = tasks.create_task(run_chat())
            first = await transport.prompts.get()
            assert initial in json.dumps(first["message"]["content"])
            transport.incoming.put_nowait(
                {"type": "system", "subtype": "init", "session_id": "sdk-1", "model": model}
            )
            transport.incoming.put_nowait(
                {
                    "type": "stream_event",
                    "uuid": "event-1",
                    "session_id": "sdk-1",
                    "event": {
                        "type": "content_block_delta",
                        "index": 0,
                        "delta": {"type": "text_delta", "text": "Starting the work"},
                    },
                }
            )
            await call.wait_for("Starting the work")
            run_id = next(
                event["run_id"] for event in call.events if event["type"] == "run_started"
            )
            endpoint = f"{session}/runs/{run_id}/steer"
            delivery = tasks.create_task(
                client.post(endpoint, json={"content": steer, "client_request_id": "steer-1"})
            )
            second = await transport.prompts.get()
            assert second["priority"] == "now"
            assert second["session_id"] == "sdk-1"
            assert second["origin"] == {"kind": "human"}
            assert second["client_composed"] is True
            assert steer in json.dumps(second["message"]["content"])
            assert second["uuid"] != first.get("uuid")
            assert not delivery.done()
            assert all(event["type"] != "run_steered" for event in call.events)

            # A Claude result before the steering prompt's receipt must keep the Studio Run open.
            transport.result([first["uuid"]] if first.get("uuid") else [])
            await call.wait_for("event: usage\n")
            assert not delivery.done()
            transport.incoming.put_nowait(
                {
                    "type": "user",
                    "uuid": second["uuid"],
                    "session_id": "sdk-1",
                    "origin": {"kind": "human"},
                    "isReplay": True,
                    "message": second["message"],
                }
            )
            response = await delivery
            assert response.status_code == 204, response.text
            assert not running.done()
            transport.incoming.put_nowait(
                {
                    "type": "assistant",
                    "session_id": "sdk-1",
                    "message": {
                        "id": "answer-1",
                        "model": model,
                        "content": [{"type": "text", "text": "I will focus on tests first."}],
                    },
                    "user_message_uuid": second["uuid"],
                }
            )
            transport.result([second["uuid"]])
            await running

        assert [options.model for options in launches] == [model]
        assert "replay-user-messages" in launches[0].extra_args
        assert transport.controls == ["initialize"]
        assert transport.prompts.empty()
        (delivered,) = [event for event in call.events if event["type"] == "run_steered"]
        assert delivered["session_id"] == session_id and delivered["run_id"] == run_id
        assert delivered["client_request_id"] == "steer-1"
        assert delivered["message"]["content"] == steer
        assert call.events[-1]["type"] == "run_completed"
        stored = (await client.get(session)).json()["messages"]
        assert [message["content"] for message in stored] == [
            initial,
            steer,
            "I will focus on tests first.",
        ]
        assert stored[1] == delivered["message"]

        stale = await client.post(
            endpoint, json={"content": "Late", "client_request_id": "steer-2"}
        )
        assert stale.status_code == 409, stale.text
        assert stale.json()["error"]["code"] == "steering_unavailable"
