"""Tests for the structured API error mapping (no network)."""

from __future__ import annotations

import json
from collections.abc import Callable
from types import SimpleNamespace

import pytest
from google.auth.exceptions import GoogleAuthError, RefreshError
from googleapiclient.errors import HttpError

from app.api import errors


def test_http_error_maps_to_502_youtube_error(
    youtube_http_error: Callable[..., HttpError],
) -> None:
    api_error = errors.youtube_failure(youtube_http_error(403, "quota exceeded"))

    assert api_error.status == 502
    assert api_error.error == errors.YOUTUBE_ERROR
    assert api_error.message == "YouTube rejected the request: quota exceeded"
    assert api_error.payload() == {
        "error": "youtube_error",
        "message": "YouTube rejected the request: quota exceeded",
        "details": {
            "status": 403,
            "reason": "quota exceeded",
            "detail": [{"reason": "backendError", "message": "quota exceeded"}],
        },
    }


def test_transport_error_maps_to_502_without_upstream_body() -> None:
    api_error = errors.youtube_failure(TimeoutError("connection timed out"))

    assert api_error.status == 502
    assert api_error.details == {
        "type": "TimeoutError",
        "message": "connection timed out",
    }


@pytest.mark.parametrize("reason", ["quotaExceeded", "dailyLimitExceeded"])
def test_quota_http_error_names_quota_and_surfaces_youtube_reason(
    youtube_http_error: Callable[..., HttpError],
    reason: str,
) -> None:
    message = "The request cannot be completed because you have exceeded your quota."
    api_error = errors.youtube_failure(
        youtube_http_error(
            403,
            message,
            youtube_reason=reason,
            youtube_status="RESOURCE_EXHAUSTED",
        )
    )

    assert api_error.status == 502
    assert api_error.error == errors.YOUTUBE_ERROR
    assert "quota" in api_error.message.lower()
    assert message in api_error.message
    assert api_error.details == {
        "status": 403,
        "reason": message,
        "youtube_status": "RESOURCE_EXHAUSTED",
        "detail": [{"reason": reason, "message": message}],
        "quota": True,
    }


def test_http_error_uses_errors_message_when_top_level_message_is_missing() -> None:
    content = {
        "error": {
            "code": 403,
            "errors": [{"reason": "quotaExceeded", "message": "Quota exceeded"}],
        }
    }
    response = SimpleNamespace(status=403, reason="Forbidden")
    exc = HttpError(response, json.dumps(content).encode())

    api_error = errors.youtube_failure(exc)

    assert "quota" in api_error.message.lower()
    assert "Quota exceeded" in api_error.message
    assert api_error.details["detail"] == [{"reason": "quotaExceeded", "message": "Quota exceeded"}]


def test_non_json_http_error_body_falls_back_to_response_reason() -> None:
    response = SimpleNamespace(status=502, reason="Bad Gateway")
    exc = HttpError(response, b"<html>upstream proxy error</html>")

    api_error = errors.youtube_failure(exc)

    assert api_error.status == 502
    assert api_error.message == "YouTube rejected the request: Bad Gateway"
    assert api_error.details == {
        "status": 502,
        "reason": "Bad Gateway",
        "body": "<html>upstream proxy error</html>",
    }


def test_auth_error_maps_to_502_youtube_error() -> None:
    api_error = errors.youtube_failure(GoogleAuthError("refresh token revoked"))

    assert api_error.status == 502
    assert api_error.error == errors.YOUTUBE_ERROR
    assert api_error.message == "YouTube authentication failed: refresh token revoked"
    assert api_error.details == {
        "type": "GoogleAuthError",
        "message": "refresh token revoked",
    }


def test_is_invalid_grant_falls_back_to_the_message_when_payload_lacks_an_error_key() -> None:
    exc = RefreshError(
        "invalid_grant: Token has been expired or revoked.",
        {"error_description": "Token has been expired or revoked."},
        retryable=False,
    )

    assert errors.is_invalid_grant(exc), "the message fallback must survive a partial payload"

    unrelated = RefreshError(
        "invalid_client: Unauthorized",
        {"error_description": "Unauthorized"},
        retryable=False,
    )

    assert not errors.is_invalid_grant(unrelated), "the fallback must still classify by message"


def test_is_invalid_grant_prefers_the_payload_error_over_the_message() -> None:
    exc = RefreshError(
        "invalid_grant: Token has been expired or revoked.",
        {"error": "invalid_client"},
        retryable=False,
    )

    assert not errors.is_invalid_grant(exc), "a mapping with an error key must win over the message"


def test_youtube_call_wraps_upstream_failures(
    youtube_http_error: Callable[..., HttpError],
) -> None:
    def fail() -> None:
        raise youtube_http_error(500, "boom")

    with pytest.raises(errors.APIError) as info:
        errors.youtube_call(fail)

    assert info.value.status == 502
    assert info.value.error == errors.YOUTUBE_ERROR


def test_unauthorized_carries_auth_url_but_no_reason() -> None:
    api_error = errors.unauthorized("connect the account first")

    assert api_error.payload() == {
        "error": "unauthorized",
        "message": "connect the account first",
        "details": {"auth_url": "/auth/login"},
    }
