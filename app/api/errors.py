"""Structured JSON errors shared by every REST API blueprint.

Failures render as ``{"error": <code>, "message": <human text>, "details":
<optional>}`` so the UI can react to a code instead of scraping HTML. The
mapping from a ``googleapiclient`` ``HttpError`` to a 502 payload lives in
:func:`youtube_failure`, and :func:`youtube_call` is the single wrapper every
YouTube-touching route uses.

:func:`youtube_call` also owns auth recovery: a definitive ``invalid_grant``
clears the dead refresh token and raises a 401 ``reauth_required``, while a
token rejected immediately after consent becomes a 502 configuration error and
is kept. Recovery logs only the request path and the token's ``updated_at``
fingerprint, never the token itself.

There is deliberately no retry queue in v1: a failed mutation is not written
locally, and the failed action is never replayed automatically; the next
successful sync reconciles the UI back to YouTube truth.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Mapping
from http import HTTPStatus
from typing import Any

from flask import Flask, has_request_context, jsonify, request
from google.auth.exceptions import GoogleAuthError, RefreshError
from googleapiclient.errors import HttpError
from httplib2.error import HttpLib2Error

logger = logging.getLogger(__name__)

#: Stable machine-readable error codes.
UNAUTHORIZED = "unauthorized"
REAUTH_REQUIRED = "reauth_required"
NOT_FOUND = "not_found"
INVALID_REQUEST = "invalid_request"
YOUTUBE_ERROR = "youtube_error"

#: Browser route that starts Google consent; 401 bodies point the UI at it.
LOGIN_PATH = "/auth/login"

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


def is_invalid_grant(exc: BaseException) -> bool:
    """Return True when a refresh failure is a definitive revoked or expired grant."""
    if not isinstance(exc, RefreshError) or exc.retryable:
        return False
    # Prefer the token-endpoint payload, but a mapping without an ``error`` key
    # still leaves the message fallback available for older google-auth shapes.
    if len(exc.args) > 1 and isinstance(exc.args[1], Mapping) and "error" in exc.args[1]:
        return exc.args[1]["error"] == "invalid_grant"
    message = exc.args[0] if exc.args else ""
    return isinstance(message, str) and message.startswith("invalid_grant")


def unauthorized(message: str = f"No YouTube account connected; visit {LOGIN_PATH}") -> APIError:
    """Build a 401 for API routes that need a stored refresh token."""
    return APIError(HTTPStatus.UNAUTHORIZED, UNAUTHORIZED, message, {"auth_url": LOGIN_PATH})


def reauth_required() -> APIError:
    """Build a 401 telling the browser the stored grant was revoked."""
    return APIError(
        HTTPStatus.UNAUTHORIZED,
        REAUTH_REQUIRED,
        "YouTube authorization expired or was revoked. Reconnect to continue.",
        {"reason": "invalid_grant", "auth_url": LOGIN_PATH},
    )


def configuration_error() -> APIError:
    """Build a 502 for a token Google rejected immediately after consent."""
    return APIError(
        HTTPStatus.BAD_GATEWAY,
        YOUTUBE_ERROR,
        "YouTube rejected the refresh token immediately after consent. "
        "Check that YT_CLIENT_ID and YT_CLIENT_SECRET match the OAuth client, "
        "that the OAuth client still exists, and that the OAuth consent screen "
        f"is published. Fix the configuration, then open {LOGIN_PATH} to reconnect.",
    )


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
    except RefreshError as exc:
        if not is_invalid_grant(exc):
            raise youtube_failure(exc) from exc
        # Imported lazily so this module stays importable without an app context.
        from app.auth import clear_refresh_token, consent_is_recent, refresh_token_updated_at

        if consent_is_recent():
            raise configuration_error() from exc
        logger.warning(
            "YouTube rejected the stored refresh token: reason=invalid_grant path=%s "
            "token_updated_at=%s; clearing the stored token",
            request.path if has_request_context() else None,
            refresh_token_updated_at(),
        )
        clear_refresh_token()
        raise reauth_required() from exc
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
