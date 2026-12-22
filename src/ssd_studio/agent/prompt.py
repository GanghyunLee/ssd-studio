"""시스템 프롬프트 계층 (docs/architecture.md 6).

- 역할과 시스템 규칙: `prompts/domain.md`
- 구현되지 않은 기능 안내: `FEATURES`에서 생성한다. 모델이 없는 기능을 제안하지 않게 하기 위함이다.
- Provider별 지시: Codex와 Claude는 Runtime 기본 프롬프트 뒤에 덧붙일 내용만 만들고,
  Local/OpenAI는 agent-loom 기본 Agent Prompt 위에 얹는다.
- 작업 절차와 응답 지시: `prompts/workflow.md`로 마무리한다.

Runtime Context는 `context.py`의 ContextProvider가 매 턴 따로 붙인다.
"""

from __future__ import annotations

from collections.abc import Mapping
from functools import cache
from importlib import resources
from typing import Literal

from agent_core import compose_system_prompt
from agent_workspace.memory import MEMORY_INSTRUCTIONS

from ssd_studio.api.studio import Features

ProviderKind = Literal["codex", "claude", "local", "openai"]

# 구현 여부. UI가 쓰는 `/bootstrap`의 features와 같은 값을 읽어 프롬프트와 화면이 어긋나지 않게
# 한다. OS 수준 장치 접근 차단은 그 목록에 없는 한계(docs 7)라 여기서 더한다.
FEATURES: Mapping[str, bool] = {
    **Features().model_dump(),
    "device_protection": False,
    "vm_agent": False,
}

_UNAVAILABLE: Mapping[str, str] = {
    "freeze_dry": "SSD freeze-dry profiles for capturing and replaying device responses.",
    "vm": "The virtual machine dock.",
    "vm_agent": "Agent control of QEMU VMs, SSD profiles and guest consoles. These are user-only.",
    "sds_cli": "The `sds` command-line tool. Do not run or suggest `sds` commands.",
    "device_protection": "Device-identity based OS enforcement and per-device locks.",
}

_UNAVAILABLE_HEADER = (
    "### Not available in this build\n\n"
    "These features are not implemented yet. Do not offer them or rely on them. "
    "If asked, say they are unavailable."
)

_LOCAL_TOOL_SEARCH = (
    "If `ToolSearch` is available, use it to find tools missing from the current tool list. "
    "Use `select:<name>` for an exact match, then call the tool once its schema is available."
)


@cache
def load_prompt(name: str) -> str:
    """패키지에 포함된 `prompts/<name>.md`."""
    path = resources.files("ssd_studio.agent").joinpath("prompts", f"{name}.md")
    return path.read_text(encoding="utf-8").strip()


def capabilities_section(features: Mapping[str, bool] = FEATURES) -> str:
    """아직 없는 기능 목록. 모두 구현됐으면 빈 문자열."""
    missing = [text for key, text in _UNAVAILABLE.items() if not features.get(key, False)]
    if not missing:
        return ""
    return "\n".join([_UNAVAILABLE_HEADER, "", *(f"- {text}" for text in missing)])


def system_prompt(
    kind: ProviderKind,
    features: Mapping[str, bool] = FEATURES,
    *,
    local_targets: Mapping[str, str] | None = None,
    codex_delegation_available: bool = False,
) -> str:
    """Runtime에 넘길 시스템 프롬프트.

    Codex와 Claude는 Runtime 기본 프롬프트를 쓰므로 agent-loom 기본 Agent Prompt를 넣지 않는다.
    Claude는 Context 블록까지 합쳐 `agent_claude.runtime.MAX_SYSTEM_APPEND_CHARS`를 넘으면 잘린다.
    """
    delegation = ""
    if kind == "codex" and codex_delegation_available:
        delegation = (
            "For large log investigations, multi-file research, or independent reviews, use "
            "`delegate_task` before reading the source yourself. Omit `target` to start a "
            "Studio-managed read-only Codex session. Send one objective and the relevant "
            "workspace paths only. Never copy conversation history, logs, or tool output. "
            "Use the child's conclusion, evidence locations, and open questions. For short "
            "tasks or when delegation is unavailable, inspect only the files and ranges needed."
        )
    if kind == "claude":
        delegation = (
            "Use Claude and its native subagents by default. "
            "Delegate sparingly, normally to fewer than ten subagents. Cross-provider delegation "
            "requires explicit user permission and a registered Studio tool."
        )
    if kind == "local":
        delegation = (
            "Use `delegate_task` for independent read-only review and fixture QA when useful. "
            "Delegate sparingly, normally to fewer than ten subagents. "
            "Omit `target` to use your selected model. Give one task and relevant workspace paths. "
            "Keep large reads in the child. Require tool evidence before reporting a test pass. "
            "Never delegate to a frontier model."
        )
    if kind in ("claude", "codex", "local") and local_targets:
        tool = "mcp__host__delegate_task" if kind == "claude" else "delegate_task"
        lines = "\n".join(f"- {id_}: {label!r}" for id_, label in local_targets.items())
        cross_provider = (
            f"Use `{tool}` with `target` only when the current user explicitly requests or "
            "permits Local LLM delegation. Mentions or questions do not count. Call once per "
            "approved name or ID, sequentially. Send only the task and relevant paths. "
            "Continue as the parent."
            f"\nRegistered Local LLMs (ID and name):\n{lines[:1200]}"
        )
        if kind == "codex":
            cross_provider = (
                "Use a named target only if the current runtime context confirms that the "
                "user enabled Local LLM delegation for this message. A steering message expires "
                "that permission. Ask for approval via "
                "the tool. For large authorized investigations, delegate before reading source "
                "material. Named delegation is unavailable in plan mode.\n" + cross_provider
            )
        delegation = "\n\n".join(filter(None, (delegation, cross_provider)))
    if kind == "codex" and not codex_delegation_available:
        delegation = "\n\n".join(
            filter(None, (delegation, "When you cannot delegate, read only the necessary ranges."))
        )
    sections = (
        load_prompt("domain"),
        capabilities_section(features),
        f"### Delegation\n\n{delegation}" if delegation else "",
        load_prompt(kind if kind in ("codex", "claude") else "loop"),
        _LOCAL_TOOL_SEARCH if kind == "local" else "",
        MEMORY_INSTRUCTIONS if kind == "local" else "",
        load_prompt("workflow"),
    )
    if kind in ("codex", "claude"):
        return compose_system_prompt(*sections, base=None)
    return compose_system_prompt(*sections)
