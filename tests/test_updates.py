from __future__ import annotations

import hashlib
import io
import runpy
import sys
from collections.abc import Callable
from pathlib import Path
from zipfile import ZipFile

import httpx2
import pytest
from agent_network import NetworkSettings, save_network_settings
from pydantic import SecretStr

from ssd_studio import app, update_launcher
from ssd_studio.api import updates
from ssd_studio.errors import ConflictError
from ssd_studio.services.updates import VerifiedRelease, publish_update, write_json
from tests.conftest import StudioFactory

_INFO = "/api/studio/updates"
_PREPARE = f"{_INFO}/prepare"
_APPLY = f"{_INFO}/apply"


def test_manual_and_update_archives_have_separate_roots_and_identical_files(tmp_path: Path):
    source = tmp_path / "SSDStudio"
    files = {
        "ssd-studio.exe": b"gui",
        "ssd-studio-console.exe": b"console",
        "_internal/frontend/dist/index.html": b"Dev Studio",
        "BUILD-INFO.txt": b"SSD Studio 0.0.10",
    }
    for path, data in files.items():
        target = source / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)

    build = runpy.run_path(str(Path(__file__).resolve().parents[1] / "packaging/build_exe.py"))
    build["_write_archives"](source, "0.0.10", "abc1234")
    update = tmp_path / "SSDStudio-0.0.10-abc1234-win-x64.zip"
    manual = tmp_path / "SSDStudio-0.0.10-win-x64.zip"
    assert updates._windows_zip(update.name, "0.0.10")
    assert not updates._windows_zip(manual.name, "0.0.10")
    for path, root in [(update, "SSDStudio"), (manual, "SSDStudio-0.0.10")]:
        with ZipFile(path) as bundle:
            assert sorted(bundle.namelist()) == sorted(f"{root}/{name}" for name in files)
            for name, data in files.items():
                assert bundle.read(f"{root}/{name}") == data

    destination = tmp_path / "0.0.10-1"
    assert publish_update(update, destination) == destination / "SSDStudio/ssd-studio.exe"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows 배포본")
@pytest.mark.parametrize(
    ("cached_version", "redirect"), [("0.0.9", False), ("0.0.10", False), ("0.0.11", True)]
)
def test_anchor_redirects_only_to_a_newer_release(
    tmp_path: Path, monkeypatch, cached_version, redirect
):
    anchor = tmp_path / "installed" / "ssd-studio.exe"
    data_dir = tmp_path / "data"
    updates_dir = data_dir / "updates"
    updates_dir.mkdir(parents=True)
    archive = tmp_path / "release.zip"
    with ZipFile(archive, "w") as bundle:
        bundle.writestr("SSDStudio/ssd-studio.exe", b"cached-exe")
        bundle.writestr("SSDStudio/_internal/python312.dll", b"dll")
    cached = updates_dir / f"{cached_version}-1"
    cached_exe = publish_update(archive, cached)
    write_json(updates_dir / "active.json", {"anchor": str(anchor), "release": cached.name})
    monkeypatch.setattr(update_launcher, "__version__", "0.0.10")

    pinned = publish_update(archive, updates_dir / "0.0.10-2")
    unrelated = publish_update(archive, tmp_path / "0.0.10-2")
    for current in (anchor, pinned, unrelated, cached_exe):
        monkeypatch.setattr(update_launcher, "_executable", lambda path=current: path)
        with update_launcher.UpdateLauncher(data_dir, [], None).launch() as target:
            assert target == (cached_exe if redirect and current in (anchor, pinned) else None)

    monkeypatch.setattr(update_launcher, "_executable", lambda: pinned)
    with update_launcher.UpdateLauncher(
        data_dir, [], update_launcher.Trial(tmp_path)
    ).launch() as target:
        assert target is None
    cached_exe.write_bytes(b"changed")
    with update_launcher.UpdateLauncher(data_dir, [], None).launch() as target:
        assert target is None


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
        if request.url.host == "github.com":
            return httpx2.Response(404)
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


def test_public_latest_installed_does_not_request_the_api(
    make_studio: StudioFactory, github
) -> None:
    mock, _, _ = github

    def redirect(request: httpx2.Request) -> httpx2.Response:
        assert str(request.url) == f"{updates._RELEASES}/latest"
        assert "Authorization" not in request.headers
        return httpx2.Response(302, headers={"Location": f"{updates._PUBLIC_TAG_PATH}v0.0.2"})

    mock(redirect)
    response = make_studio().client.get(_INFO)
    assert response.status_code == 200
    assert response.json() == {"current_version": "0.0.2", "update": None}


@pytest.mark.skipif(sys.platform != "win32", reason="Windows 배포본")
@pytest.mark.parametrize(
    "failure", [None, "timeout", "missing_asset", "digest", "redirect", "oversize", "last_request"]
)
def test_public_zip_when_api_unavailable(
    make_studio: StudioFactory, github, monkeypatch: pytest.MonkeyPatch, failure: str | None
) -> None:
    mock, _, _ = github
    buffer = io.BytesIO()
    with ZipFile(buffer, "w") as bundle:
        bundle.writestr("SSDStudio/ssd-studio.exe", b"exe")
        bundle.writestr("SSDStudio/_internal/python312.dll", b"dll")
    data = buffer.getvalue()
    if failure == "oversize":
        monkeypatch.setattr(updates, "_MAX_ZIP_BYTES", len(data) - 1)
    name = "SSDStudio-0.0.10-ab12-win-x64.zip"
    path = f"/{updates._REPO}/releases/download/v0.0.10/{name}"
    digest = "0" * 64 if failure == "digest" else hashlib.sha256(data).hexdigest()
    requests: list[str] = []

    def respond(request: httpx2.Request) -> httpx2.Response:
        assert "Authorization" not in request.headers
        requests.append(request.url.path)
        if request.url.host == "api.github.com":
            assert str(request.url) == f"{updates._API}/latest"
            if failure == "timeout":
                raise httpx2.ReadTimeout("timeout")
            if failure == "last_request":
                return httpx2.Response(
                    200,
                    headers={"X-RateLimit-Remaining": "0"},
                    json={
                        "tag_name": "v0.0.10",
                        "draft": False,
                        "prerelease": False,
                        "assets": [
                            {
                                "id": 88,
                                "name": name,
                                "size": len(data),
                                "state": "uploaded",
                                "digest": f"sha256:{digest}",
                            }
                        ],
                    },
                )
            if failure == "missing_asset":
                return httpx2.Response(
                    200,
                    json={"tag_name": "v0.0.10", "draft": False, "prerelease": False, "assets": []},
                )
            return httpx2.Response(429, headers={"Retry-After": "120"})
        if request.url.host == "release-assets.githubusercontent.com":
            return httpx2.Response(200, content=data)
        assert request.url.host == "github.com"
        if request.url.path.endswith("/latest"):
            return httpx2.Response(302, headers={"Location": f"{updates._RELEASES}/tag/v0.0.10"})
        if request.url.path.endswith("/expanded_assets/v0.0.10"):
            return httpx2.Response(
                200, text=(f'<li><a href="{path}">{name}</a><span>sha256:{digest}</span></li>')
            )
        assert request.url.path == path
        host = (
            "invalid.example" if failure == "redirect" else "release-assets.githubusercontent.com"
        )
        return httpx2.Response(302, headers={"Location": f"https://{host}/download"})

    mock(respond)
    studio = make_studio()
    info = studio.client.get(_INFO).json()["update"]
    assert info["can_prepare"] and info["asset_name"] == name
    if failure == "last_request":
        assert "notice" not in info
    else:
        assert "SHA-256" in info["notice"]
    if failure == "timeout":
        assert "초과" in info["notice"]
    elif failure not in ("missing_asset", "last_request"):
        assert "429" in info["notice"] and "부터" in info["notice"]
    assert studio.client.post(_PREPARE, json={"version": "0.0.9"}).status_code == 409
    assert path not in requests
    response = studio.client.post(_PREPARE, json={"version": "0.0.10"})
    if failure in ("digest", "redirect", "oversize"):
        assert response.status_code == 503
        assert not list((studio.services.data_dir / "updates").iterdir())
        return
    assert response.status_code == 200
    exe = Path(response.json()["executable"])
    assert exe.read_bytes() == b"exe"
    local = studio.client.get(f"{_INFO}/local").json()
    assert local["prepared"] == {"version": "0.0.10", "executable": str(exe)}
    assert studio.client.post(_PREPARE, json={"version": "0.0.10"}).json() == response.json()
    assert requests.count(path) == 1
    if failure == "last_request":
        assert exe.parent.parent.name == "0.0.10-88"
        assert not any("/expanded_assets/" in url for url in requests)
    if failure is None:
        assert requests.count(f"/repos/{updates._REPO}/releases/latest") == 1


@pytest.mark.parametrize(
    "invalid", ["repository", "tag", "foreign", "query", "separate", "no_digest"]
)
def test_unverified_public_asset_keeps_manual_link(
    make_studio: StudioFactory, github, invalid: str
) -> None:
    mock, _, _ = github
    path = f"/{updates._REPO}/releases/download/v0.0.10/win-x64.zip"
    if invalid == "repository":
        path = path.replace(updates._REPO, "other/studio")
    elif invalid == "tag":
        path = path.replace("v0.0.10", "v0.0.11")
    elif invalid == "foreign":
        path = f"https://example.invalid{path}"
    elif invalid == "query":
        path += "?a"
    sep = "</li><li>" if invalid == "separate" else ""
    digest = "" if invalid == "no_digest" else "sha256:" + "1" * 64

    def respond(request: httpx2.Request) -> httpx2.Response:
        if request.url.host == "api.github.com":
            return httpx2.Response(403)
        if request.url.path.endswith("/latest"):
            return httpx2.Response(302, headers={"Location": f"{updates._RELEASES}/tag/v0.0.10"})
        assert request.url.path.endswith("/expanded_assets/v0.0.10")
        return httpx2.Response(
            200, text=f'<li><a href="{path}">zip</a>{sep}<span>{digest}</span></li>'
        )

    mock(respond)
    studio = make_studio()
    info = studio.client.get(_INFO).json()["update"]
    assert not info["can_prepare"] and info["asset_name"] is None
    assert "403" in info["notice"] and "SHA-256" in info["notice"]
    assert info["release_url"] == f"{updates._RELEASES}/tag/v0.0.10"


def test_public_link_remains_available_until_the_api_cooldown_ends(
    make_studio: StudioFactory, github, monkeypatch: pytest.MonkeyPatch
) -> None:
    mock, _, _ = github
    tag = "v0.0.10"
    api_calls = 0
    now = [100.0]
    monkeypatch.setattr(updates, "monotonic", lambda: now[0])

    def respond(request: httpx2.Request) -> httpx2.Response:
        nonlocal api_calls
        assert "Authorization" not in request.headers
        if request.url.host == "github.com":
            return httpx2.Response(302, headers={"Location": f"{updates._RELEASES}/tag/{tag}"})
        assert str(request.url) == f"{updates._API}/latest"
        api_calls += 1
        if api_calls == 1:
            return httpx2.Response(403, headers={"Retry-After": "120"})
        return httpx2.Response(
            200, json={"tag_name": tag, "draft": False, "prerelease": False, "assets": []}
        )

    mock(respond)
    studio = make_studio()
    for tick in (100.0, 219.0):
        now[0] = tick
        response = studio.client.get(_INFO)
        assert response.status_code == 200
        update = response.json()["update"]
        notice = update.pop("notice")
        assert "HTTP 403" in notice and "부터 API" in notice and "HTTP 302" in notice
        assert update == {
            "version": "0.0.10",
            "release_url": f"{updates._RELEASES}/tag/{tag}",
            "asset_name": None,
            "can_prepare": False,
        }
    assert api_calls == 1
    now[0] = 220.0
    assert studio.client.get(_INFO).status_code == 200
    assert api_calls == 2


@pytest.mark.parametrize(
    "location", ["https://example.test/GanghyunLee/ssd-studio/releases/tag/v0.0.10", "/login"]
)
def test_public_update_ignores_an_untrusted_redirect(make_studio: StudioFactory, github, location):
    mock, _, _ = github

    def respond(request: httpx2.Request) -> httpx2.Response:
        if str(request.url) == f"{updates._RELEASES}/latest":
            return httpx2.Response(302, headers={"Location": location})
        assert str(request.url) == f"{updates._API}/latest"
        return httpx2.Response(429)

    mock(respond)
    response = make_studio().client.get(_INFO)
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "update_rate_limited"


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


def test_apply_requires_session_verified_release_and_confirmation(
    make_studio: StudioFactory, github, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    launches: list[Path] = []
    stops: list[bool] = []
    active = True

    def start(release: VerifiedRelease) -> Callable[[], None]:
        nonlocal active
        if launches:
            raise ConflictError("이미 적용 중", code="update_in_progress")
        launches.append(release.verify())
        active = True
        return launches.clear

    def router(data_dir: Path, token: str | None, **_):
        return updates.create_update_router(
            data_dir,
            token,
            start_update=start,
            stop_server=lambda: stops.append(True),
            work_active=lambda: active,
        )

    monkeypatch.setattr(app, "create_update_router", router)
    studio = make_studio(login=False)
    body = {"version": "0.0.10"}
    assert studio.client.post(_APPLY, json=body).status_code == 401
    studio.login()
    target = studio.services.data_dir / "updates" / "0.0.10-42"
    exe = target / "SSDStudio" / "ssd-studio.exe"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"unverified")
    assert studio.client.post(_APPLY, json=body).status_code == 409
    assert studio.client.post(_APPLY, json={**body, "executable": str(exe)}).status_code == 422
    exe.write_bytes(b"verified")
    internal = exe.parent / "_internal" / "python312.dll"
    internal.parent.mkdir()
    internal.write_bytes(b"dll")
    archive = tmp_path / "release.zip"
    with ZipFile(archive, "w") as bundle:
        bundle.write(exe, "SSDStudio/ssd-studio.exe")
        bundle.write(internal, "SSDStudio/_internal/python312.dll")
    publish_update(archive, target)
    local = studio.client.get(f"{_INFO}/local").json()
    assert local["prepared"] == {**body, "executable": str(exe)}
    response = studio.client.post(_APPLY, json=body)
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "update_work_active"
    assert not launches and not stops
    active = False
    response = studio.client.post(_APPLY, json=body)
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "update_work_active"
    assert not launches and not stops
    confirmed = {**body, "confirm_stop": True}
    internal.write_bytes(b"modified dll")
    assert studio.client.post(_APPLY, json=confirmed).status_code == 503
    assert not launches and not stops
    internal.write_bytes(b"dll")
    assert studio.client.post(_APPLY, json=confirmed).status_code == 202
    assert launches == [exe] and stops == [True]
    duplicate = studio.client.post(_APPLY, json=confirmed)
    assert duplicate.status_code == 409
    assert duplicate.json()["error"]["code"] == "update_in_progress"
    assert launches == [exe] and stops == [True]
