"""Provider isolation shared by the DB and Excel planners."""

import asyncio
from pathlib import Path
from typing import Any

from agent_codex import CodexRuntime, find_isolated_system_cli
from agent_core import (
    AgentService,
    InMemorySessionStore,
    Tool,
    ToolRegistry,
)
from agent_openai import LocalLLMRuntime, load_local_llm_config
from agent_server.app import create_app
from agent_server.composition import ComposedService, WebToolProfile, build_agent_service
from fastapi import FastAPI

from ssd_studio.agent.hub import AgentHub, provider_settings
from ssd_studio.agent.network import settings as network_settings
from ssd_studio.agent.providers import (
    ClaudeProvider,
    CodexProvider,
    LocalProvider,
    ProviderConfig,
    ProviderEntry,
)
from ssd_studio.agent.tools import policy_for
from ssd_studio.errors import UnavailableError


class PlannerHub(AgentHub):
    def _delegation_targets(self, parent: ProviderConfig | None) -> tuple[ProviderEntry, ...]:
        return ()

    async def _planner_app(
        self,
        config: ProviderConfig,
        label: str,
        cwd: str,
        tool: Tool[Any],
        prompt: str,
    ) -> FastAPI:
        tools = [tool]
        registry = ToolRegistry(tools)
        policy = policy_for(tools)
        settings = provider_settings(
            config, label, cwd, self.providers.path, isolated=True
        ).model_copy(
            update={
                "system_prompt": prompt,
                "network": await asyncio.to_thread(network_settings),
                "interactive_tools": ["none"],
                "tool_permission_modes": ["default"],
            }
        )
        limits = settings.run_limits()
        required_model = None
        if isinstance(config, ClaudeProvider):
            from ssd_studio.agent.planner_claude import PLANNER_CLAUDE_MODEL, planner_claude_runtime

            required_model = PLANNER_CLAUDE_MODEL
            settings = settings.model_copy(
                update={
                    "claude_model": required_model,
                    "claude_permission_mode": "default",
                    "claude_permission_modes": ["default"],
                    "claude_setting_sources": [],
                }
            )
            runtime = planner_claude_runtime(settings, registry, policy, prompt, tool.name)
        elif isinstance(config, CodexProvider):
            required_model = settings.codex_model
            cli = await asyncio.to_thread(find_isolated_system_cli)
            if cli is None:
                raise UnavailableError("도구 격리를 지원하는 Codex CLI가 필요합니다.")
            runtime = CodexRuntime(
                cwd=Path(cwd),
                cli_path=cli,
                system_cli_only=True,
                isolated_read_only=True,
                model=settings.codex_model,
                effort=settings.codex_effort,
                tools=registry,
                tool_policy=policy,
                context_providers=(),
                system_prompt=prompt,
                limits=limits,
            )
        elif isinstance(config, LocalProvider):
            self.providers.protect_local_keys(config.config)
            runtime = LocalLLMRuntime(
                load_local_llm_config(config.config),
                tools=registry,
                tool_policy=policy,
                system_prompt=prompt,
                limits=limits,
                network=settings.network,
                enable_interactive=False,
                use_config_steps=True,
                permission_modes=["default"],
            )
        else:
            runtime = None
        if runtime is not None:
            service = AgentService(
                runtime=runtime,
                sessions=InMemorySessionStore(),
                limits=limits,
                required_request_model=required_model,
            )
            composed = ComposedService(service, limits, runtime.aclose)
        else:
            profile = WebToolProfile(tools=registry, tool_policy=policy, context_providers=())
            composed = build_agent_service(
                settings, profile=profile, sessions=InMemorySessionStore()
            )
        app = create_app(composed, self._authenticator, settings)
        app.state.has_active_runs = composed.service.has_active_runs
        return app
