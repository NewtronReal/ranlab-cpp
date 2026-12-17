"""API errors as RFC 9457 "problem details".

Every error response has the media type ``application/problem+json`` and a body
like ``{"type": "about:blank", "title": "Conflict", "status": 409, "detail": "..."}``.
Clients branch on ``status`` (and on ``problems`` for validation errors), humans
read ``detail``. One shape for every error makes clients simple.
"""

from __future__ import annotations

from http import HTTPStatus
from typing import Any


class ApiError(Exception):
    status: int = 500
    headers: dict[str, str] | None = None

    def __init__(self, detail: str, **extra: Any) -> None:
        super().__init__(detail)
        self.detail = detail
        self.extra = extra

    def body(self) -> dict[str, Any]:
        return {
            "type": "about:blank",
            "title": HTTPStatus(self.status).phrase,
            "status": self.status,
            "detail": self.detail,
            **self.extra,
        }


class BadRequest(ApiError):
    status = 400


class NotFound(ApiError):
    status = 404


class Conflict(ApiError):
    status = 409


class PayloadTooLarge(ApiError):
    status = 413


class UnsupportedMediaType(ApiError):
    status = 415


class Invalid(ApiError):
    """The request was well-formed but the lab is invalid; ``problems`` lists why."""

    status = 422


class Upstream(ApiError):
    """Docker or netd refused an operation."""

    status = 502


class TooManyRequests(ApiError):
    status = 429

    def __init__(self, detail: str, retry_after: int | None = None, **extra: Any) -> None:
        super().__init__(detail, **extra)
        if retry_after is not None:
            self.headers = {"Retry-After": str(retry_after)}


class GatewayTimeout(ApiError):
    """A node didn't answer in time."""

    status = 504


class Unavailable(ApiError):
    """Docker or netd can't be reached."""

    status = 503
