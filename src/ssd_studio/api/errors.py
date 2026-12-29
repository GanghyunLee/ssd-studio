"""오류 응답 형식 `{error: {code, message}}` (docs 4.2)."""

from __future__ import annotations

import logging
from contextlib import suppress

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException
from starlette.requests import HTTPConnection
from starlette.websockets import WebSocket, WebSocketDisconnect

from ssd_studio.errors import StudioError

_LOG = logging.getLogger(__name__)
_HTTP_CODES = {404: "not_found", 405: "method_not_allowed", 401: "unauthenticated"}


def error_response(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse({"error": {"code": code, "message": message}}, status_code=status)


def install_studio_error_handler(app: FastAPI) -> None:
    async def studio_error(conn: HTTPConnection, exc: Exception) -> JSONResponse | None:
        assert isinstance(exc, StudioError)
        if isinstance(conn, WebSocket):
            # 웹소켓에는 HTTP 응답을 보낼 수 없다. 4000 + HTTP 상태로 닫는다(예: 4404).
            with suppress(RuntimeError, WebSocketDisconnect, OSError):
                await conn.close(code=4000 + exc.status, reason=exc.code)
            return None
        return error_response(exc.status, exc.code, exc.message)

    app.add_exception_handler(StudioError, studio_error)  # type: ignore[arg-type]


def install_error_handlers(app: FastAPI) -> None:
    async def validation_error(request: Request, exc: Exception) -> JSONResponse:
        assert isinstance(exc, RequestValidationError)
        parts = []
        for error in exc.errors()[:5]:
            location = ".".join(str(p) for p in error.get("loc", ()) if p != "body")
            parts.append(f"{location}: {error.get('msg', '')}" if location else error.get("msg"))
        return error_response(422, "invalid_request", "; ".join(str(p) for p in parts))

    async def http_error(request: Request, exc: Exception) -> JSONResponse:
        assert isinstance(exc, HTTPException)
        code = _HTTP_CODES.get(exc.status_code, "http_error")
        return error_response(exc.status_code, code, str(exc.detail))

    async def unexpected_error(request: Request, exc: Exception) -> JSONResponse:
        _LOG.error("처리하지 못한 오류: %s %s", request.method, request.url.path, exc_info=exc)
        return error_response(500, "internal", "서버 내부 오류")

    install_studio_error_handler(app)
    app.add_exception_handler(RequestValidationError, validation_error)
    app.add_exception_handler(HTTPException, http_error)
    app.add_exception_handler(Exception, unexpected_error)
