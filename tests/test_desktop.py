from __future__ import annotations

from pathlib import Path
from threading import Event
from types import SimpleNamespace

import uvicorn

from ssd_studio import __main__ as entry
from ssd_studio import desktop

BOOTSTRAP = "http://127.0.0.1:8765/_studio/bootstrap/desktop-test"


def test_only_studio_stays_in_main_window_and_external_links_need_user_gesture(monkeypatch) -> None:
    shell = desktop._DesktopWindow(BOOTSTRAP, lambda: None, lambda: False, lambda: None)
    opened: list[str] = []
    monkeypatch.setattr(desktop.webbrowser, "open", opened.append)
    studio = "http://127.0.0.1:8765/"
    preview = "http://localhost:3000/"
    for url in (studio, preview, "file:///C:/Windows", "https://github.com/"):
        navigation = SimpleNamespace(Uri=url, Cancel=False)
        shell.on_navigation(None, navigation)
        assert navigation.Cancel == (url != studio)
    for source, url, user in (
        (studio, BOOTSTRAP, True),
        (studio, "http://localhost:8765/", True),
        (studio, "file:///C:/Windows", True),
        (studio, "https://github.com/", False),
        (preview, "https://github.com/", True),
        (studio, preview, True),
        (studio, "https://github.com/", True),
    ):
        popup = SimpleNamespace(
            OriginalSourceFrameInfo=SimpleNamespace(Source=source),
            Uri=url,
            IsUserInitiated=user,
            Handled=False,
        )
        shell.on_new_window(None, popup)
        assert popup.Handled
    assert opened == [preview, "https://github.com/"]


def test_desktop_fallback_uses_ready_server_and_separate_browser_bootstrap(
    monkeypatch, tmp_path: Path
) -> None:
    server = uvicorn.Server(uvicorn.Config("unused"))
    browser_opened = Event()
    browser_url = "http://127.0.0.1:8765/_studio/bootstrap/browser-test"

    def serve(server, sock):
        server.started = True
        assert browser_opened.wait(5)

    def show(url, profile, stop, stopped):
        assert server.started and not server.should_exit and not stopped()
        assert url == BOOTSTRAP and profile == tmp_path
        raise desktop.DesktopUnavailable("WebView2 unavailable")

    def notify(message, *, offer_browser):
        assert offer_browser and "WebView2 unavailable" in message
        assert str(tmp_path / "studio.log") in message
        assert BOOTSTRAP not in message and browser_url not in message
        return True

    def open_browser(url):
        assert url == browser_url and not server.should_exit
        browser_opened.set()
        return True

    monkeypatch.setattr(entry, "_serve", serve)
    monkeypatch.setattr(entry, "show_window", show)
    monkeypatch.setattr(entry, "notify", notify)
    monkeypatch.setattr(entry, "_open_browser", open_browser)
    with entry._bind(0) as sock:
        assert (
            entry._serve_desktop(
                server, sock, BOOTSTRAP, browser_url, tmp_path, tmp_path / "studio.log"
            )
            == 0
        )
    assert server.should_exit and browser_opened.is_set()
