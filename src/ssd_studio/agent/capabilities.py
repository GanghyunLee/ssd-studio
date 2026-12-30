"""Capability policy shared by Studio tools and isolated planners."""

from collections.abc import Iterable
from typing import Any

from agent_core import CapabilityToolPolicy, Tool


def policy_for(tools: Iterable[Tool[Any]]) -> CapabilityToolPolicy:
    """등록한 Tool이 요구하는 capability만 허용한다. 그 밖의 Tool(예: 웹)은 거부된다."""
    allowed: frozenset[str] = frozenset().union(*(tool.capabilities for tool in tools))
    return CapabilityToolPolicy(allowed_capabilities=allowed)
