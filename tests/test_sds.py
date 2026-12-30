from __future__ import annotations

import asyncio
import json
import socket
from pathlib import Path

import httpx
import pytest
import uvicorn
from starlette.websockets import WebSocketDisconnect

from ssd_studio import cli
from ssd_studio.agent.mount import install_agent
from ssd_studio.api.auth import WS_CLOSE_FORBIDDEN, StudioAuth
from ssd_studio.app import create_app
from ssd_studio.models import DiskInventory
from ssd_studio.services import create_services
from ssd_studio.services.disks import DiskService

BASE = "/api/studio"
TOKEN = f"{BASE}/cli-token"


def test_cli_credential_lifecycle(make_studio) -> None:
    studio = make_studio(login=False)
    client = studio.client
    assert client.post(TOKEN).status_code == 401
    studio.login()
    assert client.get(TOKEN).json() == {"active": False, "port": 8765}
    issued = client.post(TOKEN)
    assert issued.status_code == 200 and issued.headers["cache-control"] == "no-store"
    token = issued.json()["token"]
    assert client.get(TOKEN).json() == {"active": True, "port": 8765}
    assert token != studio.auth.token
    assert token not in client.cookies.values()
    assert (
        client.get(
            f"{BASE}/projects", headers={"authorization": f"Bearer {studio.auth.token}"}
        ).status_code
        == 401
    )
    rotated = client.post(TOKEN).json()["token"]
    assert rotated != token
    client.cookies.clear()
    assert (
        client.get(f"{BASE}/projects", headers={"authorization": f"Bearer {token}"}).status_code
        == 401
    )
    headers = {"authorization": f"Bearer {rotated}"}
    assert client.get(f"{BASE}/projects", headers=headers).status_code == 200
    assert client.delete(TOKEN, headers=headers).status_code == 403
    studio.login()
    assert client.delete(TOKEN).status_code == 204
    assert client.get(f"{BASE}/projects", headers=headers).status_code == 401


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("POST", "/projects/p/artifacts"),
        ("GET", "/projects/p/artifacts"),
        ("PUT", "/projects/p/artifacts/a"),
        ("DELETE", "/projects/p/artifacts/a"),
        ("POST", "/projects/p/artifacts/a/deploy"),
        ("POST", "/projects/p/artifacts/a/run"),
        ("PUT", "/terminals/t/test-devices"),
        ("GET", "/terminals/t/output"),
        ("POST", "/exec"),
        ("GET", "/cli-token"),
        ("POST", "/cli-token"),
    ],
)
def test_cli_cannot_use_browser_routes(make_studio, method: str, path: str) -> None:
    studio = make_studio()
    token = studio.client.post(TOKEN).json()["token"]
    headers = {"authorization": f"Bearer {token}"}
    path = BASE + path
    assert studio.client.request(method, path, headers=headers).status_code == 403
    studio.client.cookies.clear()
    assert studio.client.request(method, path, headers=headers).status_code == 403


def test_cli_keeps_origin_checks_and_cannot_open_websocket(make_studio) -> None:
    studio = make_studio()
    token = studio.client.post(TOKEN).json()["token"]
    headers = {"authorization": f"Bearer {token}"}
    for extra in (
        {"host": "foreign.example:8765"},
        {"origin": "http://foreign.example"},
        {"sec-fetch-site": "cross-site"},
    ):
        assert (
            studio.client.get(f"{BASE}/projects", headers={**headers, **extra}).status_code == 403
        )
    with (
        pytest.raises(WebSocketDisconnect) as closed,
        studio.client.websocket_connect(
            studio.ws_url(f"{BASE}/events"), headers={**headers, "origin": "http://127.0.0.1:8765"}
        ),
    ):
        pass
    assert closed.value.code == WS_CLOSE_FORBIDDEN


async def test_sds_queries_running_loopback_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    async def disk_inventory(
        self: DiskService,
        environment_id: str,
        *,
        refresh: bool = False,
        compare: bool = False,
        cache_only: bool = False,
    ) -> DiskInventory:
        assert not compare and not cache_only
        return DiskInventory(environment_id=environment_id, machine="mock", version=int(refresh))

    monkeypatch.setattr(DiskService, "inventory", disk_inventory)
    services = create_services(tmp_path / "data")
    services.projects.register(str(tmp_path), name="테스트 프로젝트")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        auth = StudioAuth(port=port)
        app = create_app(
            services,
            auth=auth,
            frontend_dist=None,
            extra_setup=lambda app: install_agent(app, services, auth=auth),
        )
        server = uvicorn.Server(uvicorn.Config(app, log_level="error", access_log=False))
        task = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            async with asyncio.timeout(15):
                while not server.started and not task.done():  # noqa: ASYNC110 - uvicorn readiness flag
                    await asyncio.sleep(0.05)
            assert server.started
            async with httpx.AsyncClient(
                base_url=f"http://127.0.0.1:{port}", trust_env=False
            ) as client:
                assert (await client.get(auth.bootstrap_path)).status_code == 303
                token = (await client.post(TOKEN)).json()["token"]
                client.cookies.clear()
                headers = {"authorization": f"Bearer {token}"}
                approval = "/agent/ws/provider/api/sessions/s/runs/r/inputs/approval"
                assert (await client.post(approval, headers=headers, json={})).status_code == 403
            monkeypatch.setenv("SDS_TOKEN", token)
            args = ["--port", str(port)]
            assert await asyncio.to_thread(cli.main, [*args, "projects"]) == 0
            assert json.loads(capsys.readouterr().out)[0]["name"] == "테스트 프로젝트"
            assert await asyncio.to_thread(cli.main, [*args, "terminals"]) == 0
            assert json.loads(capsys.readouterr().out) == []
            assert await asyncio.to_thread(cli.main, [*args, "environments"]) == 0
            environment_id = json.loads(capsys.readouterr().out)[0]["id"]
            assert (
                await asyncio.to_thread(cli.main, [*args, "disks", environment_id, "--refresh"])
                == 0
            )
            inventory = json.loads(capsys.readouterr().out)
            assert inventory["environment_id"] == environment_id and inventory["version"] == 1
        finally:
            server.should_exit = True
            await asyncio.wait_for(task, 15)


def test_sds_help_without_credentials(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["help"]) == 0
    help_text = capsys.readouterr().out
    assert all(name in help_text for name in ("projects", "terminals", "environments", "disks"))
