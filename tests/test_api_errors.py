"""Tests for the structured API error mapping (no network)."""

from __future__ import annotations

from collections.abc import Callable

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


def test_unauthorized_never_includes_details() -> None:
    api_error = errors.unauthorized("connect the account first")

    assert api_error.payload() == {
        "error": "unauthorized",
        "message": "connect the account first",
    }
