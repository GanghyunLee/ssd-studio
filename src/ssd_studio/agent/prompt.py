"""시스템 프롬프트 계층 (docs/architecture.md 6).

- 공통 도메인 지시: `prompts/domain.md`
- 구현되지 않은 기능 안내: `FEATURES`에서 생성한다. 모델이 없는 기능을 제안하지 않게 하기 위함이다.
- Provider별 지시: Claude는 Claude Code 기본 프롬프트 뒤에 덧붙일 내용만 만들고,
  Local/OpenAI는 agent-loom 기본 Agent Prompt 위에 얹는다.

Runtime Context는 `context.py`의 ContextProvider가 매 턴 따로 붙인다.
"""

from __future__ import annotations

from collections.abc import Mapping
from functools import cache
from importlib import resources
from typing import Literal

from agent_core import compose_system_prompt

from ssd_studio.api.studio import Features

ProviderKind = Literal["claude", "local", "openai"]

# 구현 여부. UI가 쓰는 `/bootstrap`의 features와 같은 값을 읽어 프롬프트와 화면이 어긋나지 않게
# 한다. 장치 식별 기반 보호는 그 목록에 없는 한계(docs 7)라 여기서 더한다.
FEATURES: Mapping[str, bool] = {**Features().model_dump(), "device_protection": False}

_UNAVAILABLE: Mapping[str, str] = {
    "freeze_dry": (
        "SSD freeze-dry profiles (capturing a real SSD's command responses into a profile and "
        "replaying them)."
    ),
    "vm": (
        "QEMU virtual machines and virtual SSDs. No VM can be created, started or controlled "
        "from SSD Studio."
    ),
    "sds_cli": "The `sds` command-line tool. Do not run or suggest `sds` commands.",
    "device_protection": (
        "Device-identity based protection. SSD Studio does not know which disk is the OS disk "
        "and has no protected-device list or per-device lock. A pattern check asks the user to "
        "approve commands that look storage-destructive, but it cannot verify the target. "
        "Identify the target device yourself (path, serial number, model) and confirm it with "
        "the user before any state-changing command. What exists: in a test-PC terminal the "
        "user (only the user) may designate test SSDs by device path, and in a mode that runs "
        "tool calls without asking, a destructive command in that terminal whose every target "
        "is a designated device is not asked about. The match is by path only."
    ),
}

_UNAVAILABLE_HEADER = (
    "## Not available in this build\n\n"
    "These SSD Studio features are not implemented yet. Do not offer them, plan around them or "
    "describe them as usable. If the user asks for one, say it is not available yet."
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
) -> str:
    """Runtime에 넘길 시스템 프롬프트.

    Claude Runtime은 이 값을 Claude Code 기본 프롬프트 뒤에 덧붙이므로 기본 Agent Prompt를 넣지
    않는다. Context 블록까지 합쳐 `agent_claude.runtime.MAX_SYSTEM_APPEND_CHARS`를 넘으면 잘리므로
    짧게 유지한다(테스트가 여유를 확인한다).
    """
    sections = (load_prompt("domain"), capabilities_section(features))
    delegation = ""
    if kind == "claude":
        delegation = (
            "Stay with Claude and its native subagents unless the current user explicitly "
            "requests or permits delegation to another provider. Use only the registered Studio "
            "delegation tool for any cross-provider handoff."
        )
    if kind == "local":
        delegation = (
            "Use `delegate_task` for independent read-only review and fixture QA when useful. "
            "Omit `target` to use your selected model. Give one task and relevant workspace paths. "
            "Keep large reads in the child. Require tool evidence before reporting a test pass. "
            "Never delegate to a frontier model."
        )
    if kind in ("claude", "local") and local_targets:
        tool = "mcp__host__delegate_task" if kind == "claude" else "delegate_task"
        lines = "\n".join(f"- {id_}: {label!r}" for id_, label in local_targets.items())
        cross_provider = (
            f"Use `{tool}` with `target` only when the current user explicitly requests or "
            "permits Local LLM delegation. A mention or a question about a model is insufficient. "
            "Use the requested name or ID. If the user permits multiple locals, call once per "
            "target, sequentially. Give only the task and relevant paths. Continue as the parent."
            f"\nRegistered Local LLM targets (ID and name):\n{lines[:1200]}"
        )
        delegation = "\n\n".join(filter(None, (delegation, cross_provider)))
    if kind == "claude":
        return compose_system_prompt(*sections, delegation, load_prompt("claude"), base=None)
    return compose_system_prompt(*sections, delegation, load_prompt("loop"))
