"""로컬 서버 인증 (docs 4.1).

로컬 터미널을 여는 서버이므로 다른 웹사이트(CSRF, DNS rebinding)와 다른 호스트가
접근하지 못해야 한다.

- 실행할 때마다 임의 토큰을 만든다. `GET /_studio/bootstrap/<토큰>`이 세션 쿠키를 설정하고 `/`로
  보낸다(다른 출처에서 들어오면 303 대신 `/`로 이동하는 HTML). 쿠키 값은 토큰이 아니라 별도의 임의
  세션 ID다. 토큰은 서버가 도는 동안 여러 번 쓸 수 있다(다른 브라우저에서 다시 열기, 세션 만료 후
  재접속). 세션은 메모리에만 있어 서버를 재시작하면 모두 무효가 된다.
- 쿠키: `HttpOnly; SameSite=Strict; Path=/`. 이름에 포트를 넣어 여러 인스턴스가 섞이지 않게 한다.
- 모든 요청에서 `Host`가 루프백 host:port 허용 목록에 있어야 한다(DNS rebinding 차단).
  `Origin`이 있으면 허용 목록에 있어야 하고, WebSocket은 `Origin`이 반드시 있어야 한다.
  `Sec-Fetch-Site`가 있으면 `same-origin` 또는 `none`이어야 한다.
- 실패: HTTP는 401(세션 없음)/403(Host·Origin 위반) JSON. WebSocket은 세션이 없으면 수락 후
  4401로 닫고(브라우저가 종료 코드를 볼 수 있게), Host·Origin 위반은 수락하지 않고 닫는다(HTTP 403).

사용: 라우터에는 `Depends(auth.require_session)`, 마운트하는 ASGI 앱에는 `auth.protect(app)`.
"""

from __future__ import annotations

import re
import secrets
from collections import OrderedDict
from typing import Literal

from fastapi import APIRouter, Depends
from starlette.exceptions import WebSocketException
from starlette.requests import HTTPConnection
from starlette.responses import HTMLResponse, PlainTextResponse, RedirectResponse, Response
from starlette.types import ASGIApp, Receive, Scope, Send
from starlette.websockets import WebSocket

from ssd_studio.api.errors import error_response
from ssd_studio.errors import StudioError

DEV_SERVER_PORT = 5173
WS_CLOSE_UNAUTHENTICATED = 4401
WS_CLOSE_FORBIDDEN = 4403
BOOTSTRAP_PREFIX = "/_studio/bootstrap/"
_MAX_SESSIONS = 64
_CLI_LIST_PATHS = frozenset(
    f"/api/studio/{name}" for name in ("projects", "terminals", "environments")
)
_CLI_DISK_PATH = re.compile(r"/api/studio/environments/[^/]+/disks")

Failure = Literal["forbidden", "unauthenticated"]


class UnauthenticatedError(StudioError):
    code = "unauthenticated"
    status = 401


class ForbiddenError(StudioError):
    code = "forbidden"
    status = 403


_UNAUTHENTICATED_TEXT = "SSD Studio 세션이 없다. 앱을 다시 실행하거나 콘솔의 실행 링크로 다시 연다."
_FORBIDDEN_TEXT = "허용되지 않은 요청 출처다."
_HOP_PAGE = (
    "<!doctype html><meta charset='utf-8'><meta http-equiv='refresh' content='0;url=/'>"
    "<title>SSD Studio</title><a href='/'>SSD Studio 열기</a>"
)


class StudioAuth:
    def __init__(self, *, port: int, dev: bool = False, token: str | None = None) -> None:
        self.port = port
        self.dev = dev
        self._token = token or secrets.token_urlsafe(32)
        self._desktop_token: str | None = None
        self.cookie_name = f"ssd_studio_session_{port}"
        ports = [port, DEV_SERVER_PORT] if dev else [port]
        self.allowed_hosts = frozenset(
            f"{host}:{p}" for p in ports for host in ("127.0.0.1", "localhost")
        )
        self.allowed_origins = frozenset(f"http://{host}" for host in self.allowed_hosts)
        # 오래된 세션부터 버린다. 값은 쓰지 않는다.
        self._sessions: OrderedDict[str, None] = OrderedDict()
        self._cli_token: str | None = None

    @property
    def token(self) -> str:
        return self._token

    @property
    def bootstrap_path(self) -> str:
        return f"{BOOTSTRAP_PREFIX}{self._token}"

    def bootstrap_url(self, *, port: int | None = None) -> str:
        """브라우저로 열 주소. `--dev`에서는 Vite 포트를 넘겨 쿠키가 Vite origin에 생기게 한다."""
        return f"http://127.0.0.1:{port or self.port}{self.bootstrap_path}"

    def desktop_bootstrap_url(self) -> str:
        self._desktop_token = secrets.token_urlsafe(32)
        return f"http://127.0.0.1:{self.port}{BOOTSTRAP_PREFIX}{self._desktop_token}"

    # --- 검사 ---

    def verify(self, conn: HTTPConnection) -> Failure | None:
        if not self._trusted_origin(conn):
            return "forbidden"
        if "authorization" in conn.headers:
            return "forbidden"
        session = conn.cookies.get(self.cookie_name)
        if not session or session not in self._sessions:
            return "unauthenticated"
        return None

    def _trusted_origin(self, conn: HTTPConnection) -> bool:
        headers = conn.headers
        hosts = headers.getlist("host")
        if len(hosts) != 1 or hosts[0].lower() not in self.allowed_hosts:
            return False
        origins = headers.getlist("origin")
        if len(origins) > 1:
            return False
        if origins:
            if origins[0].lower() not in self.allowed_origins:
                return False
        elif conn.scope["type"] == "websocket":
            return False
        site = headers.get("sec-fetch-site")
        return site is None or site in ("same-origin", "none")

    async def require_session(self, conn: HTTPConnection) -> None:
        """FastAPI 의존성. HTTP 라우트와 WebSocket 라우트 모두에 건다."""
        if conn.scope["type"] == "http" and "authorization" in conn.headers:
            self._require_cli_read(conn)
            return
        failure = self.verify(conn)
        if failure is None:
            return
        if isinstance(conn, WebSocket):
            if failure == "unauthenticated":
                await conn.accept()
                raise WebSocketException(WS_CLOSE_UNAUTHENTICATED, "unauthenticated")
            raise WebSocketException(WS_CLOSE_FORBIDDEN, "forbidden")
        if failure == "forbidden":
            raise ForbiddenError(_FORBIDDEN_TEXT)
        raise UnauthenticatedError(_UNAUTHENTICATED_TEXT)

    def _require_cli_read(self, conn: HTTPConnection) -> None:
        path = conn.scope["path"]
        if not self._trusted_origin(conn):
            raise ForbiddenError(_FORBIDDEN_TEXT)
        if conn.scope["method"] != "GET" or (
            path not in _CLI_LIST_PATHS and not _CLI_DISK_PATH.fullmatch(path)
        ):
            raise ForbiddenError("이 경로에는 브라우저 사용자 세션이 필요하다.")
        headers = conn.headers.getlist("authorization")
        if (
            self._cli_token is None
            or len(headers) != 1
            or not secrets.compare_digest(headers[0].encode(), f"Bearer {self._cli_token}".encode())
        ):
            raise UnauthenticatedError("유효한 sds 조회 토큰이 필요하다.")

    def cli_router(self) -> APIRouter:
        router = APIRouter(dependencies=[Depends(self.require_session)])

        @router.get("/cli-token")
        async def status() -> dict[str, bool | int]:
            return {"active": self._cli_token is not None, "port": self.port}

        @router.post("/cli-token")
        async def issue() -> dict[str, str | int]:
            self._cli_token = secrets.token_urlsafe(32)
            return {"token": self._cli_token, "port": self.port}

        @router.delete("/cli-token", status_code=204)
        async def revoke() -> Response:
            self._cli_token = None
            return Response(status_code=204)

        return router

    def protect(self, app: ASGIApp) -> ASGIApp:
        """마운트할 ASGI 앱(정적 파일, 에이전트 허브)에 같은 검사를 씌운다."""

        async def guarded(scope: Scope, receive: Receive, send: Send) -> None:
            if scope["type"] not in ("http", "websocket"):
                await app(scope, receive, send)
                return
            failure = self.verify(HTTPConnection(scope))
            if failure is None:
                await app(scope, receive, send)
                return
            if scope["type"] == "websocket":
                websocket = WebSocket(scope, receive, send)
                if failure == "unauthenticated":
                    await websocket.accept()
                    await websocket.close(WS_CLOSE_UNAUTHENTICATED, "unauthenticated")
                else:
                    await websocket.close(WS_CLOSE_FORBIDDEN, "forbidden")
                return
            response = _failure_response(failure, scope)
            await response(scope, receive, send)

        return guarded

    # --- 부트스트랩 ---

    def router(self) -> APIRouter:
        router = APIRouter()

        @router.get(BOOTSTRAP_PREFIX + "{token}", include_in_schema=False)
        async def bootstrap(token: str, conn: HTTPConnection) -> Response:
            hosts = conn.headers.getlist("host")
            if (
                len(hosts) != 1
                or hosts[0].lower() not in self.allowed_hosts
                or "authorization" in conn.headers
            ):
                return PlainTextResponse(_FORBIDDEN_TEXT, status_code=403)
            if self._desktop_token and secrets.compare_digest(
                token.encode(), self._desktop_token.encode()
            ):
                self._desktop_token = None
            elif not secrets.compare_digest(token.encode(), self._token.encode()):
                return PlainTextResponse(
                    "유효하지 않은 실행 링크다. 앱을 다시 실행하거나 콘솔의 실행 링크를 연다.",
                    status_code=401,
                )
            site = conn.headers.get("sec-fetch-site")
            if site is None or site in ("same-origin", "none"):
                response: Response = RedirectResponse("/", status_code=303)
            else:
                # 다른 출처(POSIX의 임시 file:// 이동 페이지 등)에서 들어오면 리다이렉트 체인 전체가
                # cross-site로 남아 `/`에 Strict 쿠키가 실리지 않고 Sec-Fetch-Site 검사에도 걸린다.
                # 이 문서가 직접 `/`로 이동시키면 같은 출처 탐색이 된다.
                response = HTMLResponse(
                    _HOP_PAGE,
                    headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
                )
            response.set_cookie(
                self.cookie_name,
                self._new_session(),
                path="/",
                httponly=True,
                samesite="strict",
            )
            return response

        return router

    def _new_session(self) -> str:
        session = secrets.token_urlsafe(32)
        self._sessions[session] = None
        while len(self._sessions) > _MAX_SESSIONS:
            self._sessions.popitem(last=False)
        return session


def _failure_response(failure: Failure, scope: Scope) -> Response:
    status = 401 if failure == "unauthenticated" else 403
    text = _UNAUTHENTICATED_TEXT if status == 401 else _FORBIDDEN_TEXT
    path: str = scope.get("path", "")
    if path.startswith(("/api/", "/agent/", "/dev-agent/")):
        return error_response(status, failure, text)
    return PlainTextResponse(text, status_code=status)
