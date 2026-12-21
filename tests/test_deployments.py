from __future__ import annotations

import asyncio
import hashlib
import shlex
import sys
from pathlib import Path

import pytest

from ssd_studio.services import create_services, deployments
from ssd_studio.services.artifacts import ArtifactSpec
from ssd_studio.services.environments import _Detected
from ssd_studio.services.projects import workspace_id_for
from ssd_studio.terminal import StateEvent


@pytest.mark.skipif(sys.platform != "win32", reason="Windows WSL 전용")
@pytest.mark.parametrize("case", ["success", "exit_19", "missing_parent", "integrity"])
async def test_wsl_deploy_artifact(
    tmp_path: Path, detected: _Detected, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    wsl = next((env for env in detected.shells.values() if env.environment.kind == "wsl"), None)
    if wsl is None:
        pytest.skip("WSL 배포판이 없다")
    services = create_services(tmp_path / "data")
    try:
        probe = await services.exec.run(wsl.environment.id, "command -v sha256sum wslpath mv")
        if probe.exit_code != 0:
            pytest.skip(f"{wsl.environment.label} 배포판에 연결할 수 없거나 배포 도구가 없다")
        source_dir = tmp_path / "source"
        source_dir.mkdir()
        target_dir = tmp_path / "대상 폴더 'x&y"
        target_dir.mkdir()
        source = source_dir / "script.sh"
        target = target_dir / "배포 파일 '$x&y.sh"
        target.write_bytes(b"previous")
        code = 19 if case == "exit_19" else 0
        data = f"#!/bin/sh\nprintf '%s' \"$1\" > ran.txt\nexit {code}\n".encode()
        source.write_bytes(data)
        project = services.projects.register(str(source_dir))
        source_env, source_name = "powershell", source.name
        if case == "success":
            converted = await services.exec.run(
                wsl.environment.id, f"wslpath -a -u {shlex.quote(str(source))}"
            )
            assert converted.exit_code == 0, converted.stderr
            source_env, source_name = wsl.environment.id, converted.stdout.removesuffix("\n")
        artifact = services.artifacts.create(
            project.id,
            ArtifactSpec(
                name="WSL deploy",
                path=source_name,
                environment_id=source_env,
                args=["a'b $x 한글"],
            ),
        )
        if case == "integrity":
            monkeypatch.setattr(deployments, "_hash_source", lambda _: "0" * 64)
        result = await services.deployments.deploy(
            project.id,
            artifact.id,
            workspace_id=workspace_id_for(project.path),
            environment_id=wsl.environment.id,
            path=str(target_dir / "missing" / target.name if case == "missing_parent" else target),
            cols=120,
            rows=30,
        )
        report = result.deployment
        assert report.target_path.startswith("/") and report.target_path.endswith(target.name)
        if case in ("success", "exit_19"):
            assert result.terminal and report.transfer == "verified", report
            assert report.sha256 == hashlib.sha256(data).hexdigest()
            subscription = services.terminals.subscribe(result.terminal.id)
            try:
                async with asyncio.timeout(30):
                    async for event in subscription:
                        if isinstance(event, StateEvent) and event.terminal.status == "exited":
                            finished = event.terminal
                            break
                    else:
                        pytest.fail("배포 터미널이 종료 상태를 보내지 않았다")
            finally:
                subscription.close()
            assert finished.deployment and finished.deployment.execution == "finished", (
                services.terminals.read_output(finished.id)
            )
            assert finished.exit_code == finished.deployment.exit_code == code
            assert target.read_bytes() == data
            assert (target_dir / "ran.txt").read_text(encoding="utf-8") == "a'b $x 한글"
        else:
            assert report.transfer == "failed" and report.execution == "not_started", report
            assert result.terminal is None and not services.terminals.list()
            if case == "integrity":
                assert report.error and "SHA-256" in report.error
            assert target.read_bytes() == b"previous"
            assert not (target_dir / "ran.txt").exists()
        assert not list(target_dir.glob(".ssd-studio-*"))
    finally:
        await services.aclose()
