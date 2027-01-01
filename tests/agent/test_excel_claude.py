"""Exercise the Claude adapter without starting any external processes."""

from collections.abc import AsyncIterator
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import claude_agent_sdk as sdk
import pytest
from agent_claude import AccountStatus, ClaudeCodeRuntime, CliAccountProbe, CliStatus, CliVerifier
from agent_claude import _catalog_state as claude_catalog
from agent_claude._models import DiscoveredModels
from agent_core import (
    Conversation,
    LLMError,
    ModelChoice,
    Principal,
    RunContext,
    RunOptions,
    ToolRegistry,
    UserMessage,
)
from agent_server.composition import WebToolProfile, build_agent_service

from ssd_studio.agent.capabilities import policy_for
from ssd_studio.agent.excel import PROMPT, ExcelTool
from ssd_studio.agent.hub import provider_settings
from ssd_studio.agent.providers import ClaudeProvider

from .conftest import World, running_studio

URL = "https://gateway.test/anthropic"
MODEL = "custom"
TOOL = "mcp__host__excel_plan"


@pytest.fixture
def gateway(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    """Mock the CLI boundary and keep gateway detection and catalog construction real."""
    monkeypatch.setenv("ANTHROPIC_BASE_URL", URL)
    monkeypatch.setenv("ANTHROPIC_MODEL", "gateway-default")
    monkeypatch.setattr(CliVerifier, "check", AsyncMock(return_value=CliStatus(path="fake-cli")))
    monkeypatch.setattr(
        CliAccountProbe, "status", AsyncMock(return_value=AccountStatus(logged_in=False))
    )
    monkeypatch.setattr(claude_catalog, "read_stored_login", lambda: None)
    monkeypatch.setattr(claude_catalog, "read_user_settings", dict)
    discover = AsyncMock(
        return_value=DiscoveredModels(
            models=tuple(
                ModelChoice(id=m, label=m) for m in ("gateway-default", "haiku", "custom")
            ),
            resolved_models={"haiku": "gateway-haiku", "custom": "custom-version"},
        )
    )
    monkeypatch.setattr(claude_catalog, "discover_models", discover)
    return discover


async def test_studios_share_gateway_catalog_and_planners_require_explicit_model(
    world: World, gateway: AsyncMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("SSD_STUDIO_EXCEL_AUTOMATION", raising=False)
    monkeypatch.delenv("SSD_STUDIO_EXCEL_EXPORT", raising=False)
    connect = AsyncMock(side_effect=AssertionError("No real Claude calls"))
    monkeypatch.setattr(ClaudeCodeRuntime, "run", connect)
    providers = "providers:\n  - {id: claude, kind: claude}\n"
    async with running_studio(world, providers) as studio, studio.client() as client:
        url = "/api/studio/agent/models/claude"
        (await client.get(url)).raise_for_status()
        for mount_name in ("agent", "dev-agent", "excel-agent", "db-agent"):
            path = f"/{mount_name}/{world.workspace_id}/claude/api/runtime"
            actual = (await client.get(path)).raise_for_status().json()["catalog"]
            assert [m["id"] for m in actual["models"]] == ["gateway-default", "haiku", "custom"]
            assert actual["defaults"]["model"] == "gateway-default"
            assert actual["defaults"]["auth"] == "gateway"
        assert gateway.await_count == 1
        (await client.post(url)).raise_for_status()
        assert gateway.await_count == 2
        assert all(call.args[0].setting_sources == [] for call in gateway.await_args_list)
        assert all(
            call.args[0].env["ANTHROPIC_BASE_URL"] == URL for call in gateway.await_args_list
        )
        base = f"/excel-agent/{world.workspace_id}/claude/api/sessions"
        sid = (await client.post(base)).raise_for_status().json()["id"]
        for options in ({}, {"model": "other"}):
            response = await client.post(
                f"{base}/{sid}/messages",
                json={
                    "content": "data",
                    "options": options,
                    "client_context": {"excel_book_id": "test-book"},
                },
            )
            assert response.status_code in (400, 422), response.text
        connect.assert_not_called()


@pytest.fixture
async def runtime(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, gateway: AsyncMock
) -> AsyncIterator[ClaudeCodeRuntime]:
    settings = provider_settings(
        ClaudeProvider(id="claude", kind="claude"), "Claude", str(tmp_path)
    )
    tools = [ExcelTool(Mock())]
    composed = build_agent_service(
        settings.model_copy(update={"system_prompt": PROMPT}),
        profile=WebToolProfile(
            tools=ToolRegistry(tools),
            tool_policy=policy_for(tools),
            context_providers=(),
            isolated_read_only=True,
        ),
    )
    instance = composed.service._runtime
    assert isinstance(instance, ClaudeCodeRuntime)
    monkeypatch.setattr(sdk.ClaudeSDKClient, "connect", AsyncMock())
    monkeypatch.setattr(sdk.ClaudeSDKClient, "disconnect", AsyncMock())
    monkeypatch.setattr(
        sdk.ClaudeSDKClient, "query", AsyncMock(side_effect=AssertionError("No SDK calls"))
    )
    try:
        yield instance
    finally:
        await composed.aclose()
        assert not instance._config.cwd.exists()


async def test_selected_alias_only_host_tool_and_in_memory_turns(
    runtime: ClaudeCodeRuntime,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    catalog = await runtime.catalog()
    assert [model.id for model in catalog.models] == ["gateway-default", "haiku", MODEL]
    assert catalog.defaults.model == "gateway-default"
    info = {"models": [{"value": MODEL, "resolvedModel": "custom-version"}]}
    monkeypatch.setattr(sdk.ClaudeSDKClient, "get_server_info", AsyncMock(return_value=info))
    prompts: list[str] = []

    async def send(client: sdk.ClaudeSDKClient, prompt: str) -> None:
        options = client.options
        assert options.env["ANTHROPIC_BASE_URL"] == URL
        assert options.model == MODEL and options.fallback_model is None
        assert options.allowed_tools == [TOOL] and options.tools == []
        assert options.strict_mcp_config and isinstance(options.mcp_servers, dict)
        assert list(options.mcp_servers) == ["host"]
        assert options.setting_sources == [] and options.skills == []
        assert options.system_prompt == PROMPT and options.verbatim_prompts
        assert options.resume is None and "no-session-persistence" in options.extra_args
        assert options.cwd and Path(options.cwd) != tmp_path
        assert options.permission_mode == "default" and options.can_use_tool is None
        prompts.append(prompt)

    async def replies(client: sdk.ClaudeSDKClient) -> AsyncIterator[sdk.Message]:
        yield sdk.AssistantMessage([sdk.ToolUseBlock("call", TOOL, {"action": "sheets"})], MODEL)
        yield sdk.UserMessage([sdk.ToolResultBlock("call", '{"result_id":"preview"}')])
        yield sdk.AssistantMessage([sdk.TextBlock("Ready")], MODEL)
        yield sdk.ResultMessage("success", 1, 1, False, 1, "fake-session")

    monkeypatch.setattr(sdk.ClaudeSDKClient, "query", send)
    monkeypatch.setattr(sdk.ClaudeSDKClient, "receive_response", replies)
    conversation = Conversation()
    for text in ("first turn", "second turn"):
        ctx = RunContext(
            run_id=text,
            session_id="studio",
            principal=Principal(user_id="test"),
            options=RunOptions(model=MODEL, auth="gateway", permission_mode="default"),
        )
        conversation.append(UserMessage(content=text))
        events = [event async for event in runtime.run(ctx, conversation)]
        assert conversation.continuation is None
        assert [event.tool_name for event in events if event.type == "tool_call_completed"] == [
            "excel_plan"
        ]
    assert len(prompts) == 2
    assert "first turn" in prompts[1] and "second turn" in prompts[1]


@pytest.mark.parametrize(
    "rows",
    [
        [],
        [{"value": "other"}],
        [{"value": MODEL, "available": False}],
        [{"value": MODEL, "resolvedModel": "unexpected"}],
    ],
)
async def test_unverified_model_never_sends_text(
    rows: list[dict[str, object]], runtime: ClaudeCodeRuntime, monkeypatch: pytest.MonkeyPatch
) -> None:
    send = AsyncMock()
    monkeypatch.setattr(sdk.ClaudeSDKClient, "query", send)
    monkeypatch.setattr(
        sdk.ClaudeSDKClient, "get_server_info", AsyncMock(return_value={"models": rows})
    )
    ctx = RunContext(
        run_id="run",
        session_id="studio",
        principal=Principal(user_id="test"),
        options=RunOptions(model=MODEL, auth="gateway", permission_mode="default"),
    )
    with pytest.raises(LLMError):
        async for _ in runtime.run(ctx, Conversation([UserMessage(content="never send")])):
            pass
    send.assert_not_called()
