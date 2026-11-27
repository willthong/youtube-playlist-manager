"""Structured JSON errors shared by every REST API blueprint.

Failures render as ``{"error": <code>, "message": <human text>, "details":
<optional>}`` so the UI can react to a code instead of scraping HTML. The
mapping from a ``googleapiclient`` ``HttpError`` to a 502 payload lives in
:func:`youtube_failure` so every endpoint (and the sync endpoint in issue #13)
reports upstream trouble the same way.
"""

from __future__ import annotations

from http import HTTPStatus
from typing import Any

from flask import Flask, jsonify
from googleapiclient.errors import HttpError

#: Stable machine-readable error codes.
UNAUTHORIZED = "unauthorized"
NOT_FOUND = "not_found"
INVALID_REQUEST = "invalid_request"
YOUTUBE_ERROR = "youtube_error"


class APIError(Exception):
    """An API failure that renders as a structured JSON body."""

    def __init__(
        self,
        status: int,
        error: str,
        message: str,
        details: Any | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.error = error
        self.message = message
        self.details = details

    def payload(self) -> dict[str, Any]:
        """Return the JSON-serialisable error body."""
        body: dict[str, Any] = {"error": self.error, "message": self.message}
        if self.details is not None:
            body["details"] = self.details
        return body


def unauthorized(message: str = "No YouTube account connected; visit /auth/login") -> APIError:
    """Build a 401 for API routes that need a stored refresh token."""
    return APIError(HTTPStatus.UNAUTHORIZED, UNAUTHORIZED, message)


def not_found(message: str) -> APIError:
    """Build a 404 for a resource the local database does not track."""
    return APIError(HTTPStatus.NOT_FOUND, NOT_FOUND, message)


def invalid_request(message: str) -> APIError:
    """Build a 422 for a request that passed schema validation but is unusable."""
    return APIError(HTTPStatus.UNPROCESSABLE_ENTITY, INVALID_REQUEST, message)


def youtube_failure(exc: BaseException) -> APIError:
    """Map an upstream YouTube failure to a 502 ``youtube_error`` payload."""
    if isinstance(exc, HttpError) and exc.reason:
        message = f"YouTube rejected the request: {exc.reason}"
    else:
        message = f"YouTube request failed: {exc}"
    return APIError(HTTPStatus.BAD_GATEWAY, YOUTUBE_ERROR, message, youtube_error_details(exc))


def youtube_error_details(exc: BaseException) -> dict[str, Any]:
    """Extract the useful bits of an upstream error for the ``details`` field."""
    if isinstance(exc, HttpError):
        details: dict[str, Any] = {"status": exc.status_code, "reason": exc.reason}
        if exc.error_details:
            details["detail"] = exc.error_details
        return details
    return {"type": type(exc).__name__, "message": str(exc)}


def register_error_handlers(app: Flask) -> None:
    """Render :class:`APIError` as JSON instead of Flask's HTML error page."""

    def handle(error: APIError) -> tuple[Any, int]:
        return jsonify(error.payload()), error.status

    app.register_error_handler(APIError, handle)
