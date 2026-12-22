from __future__ import annotations

import html
import os
import stat
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import unquote, urlparse

import pytest

from ssd_studio import __main__ as entry

URL = "http://127.0.0.1:8765/_studio/bootstrap/secret-token_value"


def test_console_interrupt_requests_graceful_shutdown_before_any_terminal_opens(
    monkeypatch, tmp_path: Path
) -> None:
    handlers = []

    @contextmanager
    def console_shutdown(stop):
        handlers.append(stop)
        try:
            yield
        finally:
            handlers.pop()

    def serve(server, sock):
        assert server.config.timeout_graceful_shutdown == 5
        assert not server.should_exit
        handlers[0]()
        assert server.should_exit and not server.force_exit

    monkeypatch.setattr(entry, "console_shutdown", console_shutdown)
    monkeypatch.setattr(entry, "_serve", serve)
    monkeypatch.setattr(entry, "install_agent", lambda *args, **kwargs: None)
    assert entry.main(["--no-browser", "--port", "0", "--data-dir", str(tmp_path)]) == 0
    assert not handlers


def test_redirect_page_is_private_and_points_to_bootstrap(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    directory = entry._write_redirect_page(URL)
    page = directory / "open.html"
    content = page.read_text(encoding="utf-8")
    assert f"url={html.escape(URL, quote=True)}'" in content
    if sys.platform != "win32":
        assert stat.S_IMODE(os.stat(directory).st_mode) == 0o700
        assert stat.S_IMODE(os.stat(page).st_mode) == 0o600


def test_posix_browser_gets_file_uri_not_token(monkeypatch, tmp_path: Path) -> None:
    windows = sys.platform == "win32"
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(entry.sys, "platform", "linux")
    monkeypatch.setattr(entry, "_REDIRECT_PAGE_TTL", 0.05)
    opened: list[str] = []
    monkeypatch.setattr(entry.webbrowser, "open", opened.append)
    entry._open_browser(URL)
    assert len(opened) == 1 and "secret-token" not in opened[0]
    parsed = urlparse(opened[0])
    assert parsed.scheme == "file"
    page = Path(unquote(parsed.path).lstrip("/") if windows else unquote(parsed.path))
    assert page.parent.parent == tmp_path
    # 잠시 뒤 디렉터리째 지운다.
    deadline = time.monotonic() + 5
    while page.parent.exists() and time.monotonic() < deadline:
        time.sleep(0.02)
    assert not page.parent.exists()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows 경로")
def test_windows_opens_url_directly(monkeypatch) -> None:
    opened: list[str] = []
    monkeypatch.setattr(entry.webbrowser, "open", opened.append)
    entry._open_browser(URL)
    assert opened == [URL]
