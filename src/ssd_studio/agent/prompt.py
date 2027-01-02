"""시스템 프롬프트 계층 (docs/architecture.md 6).

- 역할과 시스템 규칙: `prompts/domain.md` 또는 `prompts/dev.md`와 공통 `prompts/system.md`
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

from ssd_studio.models import Features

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
    "vm_agent": "QEMU management, graphics and SSD profiles.",
    "sds_cli": "The `sds` command-line tool. Do not run or suggest `sds` commands.",
    "device_protection": "Device-identity based OS enforcement and per-device locks.",
}

_UNAVAILABLE_HEADER = (
    "### Not available in this build\n\n"
    "These features are not implemented yet. Do not offer them or rely on them. "
    "If asked, say they are unavailable."
)


@cache
def load_prompt(name: str) -> str:
    """패키지에 포함된 `prompts/<name>.md`."""
    path = resources.files("ssd_studio.agent").joinpath("prompts", f"{name}.md")
    return path.read_text(encoding="utf-8").strip()


def db_system_prompt(kind: ProviderKind) -> str:
    """DB planners share SQL rules but expose the tool through different adapters."""
    adapter = "local" if kind == "openai" else kind
    return f"{load_prompt('db')}\n\n{load_prompt(f'db_{adapter}')}"


def capabilities_section(features: Mapping[str, bool] = FEATURES) -> str:
    """아직 없는 기능 목록. 모두 구현됐으면 빈 문자열."""
    missing = [text for key, text in _UNAVAILABLE.items() if not features.get(key, False)]
    if not missing:
        return ""
    return "\n".join([_UNAVAILABLE_HEADER, "", *(f"- {text}" for text in missing)])


_DEV_TOOLS: dict[ProviderKind, str] = {
    "local": (
        "Use fs_* for workspace files and exec_command for batch jobs. "
        "Load shared terminal tools via ToolSearch only when needed."
    ),
    "openai": load_prompt("loop"),
    "codex": (
        "Use the native shell and file tools for local workspace work. "
        "Studio provides no host tools for direct workspace file access. "
        "Use host_exec_command for other environments and terminal_run for shared shells. "
        "Use exact tool names."
    ),
    "claude": (
        "Prefer native Claude subagents for delegation. Give reviewers the selected Workspace "
        "path. Use built-in tools only for local work. Use mcp__host__exec_command "
        "for other environments. Use mcp__host__terminal_list and "
        "mcp__host__terminal_run for shared shells. In plan mode, present the plan in chat."
    ),
}


_SUBAGENT_MODEL_RULE = (
    "Omit the subagent model unless the user explicitly requests or permits one in this message. "
    "Apply it only to that task. Report unavailability without substitution."
)

CODEX_TEAM_HINT = (
    "As lead, proactively use spawn_agent for independent work. Use fork_turns=none. "
    f"{_SUBAGENT_MODEL_RULE} "
    "Sol is the default. For explicit Astra requests use spawn_agent with model=gpt-6.3-astra. "
    "Never reuse an overridden worker for a different task. "
    "Launch independent tasks together with clear goals and disjoint file ownership. "
    "Use wait_agent, integrate and verify. Respect user opt-outs. "
    "Use a team workflow only when this request includes Studio's team instructions. "
    "As a subagent, stay within the assigned scope and do not delegate further."
)


TEAM_INSTRUCTIONS = {
    "codex": (
        "Use native spawn_agent with fork_turns=none and wait_agent. Assign roles: scout maps "
        "code, planner proposes changes, worker edits, reviewer inspects independently."
    ),
    "claude": (
        "Use native Agent. Use studio-scout, studio-planner and studio-reviewer for reading, "
        "studio-worker for implementation outside plan mode."
    ),
    "local": (
        "ToolSearch select:delegate_parallel for independent tasks or select:delegate_chain "
        "for sequential steps using {previous}. Use {agent, task} with scout, planner or reviewer. "
        "Children only read files. Implement and verify yourself."
    ),
}


def local_team_delegation(*, dev: bool, local_targets: Mapping[str, str]) -> str:
    instructions = (
        " Use delegate_task for one fresh read-only review or fixture check. Send goals and paths. "
        "Ask for severity, file and line, trigger, impact and fix. Omit workspace here."
    )
    if not dev:
        instructions += " Use an absolute workspace path for another checkout."
    if local_targets:
        lines = "\n".join(f"- {id_}: {label!r}" for id_, label in local_targets.items())
        if len(lines) > 1200:
            lines = lines[:1200].rpartition("\n")[0] + "\n(list truncated)"
        instructions += (
            "\nName a target only by user request and with approval."
            f" Registered Local LLMs:\n{lines}"
        )
    return instructions


def _automatic_delegation(kind: ProviderKind, enabled: bool, codex_available: bool) -> str:
    if kind in ("openai", "local") or (kind == "codex" and not codex_available):
        return ""
    if not enabled:
        return "Delegate only on explicit request or for mandatory reviews."
    if kind == "claude":
        method = (
            "Launch native subagents together via multiple Agent calls. "
            "Use studio-worker for disjoint tasks. Plan mode is read-only."
        )
    else:
        method = (
            "Use native spawn_agent for investigation and implementation, wait_agent for results. "
            "Use a fresh read-only reviewer. Subagents must not delegate further."
        )
    return (
        "Proactively delegate independent work within the concurrency limit. "
        "Wait for native workers before host delegation. Verify results. "
        f"{method} Skip auto-delegation for simple or dependent work, target groups or opt-outs. "
        "Teams require Studio's team instructions in this request."
    )


def system_prompt(
    kind: ProviderKind,
    features: Mapping[str, bool] = FEATURES,
    *,
    local_targets: Mapping[str, str] | None = None,
    codex_delegation_available: bool = False,
    auto_delegate: bool = True,
    dev: bool = False,
) -> str:
    """Runtime에 넘길 시스템 프롬프트.

    Codex와 Claude는 Runtime 기본 프롬프트를 쓰므로 agent-loom 기본 Agent Prompt를 넣지 않는다.
    Claude는 Context 블록까지 합쳐 `agent_claude.runtime.MAX_SYSTEM_APPEND_CHARS`를 넘으면 잘린다.
    """
    delegation = ""
    if kind == "codex" and codex_delegation_available:
        delegation = (
            "Use `delegate_task` without `target` for read-only Studio Codex investigation or "
            "review with Sol only. This option is unavailable for target groups. "
            "Never copy chat history, logs, or tool output."
        )
    if kind in ("claude", "codex") and local_targets:
        tool = "mcp__host__delegate_task" if kind == "claude" else "delegate_task"
        lines = "\n".join(f"- {id_}: {label!r}" for id_, label in local_targets.items())
        budget = 700 if kind == "claude" else 1200
        if len(lines) > budget:
            lines = lines[:budget].rpartition("\n")[0] + "\n(list truncated)"
        cross_provider = (
            f"Use `{tool}` with `target` only when the current user explicitly requests or "
            "permits Local LLM delegation. Call each once per workspace in order "
            "through tool approval."
            f"\nRegistered Local LLMs:\n{lines}"
        )
        if kind == "codex":
            cross_provider = (
                "Use a named target only if the current runtime context confirms that the "
                "user enabled Local LLM delegation for this message. A steering message expires "
                "that permission.\n" + cross_provider
            )
            if not codex_delegation_available:
                cross_provider = "Delegation requires a named Local LLM target.\n" + cross_provider
        delegation = "\n\n".join(filter(None, (delegation, cross_provider)))
    if delegation:
        delegation += (
            "\nReview one workspace per call. For another registered project or worktree, "
            "set `workspace` to its absolute root."
        )
    automatic = _automatic_delegation(kind, auto_delegate, codex_delegation_available)
    if kind == "claude":
        automatic += (
            f" {_SUBAGENT_MODEL_RULE} "
            "Use Agent model aliases (e.g. opus). Never fork for overrides."
        )
    delegation = "\n\n".join(filter(None, (automatic, delegation)))
    host = "mcp__host__" if kind == "claude" else ""
    if dev:
        studio_tools = (
            f"Use `{host}preview_open` to suggest a local or deployed HTTP(S) URL without "
            "secrets. The user chooses whether to open a new Microsoft Edge window on Windows. "
            "This does not launch a browser or grant access to page content or login state."
        )
    else:
        studio_tools = f"Propose executables with `{host}artifact_propose`."
        if kind == "claude":
            studio_tools += (
                " Use `mcp__host__terminal_run` for storage device work and shared terminals."
            )
    sections = (
        load_prompt("dev" if dev else "domain"),
        load_prompt("system"),
        "" if dev else capabilities_section(features),
        f"### Delegation\n\n{delegation}" if delegation else "",
        _DEV_TOOLS[kind] if dev else load_prompt("loop" if kind == "openai" else kind),
        studio_tools,
        MEMORY_INSTRUCTIONS if kind == "local" else "",
        load_prompt("workflow").format(
            review=load_prompt("review_local" if kind == "local" else "review")
        ),
    )
    if kind in ("codex", "claude"):
        return compose_system_prompt(*sections, base=None)
    return compose_system_prompt(*sections)
