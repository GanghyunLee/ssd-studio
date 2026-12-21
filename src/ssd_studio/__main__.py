"""SSD Studio 실행 진입점. Windows 배포본은 기본으로 내장 창을 연다.

127.0.0.1에만 바인딩한다. 다른 호스트에 여는 옵션은 두지 않는다(로컬 터미널을 노출하므로).
"""

from __future__ import annotations

import argparse
import asyncio
import atexit
import html
import logging
import os
import shutil
import socket
import sys
import tempfile
import threading
import webbrowser
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import uvicorn
from uvicorn.config import LOGGING_CONFIG

from ssd_studio import __version__
from ssd_studio.agent.mount import install_agent
from ssd_studio.api.auth import DEV_SERVER_PORT, StudioAuth
from ssd_studio.api.updates import GITHUB_TOKEN_ENV
from ssd_studio.app import create_app
from ssd_studio.desktop import DesktopUnavailable, console_shutdown, notify, show_window
from ssd_studio.services import create_services
from ssd_studio.services.paths import make_private_dir, resolve_data_dir

HOST = "127.0.0.1"
DEFAULT_PORT = 8765
FRONTEND_DIST_ENV = "SSD_STUDIO_FRONTEND_DIST"
_REDIRECT_PAGE = "open.html"
_REDIRECT_PAGE_TTL = 120.0
_LOG = logging.getLogger(__name__)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ssd-studio", description="SSD Studio 로컬 서버")
    parser.add_argument(
        "--port",
        type=int,
        default=None,
        help=f"포트(기본 {DEFAULT_PORT}). 지정하지 않으면 기본 포트가 사용 중일 때 빈 포트를 쓴다.",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--desktop", action="store_true", help="Windows 내장 창을 연다")
    mode.add_argument("--browser", action="store_true", help="기본 브라우저를 연다")
    mode.add_argument("--no-browser", action="store_true", help="서버만 실행한다")
    parser.add_argument(
        "--dev", action="store_true", help=f"Vite 개발 서버({DEV_SERVER_PORT}) origin을 허용한다"
    )
    parser.add_argument("--data-dir", type=Path, default=None, help="데이터 디렉터리")
    parser.add_argument("--version", action="version", version=__version__)
    args = parser.parse_args(argv)
    if args.desktop and (sys.platform != "win32" or args.dev):
        parser.error("--desktop은 --dev 없이 Windows에서만 사용할 수 있다.")
    desktop = sys.platform == "win32" and (
        args.desktop
        or (getattr(sys, "frozen", False) and not (args.browser or args.no_browser or args.dev))
    )
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    if not desktop:
        return _run(args, log_path=None)

    log_path = None
    try:
        with _desktop_log(args.data_dir) as log_path:
            try:
                return _run(args, log_path=log_path)
            except (OSError, ServerStartupError) as exc:
                _LOG.exception("SSD Studio 시작 실패")
                reason = str(exc)
            except Exception:
                _LOG.exception("SSD Studio 시작 실패")
                reason = "SSD Studio를 초기화하지 못했다."
    except OSError:
        _LOG.exception("SSD Studio 로그 파일을 열지 못했다")
        reason = "로그 파일을 열지 못했다."
    notify(f"{reason}\n\n로그: {log_path or '실행 콘솔'}")
    return 1


class ServerStartupError(RuntimeError):
    pass


@contextmanager
def _desktop_log(data_dir: Path | None) -> Iterator[Path]:
    directory = resolve_data_dir(data_dir) / "logs"
    try:
        make_private_dir(directory)
        handler = logging.FileHandler(directory / "studio.log", encoding="utf-8")
    except OSError:
        directory = Path(tempfile.mkdtemp(prefix="ssd-studio-logs-"))
        handler = logging.FileHandler(directory / "studio.log", encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger()
    root.addHandler(handler)
    try:
        yield directory / "studio.log"
    finally:
        root.removeHandler(handler)
        handler.close()


def _run(args: argparse.Namespace, *, log_path: Path | None) -> int:
    # GitHub 토큰은 요청을 보내는 앱만 보관한다. 하위 셸·Provider에는 상속하지 않는다.
    update_token = os.environ.pop(GITHUB_TOKEN_ENV, None) or None
    try:
        sock = _bind(args.port)
    except OSError as exc:
        if log_path is None:
            raise SystemExit(str(exc)) from exc
        raise
    with sock:
        return _run_bound(args, sock, log_path=log_path, update_token=update_token)


def _run_bound(
    args: argparse.Namespace,
    sock: socket.socket,
    *,
    log_path: Path | None,
    update_token: str | None,
) -> int:
    port = sock.getsockname()[1]
    auth = StudioAuth(port=port, dev=args.dev)
    services = create_services(args.data_dir)
    app = create_app(
        services,
        auth=auth,
        frontend_dist=_frontend_dist(),
        dev=args.dev,
        update_token=update_token,
        extra_setup=lambda app: install_agent(app, services, auth=auth),
    )
    url = auth.bootstrap_url(port=DEV_SERVER_PORT if args.dev else port)
    config = uvicorn.Config(
        app,
        host=HOST,
        port=port,
        lifespan="on",
        proxy_headers=False,
        server_header=False,
        access_log=log_path is None,
        log_config=None if log_path else LOGGING_CONFIG,
        timeout_graceful_shutdown=5 if log_path else None,
    )
    server = uvicorn.Server(config)
    print(f"SSD Studio {__version__}  데이터: {services.data_dir}", flush=True)
    if log_path is not None:
        profile = services.data_dir / "webview2"
        desktop_url = auth.desktop_bootstrap_url()
        _LOG.info("내장 창 모드 http://%s:%d, 로그: %s", HOST, port, log_path)
        return _serve_desktop(server, sock, desktop_url, url, profile, log_path)
    if args.dev:
        print(
            f"개발 모드: API 서버 http://{HOST}:{port} . Vite가 /api, /agent, /_studio를 "
            "이 주소로 프록시해야 한다(WebSocket 포함).",
            flush=True,
        )
    print(f"열기: {url}", flush=True)
    if getattr(sys, "frozen", False):
        print("이 창을 닫거나 Ctrl+C를 누르면 SSD Studio가 종료된다.", flush=True)
    if not args.no_browser:
        _open_browser(url)
    _serve(server, sock)
    return 0


def _serve(server: uvicorn.Server, sock: socket.socket) -> None:
    if sys.platform == "win32":
        # 서브프로세스(asyncio)와 ConPTY에는 Proactor 루프가 필요하다.
        asyncio.run(server.serve(sockets=[sock]), loop_factory=asyncio.ProactorEventLoop)
    else:
        asyncio.run(server.serve(sockets=[sock]))


def _serve_desktop(
    server: uvicorn.Server,
    sock: socket.socket,
    desktop_url: str,
    browser_url: str,
    profile: Path,
    log_path: Path,
) -> int:
    def run_server() -> None:
        try:
            _serve(server, sock)
        except (Exception, SystemExit):
            _LOG.exception("내장 창의 서버 실행 실패")
            failed.set()

    def stop() -> None:
        server.should_exit = True

    failed = threading.Event()
    worker = threading.Thread(target=run_server, name="ssd-studio-server")
    worker.start()
    try:
        # Uvicorn sets started after startup completes and the event loop owns the listening socket.
        while not server.started and worker.is_alive():
            worker.join(0.05)
        if not server.started or not worker.is_alive():
            raise ServerStartupError("SSD Studio 서버가 시작되지 않았다.")
        try:
            show_window(desktop_url, profile, stop, lambda: not worker.is_alive())
        except DesktopUnavailable as exc:
            _LOG.warning("내장 창을 열 수 없다: %s", exc)
            if not notify(
                f"{exc}\n\n기본 브라우저에서 SSD Studio를 열겠습니까?\n\n로그: {log_path}",
                offer_browser=True,
            ):
                return 1
            try:
                opened = _open_browser(browser_url)
            except OSError:
                opened = False
            if not opened:
                raise ServerStartupError(
                    "기본 브라우저를 열지 못했다. --browser 옵션으로 다시 실행할 수 있다."
                ) from None
            _LOG.info("기본 브라우저에서 실행 중. Ctrl+C로 종료한다.")
            with console_shutdown(stop):
                while worker.is_alive():
                    worker.join(0.2)
        return int(failed.is_set())
    except KeyboardInterrupt:
        return 0
    finally:
        stop()
        worker.join()


def _bind(port: int | None) -> socket.socket:
    """명시한 포트는 그 포트만, 아니면 기본 포트 → 빈 포트 순으로 바인딩한다."""
    candidates = [port] if port is not None else [DEFAULT_PORT, 0]
    error: OSError | None = None
    for candidate in candidates:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        if sys.platform == "win32":
            # 다른 프로세스가 같은 포트에 SO_REUSEADDR로 끼어드는 것을 막는다.
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((HOST, candidate))
            sock.listen(128)
        except OSError as exc:
            sock.close()
            error = exc
            continue
        return sock
    raise OSError(f"{HOST}:{port or DEFAULT_PORT}에 바인딩할 수 없다: {error}") from error


def _open_browser(url: str) -> bool:
    """부트스트랩 주소(토큰 포함)를 브라우저로 연다.

    POSIX: `webbrowser.open(url)`은 URL을 xdg-open/브라우저의 프로세스 인수로 넘기므로 같은 호스트의
    다른 사용자가 `/proc/<pid>/cmdline`이나 ps로 토큰을 읽을 수 있다. 본인만 읽을 수 있는 임시
    HTML 파일이 주소로 이동시키게 하고 그 파일 경로만 넘긴다. 파일은 잠시 뒤 지운다.
    Windows: ShellExecute가 URL을 브라우저 명령줄에 넘기지만 다른 사용자 프로세스의 명령줄은
    관리자만 읽을 수 있다(프로세스 DACL). 관리자는 어차피 이 서버를 제어할 수 있다.
    """
    if sys.platform == "win32":
        return webbrowser.open(url)
    directory = _write_redirect_page(url)
    atexit.register(shutil.rmtree, directory, ignore_errors=True)
    opened = webbrowser.open((directory / _REDIRECT_PAGE).as_uri())
    # 브라우저가 처음 뜨는 데 걸리는 시간을 넉넉히 둔다.
    timer = threading.Timer(
        _REDIRECT_PAGE_TTL, shutil.rmtree, (directory,), {"ignore_errors": True}
    )
    timer.daemon = True
    timer.start()
    return opened


def _write_redirect_page(url: str) -> Path:
    """0700 임시 디렉터리 안에 0600 HTML 파일을 만든다. 디렉터리 경로를 돌려준다."""
    directory = Path(tempfile.mkdtemp(prefix="ssd-studio-"))
    target = html.escape(url, quote=True)
    page = (
        "<!doctype html><meta charset='utf-8'><meta name='referrer' content='no-referrer'>"
        f"<meta http-equiv='refresh' content='0;url={target}'>"
        f"<title>SSD Studio</title><a href='{target}'>SSD Studio 열기</a>"
    )
    fd = os.open(directory / _REDIRECT_PAGE, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(page)
    return directory


def _frontend_dist() -> Path:
    override = os.environ.get(FRONTEND_DIST_ENV)
    if override:
        return Path(override)
    bundle = getattr(sys, "_MEIPASS", None)
    if getattr(sys, "frozen", False) and bundle:
        # PyInstaller 실행 파일: packaging/ssd-studio.spec이 frontend/dist를 번들에 넣는다.
        return Path(bundle) / "frontend" / "dist"
    # src/ssd_studio/__main__.py → 저장소 루트/frontend/dist
    return Path(__file__).resolve().parents[2] / "frontend" / "dist"


if __name__ == "__main__":
    raise SystemExit(main())
