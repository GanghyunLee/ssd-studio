"""앱 팩토리. 라우터 조립, 인증, 보안 헤더, 프론트엔드 정적 파일."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI
from starlette.datastructures import MutableHeaders
from starlette.exceptions import HTTPException
from starlette.responses import FileResponse, HTMLResponse, Response
from starlette.staticfiles import StaticFiles
from starlette.types import ASGIApp, Message, Receive, Scope, Send
from starlette.websockets import WebSocket

from ssd_studio import __version__
from ssd_studio.api.auth import StudioAuth
from ssd_studio.api.errors import error_response, install_error_handlers
from ssd_studio.api.studio import create_studio_router
from ssd_studio.api.terminals import create_terminal_router
from ssd_studio.api.updates import create_update_router
from ssd_studio.services import StudioServices
from ssd_studio.update_launcher import UpdateLauncher

API_PREFIX = "/api/studio"
# xterm.js는 인라인 스타일을 쓴다. connect-src 'self'는 같은 origin의 ws:도 허용한다.
CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; font-src 'self' data:; connect-src 'self'; object-src 'none'; "
    "frame-src 'none'; "
    "frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
)


def create_app(
    services: StudioServices,
    *,
    auth: StudioAuth,
    frontend_dist: Path | None,
    dev: bool = False,
    update_token: str | None = None,
    updates: UpdateLauncher | None = None,
    stop_server: Callable[[], None] | None = None,
    extra_setup: Callable[[FastAPI], None] | None = None,
) -> FastAPI:
    """`services`의 수명은 앱 lifespan이 맡는다(종료 시 `aclose`).

    `extra_setup`: 라우터 조립 뒤에 호출된다. 에이전트 허브가 여기서
    `/agent`와 `/dev-agent`의 Workspace·Provider별 앱, `/api/studio/agent/providers`,
    `/api/studio/agent/local-llms`를 붙인다.
    """

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        try:
            # 첫 요청이 탐지(wsl.exe 등)를 기다리지 않게 미리 한다.
            await asyncio.to_thread(services.environments.detect)
            yield
        finally:
            await services.aclose()

    app = FastAPI(
        title="SSD Studio",
        version=__version__,
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.services = services
    app.state.auth = auth
    install_error_handlers(app)
    app.add_middleware(_SecurityHeaders)

    guard = [Depends(auth.require_session)]
    app.include_router(auth.router())
    app.include_router(auth.cli_router(), prefix=API_PREFIX)
    app.include_router(create_studio_router(services), prefix=API_PREFIX, dependencies=guard)

    def work_active() -> bool:
        return any(terminal.status == "running" for terminal in services.terminals.list()) or any(
            hub is not None and hub.has_active_work
            for hub in (
                getattr(app.state, key, None)
                for key in ("dev_hub", "agent_hub", "excel_hub", "db_hub")
            )
        )

    app.include_router(
        create_update_router(
            services.data_dir,
            update_token,
            start_update=updates.start if updates else None,
            stop_server=stop_server,
            work_active=work_active,
        ),
        prefix=API_PREFIX,
        dependencies=guard,
    )
    app.include_router(
        create_terminal_router(services.terminals, services.disks, services.vms.check_host_disks),
        prefix=API_PREFIX,
        dependencies=guard,
    )

    # ---- 에이전트 허브 마운트 지점 ----
    # 라우터는 prefix=API_PREFIX, dependencies=[Depends(app.state.auth.require_session)]로,
    # 마운트하는 ASGI 앱은 app.state.auth.protect(sub_app)로 감싸서 붙인다.
    if extra_setup is not None:
        extra_setup(app)
    if updates is not None:
        close_services = app.router.lifespan_context

        @asynccontextmanager
        async def update_lifespan(current: FastAPI) -> AsyncIterator[None]:
            async with close_services(current):
                yield
            updates.services_stopped = True

        app.router.lifespan_context = update_lifespan

    # "/" 마운트는 모든 경로에 완전 일치해 라우트의 405(메서드 불일치) 판정을 가로챈다.
    # 어떤 라우트에도 맞지 않을 때만 불리는 기본 앱으로 둔다.
    frontend = _http_only(_frontend_app(frontend_dist, dev=dev))
    app.router.default = auth.protect(frontend)
    return app


class _SecurityHeaders:
    """모든 HTTP 응답에 보안 헤더를 붙인다. 로컬 앱이라 캐시도 끈다."""

    def __init__(self, app: ASGIApp) -> None:
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers["Content-Security-Policy"] = CSP
                headers["X-Content-Type-Options"] = "nosniff"
                headers["Referrer-Policy"] = "no-referrer"
                headers["X-Frame-Options"] = "DENY"
                headers["Cache-Control"] = "no-store"
            await send(message)

        await self._app(scope, receive, send_with_headers)


class _SpaStaticFiles(StaticFiles):
    """확장자 없는 경로가 없으면 index.html을 돌려준다(클라이언트 라우팅)."""

    async def get_response(self, path: str, scope: Scope) -> Response:
        try:
            return await super().get_response(path, scope)
        except HTTPException as exc:
            last = Path(path).name
            if exc.status_code != 404 or "." in last or scope["method"] not in ("GET", "HEAD"):
                raise
            assert self.directory is not None
            return FileResponse(Path(self.directory) / "index.html")


def _http_only(app: ASGIApp) -> ASGIApp:
    """라우트가 없는 API 경로는 JSON 404, WebSocket은 닫는다. 나머지만 정적 파일로 보낸다."""

    async def wrapped(scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "websocket":
            await WebSocket(scope, receive, send).close(code=1008)
            return
        path: str = scope.get("path", "")
        if path.startswith(("/api/", "/agent/", "/dev-agent/")):
            response = error_response(404, "not_found", f"없는 경로: {path}")
            await response(scope, receive, send)
            return
        await app(scope, receive, send)

    return wrapped


def _frontend_app(dist: Path | None, *, dev: bool) -> ASGIApp:
    if dist is not None and (dist / "index.html").is_file():
        return _SpaStaticFiles(directory=dist, html=True)
    hint = (
        "개발 모드: Vite 개발 서버(<code>npm --prefix frontend run dev</code>)의 "
        "http://127.0.0.1:5173 으로 접속한다."
        if dev
        else "<code>npm --prefix frontend install</code> 후 "
        "<code>npm --prefix frontend run build</code>로 빌드하고 서버를 다시 실행한다."
    )
    page = HTMLResponse(
        "<!doctype html><meta charset='utf-8'><title>SSD Studio</title>"
        f"<h1>SSD Studio</h1><p>프론트엔드 빌드(frontend/dist)가 없다.</p><p>{hint}</p>"
        "<p>API는 /api/studio 에서 동작 중이다.</p>"
    )

    async def missing(scope: Scope, receive: Receive, send: Send) -> None:
        await page(scope, receive, send)

    return missing
