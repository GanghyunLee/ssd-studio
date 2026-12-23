"""Claude adapter for one read-only planner tool and volatile conversation history."""

from collections.abc import AsyncGenerator, AsyncIterable
from contextlib import aclosing
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from agent_claude import ClaudeCodeRuntime, ClaudeRuntimeConfig
from agent_claude._client import ClientQuery
from agent_core import (
    NO_INTERACTIVE_TOOLS,
    AgentEvent,
    Conversation,
    LLMError,
    RunContext,
    RunOptions,
    RuntimeCatalog,
    ToolPolicy,
    ToolRegistry,
)
from agent_server.settings import ServerSettings
from claude_agent_sdk import ClaudeAgentOptions, ClaudeSDKClient

PLANNER_CLAUDE_MODEL = "claude-haiku-5-5"


class _PlannerClient(ClaudeSDKClient):
    async def query(
        self, prompt: str | AsyncIterable[dict[str, Any]], session_id: str = "default"
    ) -> None:
        # The catalog may use the runtime's static fallback. Check this live
        # connection before sending any user text, including steering messages.
        info = await self.get_server_info()
        rows = info.get("models") if info else None
        candidates = (
            [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []
        )
        if (
            self.options.model != PLANNER_CLAUDE_MODEL
            or any(
                row.get("value") == PLANNER_CLAUDE_MODEL
                and row.get("resolvedModel", PLANNER_CLAUDE_MODEL) != PLANNER_CLAUDE_MODEL
                for row in candidates
            )
            or not any(
                row.get("available", True) is True
                and row.get("resolvedModel", row.get("value")) == PLANNER_CLAUDE_MODEL
                for row in candidates
            )
        ):
            raise LLMError("Studio에서 Claude Haiku 5.5를 확인하지 못했습니다.")
        await super().query(prompt, session_id)


def _client(options: ClaudeAgentOptions, prompt: str, tool_name: str) -> _PlannerClient:
    servers = options.mcp_servers
    if (
        options.model != PLANNER_CLAUDE_MODEL
        or options.permission_mode != "default"
        or options.resume is not None
        or options.allowed_tools != [f"mcp__host__{tool_name}"]
        or not isinstance(servers, dict)
        or set(servers) != {"host"}
        or servers["host"].get("type") != "sdk"
    ):
        raise LLMError("Studio의 Claude 도구 또는 모델 구성을 확인할 수 없습니다.")
    return _PlannerClient(
        options=replace(
            options,
            tools=[],
            strict_mcp_config=True,
            system_prompt=prompt,
            setting_sources=[],
            skills=[],
            fallback_model=None,
            verbatim_prompts=True,
            can_use_tool=None,
            extra_args={
                **options.extra_args,
                "permission-prompts": "none",
                "no-session-persistence": None,
            },
            env={
                **options.env,
                "ENABLE_TOOL_SEARCH": "false",
                "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
            },
        )
    )


class _PlannerClaudeRuntime(ClaudeCodeRuntime):
    def __init__(
        self, config: ClaudeRuntimeConfig, directory: TemporaryDirectory[str], tool_name: str
    ):
        self._directory = directory
        # ClientQuery keeps Loom's pre-prompt authentication, steering and
        # cancellation checks. The SDK's standalone query() would bypass them.
        super().__init__(
            config,
            query=ClientQuery(
                client_factory=lambda options: _client(options, config.system_prompt, tool_name),
            ),
        )

    async def catalog(self) -> RuntimeCatalog:
        catalog = await super().catalog()
        choice = catalog.find_model(PLANNER_CLAUDE_MODEL)
        if choice is None and catalog.defaults.model == "haiku":
            # Loom maps a full default to its CLI alias by resolvedModel.
            alias = catalog.find_model("haiku")
            if alias is not None:
                choice = alias.model_copy(update={"id": PLANNER_CLAUDE_MODEL})
        if choice is None or not choice.available:
            raise LLMError("Studio에서 Claude Haiku 5.5를 사용할 수 없습니다.")
        defaults = catalog.defaults.model_copy(update={"model": PLANNER_CLAUDE_MODEL})
        return catalog.model_copy(update={"models": (choice,), "defaults": defaults})

    async def run(
        self, ctx: RunContext, conversation: Conversation
    ) -> AsyncGenerator[AgentEvent, None]:
        if ctx.options is None or ctx.options.model != PLANNER_CLAUDE_MODEL:
            raise LLMError("Studio에서는 Claude Haiku 5.5만 사용할 수 있습니다.")
        # No persisted SDK transcript. Let Loom replay the in-memory messages
        # on every turn instead of resuming a CLI session that does not exist.
        conversation.continuation = None
        self._sessions.discard(ctx.session_id)
        try:
            async with aclosing(super().run(ctx, conversation)) as events:
                async for event in events:
                    yield event
        finally:
            conversation.continuation = None
            self._sessions.discard(ctx.session_id)

    async def aclose(self) -> None:
        try:
            await super().aclose()
        finally:
            self._directory.cleanup()


def planner_claude_runtime(
    settings: ServerSettings,
    registry: ToolRegistry,
    policy: ToolPolicy,
    prompt: str,
    tool_name: str,
) -> ClaudeCodeRuntime:
    tool = registry.get(tool_name)
    if (
        tool_name not in ("excel_plan", "db_plan")
        or len(registry) != 1
        or tool is None
        or not tool.read_only
    ):
        raise ValueError("Studio requires one read-only planner tool.")
    directory = TemporaryDirectory(prefix="ssd-planner-claude-")
    try:
        config = ClaudeRuntimeConfig(
            cwd=Path(directory.name),
            cli_path=settings.claude_cli_path,
            system_cli_only=True,
            api_key=settings.claude_api_key.get_secret_value() if settings.claude_api_key else None,
            api_key_missing_hint=settings.claude_api_key_missing_hint,
            defaults=RunOptions(
                model=PLANNER_CLAUDE_MODEL,
                auth=settings.claude_auth,
                permission_mode="default",
                fast=False,
            ),
            permission_modes=("default",),
            setting_sources=(),
            context_providers=(),
            interactive_tools=NO_INTERACTIVE_TOOLS,
            limits=settings.run_limits(),
            network=settings.network,
            max_turns=settings.claude_max_turns,
            tools=registry,
            tool_policy=policy,
            system_prompt=prompt,
        )
        return _PlannerClaudeRuntime(config, directory, tool_name)
    except Exception:
        directory.cleanup()
        raise
