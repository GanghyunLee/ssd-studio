"""Preview addresses and the authenticated Windows launcher. Never start a real browser."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import ANY, Mock

import pytest

from ssd_studio.errors import InvalidRequestError
from ssd_studio.services import preview

from .conftest import StudioFactory

API = "/api/studio/preview/edge"


@pytest.mark.parametrize(
    "url",
    [
        "http://localhost:8080",
        "http://192.168.1.3/page?a=b&c=%20#d",
        "http://[2001:db8::1]:65535",
        "HTTPS://배포.example/페이지@v2",
        "https://intranet/",
        "https://example.org/".ljust(8192, "a"),
    ],
)
def test_preview_address_preserved(url: str) -> None:
    assert preview.validate_preview_url(url) == url


@pytest.mark.parametrize(
    "url",
    [
        "file:///tmp/file",
        "javascript:alert(0)",
        "microsoft-edge:https://example.org/",
        "localhost:5173",
        "//intranet",
        "https:///host",
        "https://",
        "http://localhost:",
        "http://localhost:0",
        "http://localhost:65536",
        "http://[::1",
        "http://user:secret@host",
        "https://@host",
        "https://host\\@example.org",
        "https://host/ab cd",
        "https://host/path\n",
        "https://host/\x00",
        "https://host/\t",
        "https://example.org/".ljust(8193, "a"),
    ],
)
def test_preview_address_rejected(url: str) -> None:
    with pytest.raises(InvalidRequestError):
        preview.validate_preview_url(url)


@pytest.fixture
def launcher(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> tuple[Path, Mock]:
    executable = tmp_path / "Microsoft" / "Edge" / "Application" / "msedge.exe"
    executable.parent.mkdir(parents=True)
    executable.touch()
    launch = Mock()
    monkeypatch.setattr(preview, "subprocess", SimpleNamespace(Popen=launch))
    monkeypatch.setattr(preview, "_WINDOWS", True)
    monkeypatch.setattr(preview, "_installation_roots", lambda: iter((tmp_path,)))
    return executable, launch


def test_edge_new_window_uses_normal_profile(
    make_studio: StudioFactory, launcher: tuple[Path, Mock], monkeypatch: pytest.MonkeyPatch
) -> None:
    executable, launch = launcher
    studio = make_studio()
    secrets = ("SDS_TOKEN", "TEST_PROVIDER_TOKEN", "OPENAI_API_KEY", "CODEX_API_KEY")
    for name in secrets:
        monkeypatch.setenv(name, "secret")
    studio.services.environments.set_protected_env(["TEST_PROVIDER_TOKEN"])
    for url in ("https://staging:8765/auth?a=1&b=%20#main", "http://localhost:5173/"):
        response = studio.client.post(API, json={"url": url})
        assert response.status_code == 204 and not response.content
        launch.assert_called_once_with(
            [str(executable), "--new-window", url], shell=False, cwd=executable.parent, env=ANY
        )
        assert set(secrets).isdisjoint(launch.call_args.kwargs["env"])
        launch.reset_mock()


def test_edge_requires_studio_session_and_validates_url(
    make_studio: StudioFactory, launcher: tuple[Path, Mock]
) -> None:
    _, launch = launcher
    studio = make_studio(login=False, dev=True)
    client = studio.client
    payload = {"url": "https://example.org"}
    assert client.post(API, json=payload).status_code == 401
    studio.login()
    assert client.post(API, json=payload, headers={"origin": "https://other"}).status_code == 403
    assert client.post(API, json={**payload, "flags": ["--other"]}).status_code == 422
    for url in (
        "file:///tmp/x",
        "http://user:password@host",
        "http://127.0.0.1:3000",
        "http://127.1:3000",
        "http://localhost:8765",
        "http://LOCALHOST.:5173",
        "http://%6cocalhost:5173",
        "http://[::1]:8765",
        "http://[::ffff:127.0.0.1]:8765",
        "http://0.0.0.0:5173",
    ):
        response = client.post(API, json={"url": url})
        assert response.status_code == 422 and "password" not in response.text
    launch.assert_not_called()


def test_edge_reports_unavailable(
    make_studio: StudioFactory, launcher: tuple[Path, Mock], monkeypatch: pytest.MonkeyPatch
) -> None:
    executable, launch = launcher
    client = make_studio().client
    payload = {"url": "https://example.org"}
    launch.side_effect = OSError()
    assert client.post(API, json=payload).status_code == 503
    executable.unlink()
    assert client.post(API, json=payload).status_code == 503
    monkeypatch.setattr(preview, "_WINDOWS", False)
    assert client.post(API, json=payload).status_code == 501
    assert launch.call_count == 1
