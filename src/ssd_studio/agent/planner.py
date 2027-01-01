"""Read-only provider profile shared by DB and Excel."""

import asyncio
from functools import cached_property
from typing import Any
from weakref import WeakValueDictionary

from agent_codex import find_isolated_system_cli
from agent_core import InMemorySessionStore, Tool, ToolRegistry
from agent_server.composition import WebToolProfile
from fastapi import FastAPI

from ssd_studio.agent.capabilities import policy_for
from ssd_studio.agent.hub import AgentHub, provider_settings
from ssd_studio.agent.network import settings as network_settings
from ssd_studio.agent.plan_tools import LocalPlanTool
from ssd_studio.agent.providers import CodexProvider, LocalProvider, ProviderConfig, ProviderEntry
from ssd_studio.errors import UnavailableError


class PlannerHub(AgentHub):
    def _auto_delegate(self) -> bool:
        # Isolated planners keep their own tools and in-memory sessions.
        return False

    def _delegation_targets(self, parent: ProviderConfig | None) -> tuple[ProviderEntry, ...]:
        return ()

    @cached_property
    def _planner_sessions(self) -> WeakValueDictionary[tuple[str, str], InMemorySessionStore]:
        # Release sensitive data when the last app for this workspace leaves the cache.
        return WeakValueDictionary()

    async def _planner_app(
        self,
        config: ProviderConfig,
        label: str,
        cwd: str,
        tool: Tool[Any],
        prompt: str,
        scope: tuple[str, str],
    ) -> FastAPI:
        cli = None
        if isinstance(config, CodexProvider):
            cli = await asyncio.to_thread(find_isolated_system_cli)
            if cli is None:
                raise UnavailableError("도구 격리를 지원하는 Codex CLI가 필요합니다.")
        child = None
        if isinstance(tool, LocalPlanTool):
            if not isinstance(config, LocalProvider):
                raise UnavailableError("Local metadata review requires a Local model")
            child = tool.child_profile(cwd)
        settings = provider_settings(config, label, cwd, self.providers.path).model_copy(
            update={"system_prompt": prompt, "network": await asyncio.to_thread(network_settings)}
        )
        if isinstance(config, LocalProvider):
            self.providers.protect_local_keys(config.config)
        profile = WebToolProfile(
            tools=ToolRegistry([tool]),
            delegated=child,
            tool_policy=policy_for([tool]),
            context_providers=(),
            isolated_read_only=True,
            model_cache=self.providers.models(config, label).cache,
            codex_isolated_cli=cli,
            use_local_steps=True,
        )
        sessions = self._planner_sessions.setdefault(scope, InMemorySessionStore())
        return self._compose_app(settings, profile, sessions)
