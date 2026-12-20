"""서비스 계층 오류. API 계층이 `{error: {code, message}}`와 HTTP 상태로 변환한다."""

from __future__ import annotations


class StudioError(Exception):
    code = "error"
    status = 400

    def __init__(self, message: str, *, code: str | None = None) -> None:
        super().__init__(message)
        self.message = message
        if code is not None:
            self.code = code


class NotFoundError(StudioError):
    code = "not_found"
    status = 404


class ConflictError(StudioError):
    code = "conflict"
    status = 409


class InvalidRequestError(StudioError):
    code = "invalid_request"
    status = 422


class UnavailableError(StudioError):
    """실행 환경을 쓸 수 없음(실행 파일 없음, 연결 실패 등)."""

    code = "unavailable"
    status = 503


class UnsupportedError(StudioError):
    """이 서버 OS에서는 지원하지 않는 기능(예: Windows 폴더 선택 창)."""

    code = "unsupported"
    status = 501
