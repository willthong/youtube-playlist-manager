"""Structured JSON errors shared by every REST API blueprint.

Failures render as ``{"error": <code>, "message": <human text>, "details":
<optional>}`` so the UI can react to a code instead of scraping HTML. The
mapping from a ``googleapiclient`` ``HttpError`` to a 502 payload lives in
:func:`youtube_failure`, and :func:`youtube_call` is the single wrapper every
YouTube-touching route uses.

There is deliberately no retry queue in v1. A failed mutation is not written
locally; the next successful sync reconciles the UI back to YouTube truth.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from http import HTTPStatus
from typing import Any

from flask import Flask, jsonify
from google.auth.exceptions import GoogleAuthError
from googleapiclient.errors import HttpError
from httplib2.error import HttpLib2Error

#: Stable machine-readable error codes.
UNAUTHORIZED = "unauthorized"
NOT_FOUND = "not_found"
INVALID_REQUEST = "invalid_request"
YOUTUBE_ERROR = "youtube_error"

#: Failures that mean "YouTube could not complete the call".
YOUTUBE_EXCEPTIONS = (HttpError, GoogleAuthError, HttpLib2Error, OSError)

#: YouTube reasons that mean the account's daily API quota is exhausted.
QUOTA_REASONS = frozenset({"quotaExceeded", "dailyLimitExceeded"})
_QUOTA_REASONS_LOWER = frozenset(reason.lower() for reason in QUOTA_REASONS)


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


def youtube_call[T](call: Callable[[], T]) -> T:
    """Run a YouTube call, translating upstream failures into structured errors.

    Routes should wrap every ``googleapiclient`` call in this helper so quota,
    auth and transport failures never leak as an HTML 500 or a raw traceback.
    """
    try:
        return call()
    except APIError:
        raise
    except YOUTUBE_EXCEPTIONS as exc:
        raise youtube_failure(exc) from exc


def youtube_failure(exc: BaseException) -> APIError:
    """Map an upstream YouTube failure to a 502 ``youtube_error`` payload."""
    details = youtube_error_details(exc)
    if isinstance(exc, HttpError):
        parsed = _parse_http_error(exc)
        upstream_message = parsed["message"] or exc.reason or "YouTube returned an error"
        if parsed["quota"]:
            message = (
                f"YouTube quota exceeded: {upstream_message}. "
                "The API quota is exhausted; no changes were saved. "
                "Wait for the daily quota to reset or raise the quota in Google Cloud."
            )
        else:
            message = f"YouTube rejected the request: {upstream_message}"
    elif isinstance(exc, GoogleAuthError):
        message = f"YouTube authentication failed: {exc}"
    else:
        message = f"YouTube request failed: {exc}"
    return APIError(HTTPStatus.BAD_GATEWAY, YOUTUBE_ERROR, message, details)


def youtube_error_details(exc: BaseException) -> dict[str, Any]:
    """Extract the useful bits of an upstream error for the ``details`` field."""
    if isinstance(exc, HttpError):
        parsed = _parse_http_error(exc)
        reason = parsed["message"] or exc.reason or "YouTube returned an error"
        details: dict[str, Any] = {"status": exc.status_code, "reason": reason}
        if parsed["youtube_status"]:
            details["youtube_status"] = parsed["youtube_status"]
        if parsed["reasons"]:
            details["detail"] = parsed["reasons"]
        elif exc.error_details and not parsed["body"]:
            details["detail"] = exc.error_details
        if parsed["quota"]:
            details["quota"] = True
        if parsed["body"]:
            details["body"] = parsed["body"]
        return details
    return {"type": type(exc).__name__, "message": str(exc)}


def _parse_http_error(exc: HttpError) -> dict[str, Any]:
    """Read YouTube's JSON error body without trusting its shape."""
    parsed: dict[str, Any] = {
        "message": None,
        "youtube_status": None,
        "reasons": [],
        "quota": False,
        "body": None,
    }
    raw = _decode_content(exc)
    if raw is None:
        return parsed

    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        parsed["body"] = raw.strip() or None
        return parsed

    error = data.get("error") if isinstance(data, dict) else None
    if not isinstance(error, dict):
        parsed["body"] = raw.strip() or None
        return parsed

    message = error.get("message")
    if isinstance(message, str):
        parsed["message"] = message.strip() or None
    status = error.get("status")
    if isinstance(status, str):
        parsed["youtube_status"] = status.strip() or None

    errors = error.get("errors")
    if isinstance(errors, list):
        for item in errors:
            if not isinstance(item, dict):
                continue
            reason = item.get("reason")
            error_message = item.get("message")
            parsed["reasons"].append(
                {
                    "reason": reason if isinstance(reason, str) else None,
                    "message": error_message if isinstance(error_message, str) else None,
                }
            )

    if parsed["message"] is None:
        parsed["message"] = next(
            (item["message"] for item in parsed["reasons"] if item["message"]),
            None,
        )

    parsed["quota"] = _is_quota(parsed)
    return parsed


def _decode_content(exc: HttpError) -> str | None:
    try:
        return exc.content.decode("utf-8")
    except AttributeError, UnicodeDecodeError:
        return None


def _is_quota(parsed: dict[str, Any]) -> bool:
    if parsed["youtube_status"] == "RESOURCE_EXHAUSTED":
        return True
    return any(
        isinstance(item["reason"], str) and item["reason"].lower() in _QUOTA_REASONS_LOWER
        for item in parsed["reasons"]
    )


def register_error_handlers(app: Flask) -> None:
    """Render :class:`APIError` as JSON instead of Flask's HTML error page."""

    def handle(error: APIError) -> tuple[Any, int]:
        return jsonify(error.payload()), error.status

    app.register_error_handler(APIError, handle)
