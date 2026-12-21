"""실행 진입점: `ssd-studio [--port 8765] [--no-browser] [--dev] [--data-dir PATH]`.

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
from pathlib import Path

import uvicorn

from ssd_studio import __version__
from ssd_studio.agent.mount import install_agent
from ssd_studio.api.auth import DEV_SERVER_PORT, StudioAuth
from ssd_studio.api.updates import GITHUB_TOKEN_ENV
from ssd_studio.app import create_app
from ssd_studio.services import create_services

HOST = "127.0.0.1"
DEFAULT_PORT = 8765
FRONTEND_DIST_ENV = "SSD_STUDIO_FRONTEND_DIST"
_REDIRECT_PAGE = "open.html"
_REDIRECT_PAGE_TTL = 120.0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ssd-studio", description="SSD Studio 로컬 서버")
    parser.add_argument(
        "--port",
        type=int,
        default=None,
        help=f"포트(기본 {DEFAULT_PORT}). 지정하지 않으면 기본 포트가 사용 중일 때 빈 포트를 쓴다.",
    )
    parser.add_argument("--no-browser", action="store_true", help="브라우저를 열지 않는다")
    parser.add_argument(
        "--dev", action="store_true", help=f"Vite 개발 서버({DEV_SERVER_PORT}) origin을 허용한다"
    )
    parser.add_argument("--data-dir", type=Path, default=None, help="데이터 디렉터리")
    parser.add_argument("--version", action="version", version=__version__)
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    # GitHub 토큰은 요청을 보내는 앱만 보관한다. 하위 셸·Provider에는 상속하지 않는다.
    update_token = os.environ.pop(GITHUB_TOKEN_ENV, None) or None

    sock = _bind(args.port)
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

    print(f"SSD Studio {__version__}  데이터: {services.data_dir}", flush=True)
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

    config = uvicorn.Config(
        app, host=HOST, port=port, lifespan="on", proxy_headers=False, server_header=False
    )
    server = uvicorn.Server(config)
    if sys.platform == "win32":
        # 서브프로세스(asyncio)와 ConPTY에는 Proactor 루프가 필요하다.
        asyncio.run(server.serve(sockets=[sock]), loop_factory=asyncio.ProactorEventLoop)
    else:
        asyncio.run(server.serve(sockets=[sock]))
    return 0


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
            # 브라우저가 서버 루프보다 먼저 접속해도 연결이 대기열에 들어가게 미리 listen한다.
            sock.listen(128)
        except OSError as exc:
            sock.close()
            error = exc
            continue
        return sock
    raise SystemExit(f"{HOST}:{port or DEFAULT_PORT}에 바인딩할 수 없다: {error}")


def _open_browser(url: str) -> None:
    """부트스트랩 주소(토큰 포함)를 브라우저로 연다.

    POSIX: `webbrowser.open(url)`은 URL을 xdg-open/브라우저의 프로세스 인수로 넘기므로 같은 호스트의
    다른 사용자가 `/proc/<pid>/cmdline`이나 ps로 토큰을 읽을 수 있다. 본인만 읽을 수 있는 임시
    HTML 파일이 주소로 이동시키게 하고 그 파일 경로만 넘긴다. 파일은 잠시 뒤 지운다.
    Windows: ShellExecute가 URL을 브라우저 명령줄에 넘기지만 다른 사용자 프로세스의 명령줄은
    관리자만 읽을 수 있다(프로세스 DACL). 관리자는 어차피 이 서버를 제어할 수 있다.
    """
    if sys.platform == "win32":
        webbrowser.open(url)
        return
    directory = _write_redirect_page(url)
    atexit.register(shutil.rmtree, directory, ignore_errors=True)
    webbrowser.open((directory / _REDIRECT_PAGE).as_uri())
    # 브라우저가 처음 뜨는 데 걸리는 시간을 넉넉히 둔다.
    timer = threading.Timer(
        _REDIRECT_PAGE_TTL, shutil.rmtree, (directory,), {"ignore_errors": True}
    )
    timer.daemon = True
    timer.start()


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
