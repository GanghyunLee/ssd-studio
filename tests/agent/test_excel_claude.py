"""Exercise the Claude adapter without starting any external processes."""

from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import claude_agent_sdk as sdk
import pytest
from agent_claude import CLAUDE_MODELS, ClaudeCodeRuntime
from agent_core import (
    Conversation,
    LLMError,
    Principal,
    RunContext,
    RunOptions,
    RuntimeCatalog,
    ToolRegistry,
    UserMessage,
)

from ssd_studio.agent.excel import PROMPT, ExcelTool
from ssd_studio.agent.hub import provider_settings
from ssd_studio.agent.planner_claude import PLANNER_CLAUDE_MODEL, _client, planner_claude_runtime
from ssd_studio.agent.providers import ClaudeProvider
from ssd_studio.agent.tools import policy_for

MODEL = PLANNER_CLAUDE_MODEL
TOOL = "mcp__host__excel_plan"


@pytest.fixture
async def runtime(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> AsyncIterator[ClaudeCodeRuntime]:
    settings = provider_settings(
        ClaudeProvider(id="claude", kind="claude"), "Claude", str(tmp_path)
    )
    tools = [ExcelTool(Mock())]
    instance = planner_claude_runtime(
        settings, ToolRegistry(tools), policy_for(tools), PROMPT, "excel_plan"
    )
    catalog = RuntimeCatalog(
        provider="claude",
        label="Claude",
        models=tuple(m.model_copy(update={"efforts": ()}) for m in CLAUDE_MODELS),
        defaults=RunOptions(model=MODEL),
    )
    snapshot = SimpleNamespace(
        cli=SimpleNamespace(path="fake-cli", verified=True),
        catalog=catalog,
        forwarded={},
        account=SimpleNamespace(email=None),
    )
    monkeypatch.setattr(instance, "_snapshot", AsyncMock(return_value=snapshot))
    monkeypatch.setattr(sdk.ClaudeSDKClient, "connect", AsyncMock())
    monkeypatch.setattr(sdk.ClaudeSDKClient, "disconnect", AsyncMock())
    monkeypatch.setattr(
        sdk.ClaudeSDKClient, "query", AsyncMock(side_effect=AssertionError("No SDK calls"))
    )
    try:
        yield instance
    finally:
        await instance.aclose()


async def test_haiku_only_host_tool_and_in_memory_turns(
    runtime: ClaudeCodeRuntime,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    catalog = await runtime.catalog()
    assert [model.id for model in catalog.models] == [MODEL]
    assert catalog.defaults.model == MODEL
    info = {"models": [{"value": "haiku", "resolvedModel": MODEL}]}
    monkeypatch.setattr(sdk.ClaudeSDKClient, "get_server_info", AsyncMock(return_value=info))
    prompts: list[str] = []

    async def send(client: sdk.ClaudeSDKClient, prompt: str, session_id: str) -> None:
        options = client.options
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
            options=RunOptions(model=MODEL, auth="subscription", permission_mode="default"),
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
        [{"value": "haiku"}],
        [{"value": MODEL, "available": False}],
        [{"value": MODEL, "resolvedModel": "other"}, {"value": "haiku", "resolvedModel": MODEL}],
    ],
)
async def test_unverified_model_never_sends_text(
    rows: list[dict[str, object]], monkeypatch: pytest.MonkeyPatch
) -> None:
    send = AsyncMock()
    monkeypatch.setattr(sdk.ClaudeSDKClient, "query", send)
    monkeypatch.setattr(
        sdk.ClaudeSDKClient, "get_server_info", AsyncMock(return_value={"models": rows})
    )
    options = sdk.ClaudeAgentOptions(
        model=MODEL,
        permission_mode="default",
        allowed_tools=[TOOL],
        mcp_servers={"host": sdk.create_sdk_mcp_server("host")},
    )
    with pytest.raises(LLMError):
        await _client(options, PROMPT, "excel_plan").query("never send")
    send.assert_not_called()


def test_wrong_model_or_unexpected_tool_configuration_is_rejected() -> None:
    options = sdk.ClaudeAgentOptions(
        model="other",
        permission_mode="default",
        allowed_tools=[TOOL],
        mcp_servers={"host": sdk.create_sdk_mcp_server("host")},
    )
    with pytest.raises(LLMError):
        _client(options, PROMPT, "excel_plan")
    options.model = MODEL
    options.allowed_tools.append("Read")
    with pytest.raises(LLMError):
        _client(options, PROMPT, "excel_plan")
    options.allowed_tools = [TOOL]
    options.mcp_servers = {
        "host": sdk.create_sdk_mcp_server("host"),
        "other": sdk.create_sdk_mcp_server("other"),
    }
    with pytest.raises(LLMError):
        _client(options, PROMPT, "excel_plan")
