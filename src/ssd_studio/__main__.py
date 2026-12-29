"""SSD Studio 실행 진입점. Windows 배포본은 기본으로 내장 창을 연다.

127.0.0.1에만 바인딩한다. 다른 호스트에 여는 옵션은 두지 않는다(로컬 터미널을 노출하므로).
"""

from __future__ import annotations

import argparse
import asyncio
import atexit
import html
import logging
import ntpath
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import webbrowser
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from functools import partial
from pathlib import Path
from typing import Any

import uvicorn
from uvicorn.config import LOGGING_CONFIG

from ssd_studio import __version__, taskbar
from ssd_studio.agent.mount import install_agent
from ssd_studio.api.auth import DEV_SERVER_PORT, StudioAuth
from ssd_studio.api.updates import GITHUB_TOKEN_ENV
from ssd_studio.app import create_app
from ssd_studio.desktop import DesktopUnavailable, console_shutdown, notify, show_window
from ssd_studio.errors import StudioError
from ssd_studio.services import create_services
from ssd_studio.services.paths import make_private_dir, resolve_data_dir
from ssd_studio.update_launcher import TRIAL_ENV, Trial, UpdateLauncher, select_executable

HOST = "127.0.0.1"
DEFAULT_PORT = 8765
FRONTEND_DIST_ENV = "SSD_STUDIO_FRONTEND_DIST"
_REDIRECT_PAGE = "open.html"
_REDIRECT_PAGE_TTL = 120.0
_UPDATE_DESKTOP_STARTUP_TIMEOUT_MS = 20_000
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
    # httpx2 logs complete URLs at INFO, including GitHub's temporary asset credentials.
    logging.getLogger("httpx2").setLevel(logging.WARNING)
    if sys.platform != "win32" or not getattr(sys, "frozen", False):
        return _run_mode(args, desktop, None)

    if desktop:
        taskbar.set_process_id()
    args.data_dir = resolve_data_dir(args.data_dir).resolve()
    options = [
        f"--{mode}"
        for mode in ("desktop", "browser", "no-browser", "dev")
        if getattr(args, mode.replace("-", "_"))
    ]
    if args.port is not None:
        options.extend(("--port", str(args.port)))
    trial_dir = os.environ.pop(TRIAL_ENV, None)
    trial = Trial(Path(trial_dir)) if trial_dir else None
    updates = UpdateLauncher(args.data_dir, options, trial)
    try:
        with updates.launch() as target:
            if target is not None:
                executable = select_executable(target, updates.options)
                return subprocess.call([str(executable), *updates.options])
            code = _run_mode(args, desktop, updates)
            updates.finish(code)
            return code
    except (OSError, StudioError) as exc:
        if trial is not None:
            trial.fail("새 버전의 업데이트 상태나 시작 잠금을 열지 못했습니다.")
        else:
            notify(str(exc))
        return 1


def _run_mode(args: argparse.Namespace, desktop: bool, updates: UpdateLauncher | None) -> int:
    trial = updates.trial if updates else None
    if not desktop and trial is None:
        return _run(args, log_path=None, desktop=False, updates=updates)
    log_path = None
    try:
        with _desktop_log(args.data_dir) as log_path:
            try:
                return _run(args, log_path=log_path, desktop=desktop, updates=updates)
            except (OSError, ServerStartupError) as exc:
                _LOG.exception("SSD Studio 시작 실패")
                reason = str(exc)
            except Exception:
                _LOG.exception("SSD Studio 시작 실패")
                reason = "SSD Studio를 초기화하지 못했다."
    except OSError:
        _LOG.exception("SSD Studio 로그 파일을 열지 못했다")
        reason = "로그 파일을 열지 못했다."
    if trial is not None:
        trial.fail(reason)
    else:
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


def _run(
    args: argparse.Namespace,
    *,
    log_path: Path | None,
    desktop: bool,
    updates: UpdateLauncher | None,
) -> int:
    # GitHub 토큰은 요청을 보내는 앱만 보관한다. 하위 셸·Provider에는 상속하지 않는다.
    update_token = os.environ.pop(GITHUB_TOKEN_ENV, None) or None
    try:
        sock = _bind(args.port)
    except OSError as exc:
        if log_path is None:
            raise SystemExit(str(exc)) from exc
        raise
    with sock:
        return _run_bound(
            args,
            sock,
            log_path=log_path,
            update_token=update_token,
            desktop=desktop,
            updates=updates,
        )


def _run_bound(
    args: argparse.Namespace,
    sock: socket.socket,
    *,
    log_path: Path | None,
    update_token: str | None,
    desktop: bool,
    updates: UpdateLauncher | None,
) -> int:
    port = sock.getsockname()[1]
    auth = StudioAuth(port=port, dev=args.dev)
    services = create_services(args.data_dir)
    frontend = _frontend_dist()
    trial = updates.trial if updates else None
    if trial is not None and not args.dev and not (frontend / "index.html").is_file():
        raise ServerStartupError("새 버전에서 Studio 화면 파일을 찾을 수 없습니다.")

    def stop_server() -> None:
        server.should_exit = True

    app = create_app(
        services,
        auth=auth,
        frontend_dist=frontend,
        dev=args.dev,
        update_token=update_token,
        updates=updates,
        stop_server=stop_server,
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
        access_log=log_path is None and updates is None,
        log_config=None if log_path else LOGGING_CONFIG,
        timeout_graceful_shutdown=5,
    )
    server = (
        _ReadyServer(config, trial.ready)
        if trial is not None and not desktop
        else uvicorn.Server(config)
    )
    print(f"SSD Studio {__version__}  데이터: {services.data_dir}", flush=True)
    if desktop and log_path is not None:
        profile = services.data_dir / "webview2"
        desktop_url = auth.desktop_bootstrap_url()
        _LOG.info("SSD Studio v%s 실행 파일 %s", __version__, sys.executable)
        _LOG.info("내장 창 모드 http://%s:%d, 로그: %s", HOST, port, log_path)
        return _serve_desktop(
            server,
            sock,
            desktop_url,
            url,
            profile,
            log_path,
            trial=trial,
            renew_url=auth.desktop_bootstrap_url,
            relaunch=updates.desktop_command() if updates else None,
        )
    if args.dev:
        print(
            f"개발 모드: API 서버 http://{HOST}:{port} . Vite가 /api, /agent, /dev-agent, "
            "/db-agent, /excel-agent, /_studio를 "
            "이 주소로 프록시해야 한다(WebSocket 포함).",
            flush=True,
        )
    open_url = _redirect_page_url(url, expire=False) if updates is not None else url
    print(f"열기: {open_url}", flush=True)
    if getattr(sys, "frozen", False):
        print("이 창을 닫거나 Ctrl+C를 누르면 SSD Studio가 종료된다.", flush=True)
    if not args.no_browser:
        opened = webbrowser.open(open_url) if updates is not None else _open_browser(url)
        if trial is not None and not opened:
            raise ServerStartupError("기본 브라우저에서 새 버전을 열지 못했습니다.")
    # Windows launchers can pass on the Ctrl+C ignore flag even before the first PTY opens.
    with console_shutdown(stop_server):
        _serve(server, sock)
    return 0


class _ReadyServer(uvicorn.Server):
    def __init__(self, config: uvicorn.Config, ready: Callable[[], None]) -> None:
        super().__init__(config)
        self._ready = ready

    async def startup(self, sockets: list[socket.socket] | None = None) -> None:
        await super().startup(sockets)
        if self.started:
            self._ready()


if sys.platform == "win32":

    class _CodexSubprocess:
        # openai-codex 0.179.0 starts a synchronous stdio server and probes its schema
        # via run(). Neither CodexConfig nor the asyncio loop controls those calls.
        def __init__(self) -> None:
            self.Popen = partial(subprocess.Popen, creationflags=subprocess.CREATE_NO_WINDOW)
            self.run = partial(subprocess.run, creationflags=subprocess.CREATE_NO_WINDOW)

        def __getattr__(self, name: str) -> Any:
            return getattr(subprocess, name)

    @contextmanager
    def _codex_without_console() -> Iterator[None]:
        from openai_codex import _runtime_requirements, client

        # Change only the SDK modules' local imports, never the shared subprocess module.
        sdk = (client.__dict__, _runtime_requirements.__dict__)
        previous = [module["subprocess"] for module in sdk]
        try:
            for module in sdk:
                module["subprocess"] = _CodexSubprocess()
            yield
        finally:
            for module, original in zip(sdk, previous, strict=True):
                module["subprocess"] = original

    class _StudioProactorEventLoop(asyncio.ProactorEventLoop):
        async def subprocess_exec(
            self,
            protocol_factory: Callable[[], asyncio.SubprocessProtocol],
            program: str | bytes,
            *args: str | bytes,
            creationflags: int = 0,
            **kwargs: Any,
        ) -> tuple[asyncio.SubprocessTransport, asyncio.SubprocessProtocol]:
            # Agent Loom probes and the Claude SDK both use this pipe-based launch path.
            console_flags = subprocess.CREATE_NEW_CONSOLE | subprocess.DETACHED_PROCESS
            if (
                ntpath.basename(os.fsdecode(program)).casefold() in {"claude", "claude.exe"}
                and kwargs.get("stdout") == asyncio.subprocess.PIPE
                and not creationflags & console_flags
            ):
                creationflags |= subprocess.CREATE_NO_WINDOW
            return await super().subprocess_exec(
                protocol_factory, program, *args, creationflags=creationflags, **kwargs
            )


def _serve(server: uvicorn.Server, sock: socket.socket) -> None:
    if sys.platform == "win32":
        # 서브프로세스(asyncio)와 ConPTY에는 Proactor 루프가 필요하다.
        with _codex_without_console():
            asyncio.run(server.serve(sockets=[sock]), loop_factory=_StudioProactorEventLoop)
    else:
        asyncio.run(server.serve(sockets=[sock]))


def _serve_desktop(
    server: uvicorn.Server,
    sock: socket.socket,
    desktop_url: str,
    browser_url: str,
    profile: Path,
    log_path: Path,
    *,
    trial: Trial | None = None,
    renew_url: Callable[[], str] | None = None,
    relaunch: list[str] | None = None,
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
            # The update worker in the previously installed version owns the trial deadline.
            show_window(
                desktop_url,
                profile,
                stop,
                lambda: not worker.is_alive(),
                server_stopping=lambda: server.should_exit or not worker.is_alive(),
                renew_url=renew_url,
                on_ready=trial.ready if trial else None,
                startup_timeout_ms=_UPDATE_DESKTOP_STARTUP_TIMEOUT_MS if trial else None,
                relaunch=relaunch,
            )
        except DesktopUnavailable as exc:
            _LOG.warning("내장 창을 열 수 없다: %s", exc)
            if trial is not None:
                trial.fail(str(exc))
                return 1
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
            if sys.stderr is None:
                if worker.is_alive():
                    notify(
                        "기본 브라우저에서 SSD Studio를 실행 중입니다.\n\n"
                        "이 대화 상자에서 확인을 누르면 SSD Studio가 종료됩니다.",
                        information=True,
                    )
            else:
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
    """배포본과 POSIX에서는 브라우저에 부트스트랩 토큰 대신 임시 파일 경로를 넘긴다."""
    if sys.platform == "win32" and not getattr(sys, "frozen", False):
        return webbrowser.open(url)
    return webbrowser.open(_redirect_page_url(url))


def _redirect_page_url(url: str, *, expire: bool = True) -> str:
    directory = _write_redirect_page(url)
    atexit.register(shutil.rmtree, directory, ignore_errors=True)
    if expire:
        timer = threading.Timer(
            _REDIRECT_PAGE_TTL, shutil.rmtree, (directory,), {"ignore_errors": True}
        )
        timer.daemon = True
        timer.start()
    return (directory / _REDIRECT_PAGE).as_uri()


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
    bundle = getattr(sys, "_MEIPASS", None)
    if getattr(sys, "frozen", False) and bundle:
        # PyInstaller 실행 파일: packaging/ssd-studio.spec이 frontend/dist를 번들에 넣는다.
        return Path(bundle) / "frontend" / "dist"
    override = os.environ.get(FRONTEND_DIST_ENV)
    if override:
        return Path(override)
    # src/ssd_studio/__main__.py → 저장소 루트/frontend/dist
    return Path(__file__).resolve().parents[2] / "frontend" / "dist"


if __name__ == "__main__":
    raise SystemExit(main())
