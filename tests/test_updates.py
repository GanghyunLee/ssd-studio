from __future__ import annotations

import hashlib
import io
import sys
from collections.abc import Callable
from pathlib import Path
from zipfile import ZipFile

import httpx2
import pytest
from agent_network import NetworkSettings, save_network_settings
from pydantic import SecretStr

from ssd_studio.api import updates
from tests.conftest import StudioFactory

_INFO = "/api/studio/updates"
_PREPARE = f"{_INFO}/prepare"


@pytest.fixture
def github(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    settings_path = tmp_path / "network.json"
    monkeypatch.setattr(updates, "default_settings_path", lambda: settings_path)
    monkeypatch.setattr(updates, "__version__", "0.0.2")
    configs: list[NetworkSettings] = []

    def mock(handler: Callable[[httpx2.Request], httpx2.Response]) -> None:
        def client(network: NetworkSettings, **kwargs) -> httpx2.AsyncClient:
            configs.append(network)
            return httpx2.AsyncClient(transport=httpx2.MockTransport(handler), **kwargs)

        monkeypatch.setattr(updates, "create_http_client", client)

    return mock, settings_path, configs


@pytest.mark.parametrize(
    ("tag", "draft", "prerelease", "expected"),
    [
        ("v0.0.10", False, False, "0.0.10"),
        ("v0.0.2", False, False, None),
        ("v0.01", False, False, None),
        ("v0.5.0-rc.1", False, True, None),
        ("v0.5.0", True, False, None),
    ],
)
def test_only_newer_stable_release_is_reported(
    make_studio: StudioFactory, github, tag, draft, prerelease, expected
) -> None:
    mock, _, configs = github

    def release(request: httpx2.Request) -> httpx2.Response:
        assert str(request.url) == f"{updates._API}/latest"
        return httpx2.Response(
            200,
            json={"tag_name": tag, "draft": draft, "prerelease": prerelease, "assets": []},
        )

    mock(release)
    studio = make_studio(login=False)
    assert studio.client.get(_INFO).status_code == 401
    assert studio.client.post(_PREPARE, json={"version": "0.0.10"}).status_code == 401
    assert not configs
    studio.login()
    response = studio.client.get(_INFO)
    assert response.status_code == 200
    assert response.json() == {
        "current_version": "0.0.2",
        "update": (
            {
                "version": expected,
                "release_url": f"{updates._RELEASES}/tag/{tag}",
                "asset_name": None,
                "can_prepare": False,
            }
            if expected
            else None
        ),
    }
    assert configs == [NetworkSettings(proxy_mode="system", use_system_ca=True)]


def test_inaccessible_release_does_not_look_up_to_date(make_studio: StudioFactory, github) -> None:
    mock, _, _ = github
    mock(lambda _: httpx2.Response(404))
    response = make_studio().client.get(_INFO)
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "update_release_access"


@pytest.mark.parametrize(
    ("status", "headers", "message", "code"),
    [
        (403, {"X-RateLimit-Remaining": "0"}, "Forbidden", "update_rate_limited"),
        (403, {"Retry-After": "60"}, "Forbidden", "update_rate_limited"),
        (403, {}, "You have exceeded a secondary rate limit.", "update_rate_limited"),
        (429, {}, "Too many requests", "update_rate_limited"),
        (403, {}, "Forbidden", "update_release_forbidden"),
    ],
)
def test_update_forbidden_or_rate_limited(
    make_studio: StudioFactory,
    github,
    status: int,
    headers: dict[str, str],
    message: str,
    code: str,
) -> None:
    mock, _, _ = github
    mock(lambda _: httpx2.Response(status, headers=headers, json={"message": message}))
    response = make_studio().client.get(_INFO)
    assert response.status_code == 503
    assert response.json()["error"]["code"] == code
    assert f"HTTP {status}" in response.json()["error"]["message"]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows 배포본")
@pytest.mark.parametrize("failure", [None, "digest", "path", "redirect"])
def test_prepare_release_uses_latest_network_settings_and_publishes_only_valid_zip(
    make_studio: StudioFactory, github, tmp_path: Path, failure: str | None
) -> None:
    mock, settings_path, configs = github
    buffer = io.BytesIO()
    with ZipFile(buffer, "w") as bundle:
        bundle.writestr("SSDStudio/ssd-studio.exe", b"exe")
        bundle.writestr("SSDStudio/_internal/python312.dll", b"dll")
        if failure == "path":
            bundle.writestr("SSDStudio/../unexpected.exe", b"unexpected")
    data = buffer.getvalue()
    digest = "0" * 64 if failure == "digest" else hashlib.sha256(data).hexdigest()
    asset_name = "SSDStudio-0.0.10-aabbcc-win-x64.zip"
    requests: list[str] = []

    def respond(request: httpx2.Request) -> httpx2.Response:
        requests.append(request.url.path)
        if request.url.host == "release-assets.githubusercontent.com":
            assert "Authorization" not in request.headers
            return httpx2.Response(200, content=data)
        assert request.url.host == "api.github.com"
        assert request.headers["Authorization"] == "Bearer fake-token"
        if request.url.path.endswith("/latest"):
            return httpx2.Response(
                200,
                json={
                    "tag_name": "v0.0.10",
                    "draft": False,
                    "prerelease": False,
                    "assets": [
                        {
                            "id": 42,
                            "name": asset_name,
                            "size": len(data),
                            "state": "uploaded",
                            "digest": f"sha256:{digest}",
                        }
                    ],
                },
            )
        assert request.url.path.endswith("/assets/42")
        assert request.headers["Accept"] == "application/octet-stream"
        host = (
            "example.invalid" if failure == "redirect" else "release-assets.githubusercontent.com"
        )
        return httpx2.Response(302, headers={"Location": f"https://{host}/artifact"})

    mock(respond)
    studio = make_studio(update_token="fake-token")
    assert studio.client.get(_INFO).json()["update"]["asset_name"] == asset_name
    config = NetworkSettings(
        proxy_mode="manual",
        proxy_url=SecretStr("https://corp-proxy.test:8080"),
        no_proxy="local.test",
        use_system_ca=False,
        ca_bundle=tmp_path / "company.pem",
    )
    save_network_settings(settings_path, config)
    assert studio.client.post(_PREPARE, json={"version": "0.0.9"}).status_code == 409
    assert not any(path.endswith("/assets/42") for path in requests)
    response = studio.client.post(_PREPARE, json={"version": "0.0.10"})
    assert configs == [NetworkSettings(), config, config]

    root = studio.services.data_dir / "updates"
    if failure:
        assert response.status_code == 503
        assert not list(root.iterdir())
        return
    assert response.status_code == 200
    exe = root / "0.0.10-42" / "SSDStudio" / "ssd-studio.exe"
    assert response.json() == {"executable": str(exe)}
    assert exe.read_bytes() == b"exe"
    assert studio.client.post(_PREPARE, json={"version": "0.0.10"}).json() == response.json()
    assert requests.count("/artifact") == 1
