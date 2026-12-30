"""실제 서비스 컨테이너와 실제 셸로 에이전트 Tool을 확인한다(LLM 없음)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from agent_core import (
    RunLimits,
    ToolApprovalGate,
    ToolCall,
    ToolContext,
    ToolExecutor,
    ToolOutput,
    ToolRegistry,
)
from agent_core.context import ContextRequest

from ssd_studio.agent.capabilities import policy_for
from ssd_studio.agent.context import StudioContextProvider
from ssd_studio.agent.hub import provider_settings
from ssd_studio.agent.mount import STUDIO_PRINCIPAL, install_agent
from ssd_studio.agent.providers import OpenAIProvider
from ssd_studio.agent.scope import WorkspaceScope
from ssd_studio.agent.terminal_input import TerminalInputs
from ssd_studio.agent.tools import studio_tools
from ssd_studio.api.auth import StudioAuth
from ssd_studio.app import create_app
from ssd_studio.services import create_services
from ssd_studio.services import environments as environments_module
from ssd_studio.services.projects import workspace_id_for

from .conftest import PORT, RecordingChannel

# 환경 id → 환경 변수 A, B, C의 값을 출력하는 명령
SHOW_VARIABLES = {
    "powershell": 'Write-Output "A=[$env:{0}] B=[$env:{1}] C=[$env:{2}]"',
    "cmd": "echo A=[%{0}%] B=[%{1}%] C=[%{2}%]",
    "bash": 'echo "A=[${0}] B=[${1}] C=[${2}]"',
}


async def test_provider_keys_do_not_reach_commands_run_through_the_services(
    tmp_path: Path, detected: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(environments_module, "detect_local", lambda: detected)
    monkeypatch.setenv("SSD_STUDIO_TEST_KEY_ONE", "sk-secret-one")
    monkeypatch.setenv("SSD_STUDIO_TEST_KEY_TWO", "sk-secret-two")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-secret-anthropic")
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    entry = "  - {{id: {0}, kind: openai, base_url: 'http://127.0.0.1:9/v1', model: m, {1}}}\n"
    one = entry.format("one", "api_key_env: SSD_STUDIO_TEST_KEY_ONE, enabled: false")
    local = "  - {id: local, kind: local, config: llm.yaml}\n"
    (data_dir / "providers.yaml").write_text("providers:\n" + one + local, encoding="utf-8")
    endpoint = (
        "  {0}:\n    base_url: http://127.0.0.1:1234/v1\n"
        "    api_key_env: {1}\n    models: [m-{0}]\n"
    )
    monkeypatch.setenv("SSD_STUDIO_TEST_KEY_LOCAL", "sk-secret-local")
    monkeypatch.setenv("SSD_STUDIO_TEST_KEY_LATER", "sk-secret-later")
    llm_yaml = "providers:\n" + endpoint.format("first", "SSD_STUDIO_TEST_KEY_LOCAL")
    (data_dir / "llm.yaml").write_text(llm_yaml, encoding="utf-8")
    services = create_services(data_dir)
    auth = StudioAuth(port=PORT)
    app = create_app(
        services,
        auth=auth,
        frontend_dist=None,
        extra_setup=lambda app: install_agent(app, services, auth=auth),
    )
    async with app.router.lifespan_context(app):
        available = {environment.id for environment in services.environments.list()}
        environment_id = next((name for name in SHOW_VARIABLES if name in available), None)
        if environment_id is None:
            pytest.skip("PowerShell, cmd, bash 중 쓸 수 있는 셸이 없다")
        show = SHOW_VARIABLES[environment_id]

        async def values(*names: str) -> str:
            result = await services.exec.run(environment_id, show.format(*names), timeout=60)
            assert result.exit_code == 0, result.stderr
            return result.stdout

        names = ("SSD_STUDIO_TEST_KEY_ONE", "SSD_STUDIO_TEST_KEY_TWO", "ANTHROPIC_API_KEY")
        # 설치 직후: 파일에 적힌 변수(꺼진 항목)와 Claude 인증 변수가 없다. 그 밖의 변수는 그대로다.
        before = await values(*names)
        assert "sk-secret-one" not in before and "sk-secret-anthropic" not in before
        assert "B=[sk-secret-two]" in before
        assert "sk-secret-local" not in await values("SSD_STUDIO_TEST_KEY_LOCAL", *names[1:])

        # 설정을 바꾸면 그 Provider가 쓰이기 전에(목록을 다시 읽을 때) 새 변수도 빠진다.
        two = entry.format("two", "api_key_env: SSD_STUDIO_TEST_KEY_TWO")
        (data_dir / "providers.yaml").write_text("providers:\n" + two, encoding="utf-8")
        catalog = app.state.agent_hub.providers
        listed = (await catalog.describe())["providers"]
        assert listed == [
            {
                "id": "two",
                "label": "OpenAI 호환",
                "kind": "openai",
                "available": True,
                "managed": False,
            }
        ]
        after = await values(*names)
        assert "sk-secret" not in after

        # Provider는 서버 환경에서 키를 그대로 읽는다.
        config = catalog.load().entries[0].config
        assert isinstance(config, OpenAIProvider)
        key = provider_settings(config, "two", str(tmp_path)).openai_api_key
        assert key is not None and key.get_secret_value() == "sk-secret-two"

        # Local LLM YAML의 endpoint 키도 같다. 그 파일만 고쳐도 다시 읽을 때 반영된다.
        (data_dir / "providers.yaml").write_text("providers:\n" + local, encoding="utf-8")
        local_names = (
            "SSD_STUDIO_TEST_KEY_LOCAL",
            "SSD_STUDIO_TEST_KEY_LATER",
            "ANTHROPIC_API_KEY",
        )
        assert (await catalog.describe())["providers"][0]["available"] is True
        local_before = await values(*local_names)
        assert "sk-secret-local" not in local_before and "B=[sk-secret-later]" in local_before
        (data_dir / "llm.yaml").write_text(
            llm_yaml + endpoint.format("second", "SSD_STUDIO_TEST_KEY_LATER"), encoding="utf-8"
        )
        catalog.load()
        assert "sk-secret" not in await values(*local_names)


# 환경 id → (현재 디렉터리의 파일 이름을 출력하는 명령, exit code 3으로 끝나는 명령)
SHELLS = {
    "powershell": ("Get-ChildItem -Name", "cmd /c exit 3"),
    "cmd": ("dir /b", "cmd /c exit 3"),
    "bash": ("ls", "(exit 3)"),
}


async def test_tools_drive_a_real_shared_terminal(
    tmp_path: Path, detected: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(environments_module, "detect_local", lambda: detected)
    workspace = tmp_path / "proj"
    workspace.mkdir()
    (workspace / "marker_in_workspace.txt").write_text("x\n", encoding="utf-8")
    services = create_services(tmp_path / "data")
    try:
        await asyncio.to_thread(services.environments.detect)
        available = {environment.id for environment in services.environments.list()}
        environment_id = next((name for name in SHELLS if name in available), None)
        if environment_id is None:
            pytest.skip("PowerShell, cmd, bash 중 쓸 수 있는 셸이 없다")
        list_files, fail3 = SHELLS[environment_id]

        project = services.projects.register(str(workspace))
        workspace_id = workspace_id_for(project.path)
        scope = WorkspaceScope(services, project.id, workspace_id, project.path, TerminalInputs())
        tools = studio_tools(scope)
        executor = ToolExecutor(ToolRegistry(tools), policy_for(tools), RunLimits())
        channel = RecordingChannel(answer=True)
        gate = ToolApprovalGate(approvals=channel, mode="ask")

        async def call(name: str, **arguments: Any) -> ToolOutput:
            ctx = ToolContext(run_id="r", session_id="s", call_id="c", principal=STUDIO_PRINCIPAL)
            tool_call = ToolCall(id="c", name=name, arguments=json.dumps(arguments))
            return await executor.execute(tool_call, ctx, gate=gate)

        opened = await call("terminal_open", environment_id=environment_id, title="agent work")
        assert not opened.is_error, opened.content
        (terminal,) = services.terminals.list(workspace_id)
        assert terminal.title == "agent work" and f"[id {terminal.id}]" in opened.content

        # 터미널은 Workspace 디렉터리에서 시작하고, 명령의 출력과 exit code가 돌아온다.
        listed = await call(
            "terminal_run", terminal_id=terminal.id, command=list_files, timeout_seconds=90
        )
        assert not listed.is_error, listed.content
        assert "marker_in_workspace.txt" in listed.content and "Exit code: 0" in listed.content
        failed = await call(
            "terminal_run", terminal_id=terminal.id, command=fail3, timeout_seconds=90
        )
        assert "Exit code: 3" in failed.content

        # 사용자가 보는 화면에도 같은 내용이 남는다.
        screen = await call("terminal_read", terminal_id=terminal.id)
        assert "marker_in_workspace.txt" in screen.content
        assert f"id={terminal.id}" in (await call("terminal_list")).content
        assert services.terminals.get(terminal.id).controller == "none"

        captured = await call("exec_command", environment_id=environment_id, command=list_files)
        assert not captured.is_error, captured.content
        assert "marker_in_workspace.txt" in captured.content and "Exit code: 0" in captured.content

        # 읽기 Tool은 묻지 않았고, 명령을 실행하는 호출은 모두 승인을 거쳤다.
        assert [name for name, _ in channel.requests] == [
            "terminal_open",
            "terminal_run",
            "terminal_run",
            "exec_command",
        ]
        assert channel.requests[1][1]["명령"] == list_files

        (item,) = await StudioContextProvider(scope).provide(
            ContextRequest(
                run_id="r",
                session_id="s",
                principal=STUDIO_PRINCIPAL,
                user_message="",
                client_context={"active_terminal_id": terminal.id},
            )
        )
        assert f"- {terminal.id} | agent work | " in item.content
        assert "the user is viewing this terminal" in item.content
    finally:
        await services.aclose()
