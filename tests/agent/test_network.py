"""System routing and saved network policy across the three Studio entry points."""

import sys

import pytest
from agent_network import system

from ssd_studio.agent import network, planner
from ssd_studio.services.db_models import DbSourceInput

from .conftest import FakeBuilds, World, running_studio


@pytest.mark.parametrize("tls", [False, True])
def test_oracle_respects_windows_exceptions_with_environment_proxy(
    monkeypatch: pytest.MonkeyPatch, tls: bool
) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(
        system, "getproxies_environment", lambda: {"https": "env.test:8080", "no": "env.test"}
    )
    monkeypatch.setattr(
        system,
        "_windows_proxies",
        lambda: {"all": "system.test:3128", "no": "12.*.*.*,*.corp.test"},
    )
    source = DbSourceInput.model_validate(
        dict(
            name="Oracle",
            engine="oracle",
            host="12.1.2.3",
            port=1621,
            database="ORCL",
            oracle_sid=True,
            username="reader",
            password="",
            tls=tls,
        )
    )
    assert network.db_network(source).proxy is None
    outside = source.model_copy(update={"host": "112.1.2.3"})
    assert network.db_network(outside).proxy == "http://env.test:8080"


async def test_all_studios_read_the_saved_network_policy(
    world: World, builds: FakeBuilds, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("SSD_STUDIO_EXCEL_AUTOMATION", raising=False)
    monkeypatch.delenv("SSD_STUDIO_EXCEL_EXPORT", raising=False)
    monkeypatch.setattr(planner, "build_agent_service", builds)
    async with running_studio(world) as studio, studio.client() as client:
        saved = await client.put(
            "/api/settings/network",
            json={"proxy_mode": "system", "no_proxy": "extra.test", "use_system_ca": False},
        )
        saved.raise_for_status()
        for base in (
            studio.base,
            f"/excel-agent/{world.workspace_id}/mock",
            "/db-agent/_standalone/mock",
        ):
            response = await client.post(f"{base}/api/sessions")
            assert response.status_code == 201, response.text
        assert len(builds.settings) == 3
        assert all(settings.network == network.settings() for settings in builds.settings)
        assert network.settings().no_proxy == "extra.test"
