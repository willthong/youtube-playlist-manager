"""Tests for detecting a definitively revoked YouTube refresh token (no network)."""

from __future__ import annotations

import logging
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from flask import Flask
from google.auth.exceptions import GoogleAuthError, RefreshError

from app import auth, create_app, db, sync
from app.api import errors
from tests.fake_youtube import FakeYouTubeAPI

SYNC_TABLES = ("playlists", "videos", "playlist_videos", "notes")


def _invalid_grant() -> RefreshError:
    """Build the offline exception google-auth raises for a revoked token."""
    return RefreshError(
        "invalid_grant: Token has been expired or revoked.",
        {
            "error": "invalid_grant",
            "error_description": "Token has been expired or revoked.",
        },
        retryable=False,
    )


def test_is_invalid_grant_only_matches_definitive_token_rejection() -> None:
    classifier = errors.is_invalid_grant

    # The shape google-auth raises when the token endpoint returns invalid_grant:
    # the payload is the second positional argument, not the message.
    real_shape = RefreshError(
        "invalid_grant: Token has been expired or revoked.",
        {
            "error": "invalid_grant",
            "error_description": "Token has been expired or revoked.",
        },
        retryable=False,
    )
    assert classifier(real_shape), "the token-endpoint payload must be recognised"

    # Older google-auth versions only expose the message; the string fallback
    # keeps those installations working.
    string_fallback = RefreshError("invalid_grant: Token has been expired or revoked.")
    assert classifier(string_fallback), "the string fallback must be recognised"

    # A retryable failure is transient and must never cost the stored token.
    retryable = RefreshError(
        "invalid_grant: Token has been expired or revoked.",
        {"error": "invalid_grant"},
        retryable=True,
    )
    assert not classifier(retryable), "retryable failures must not be treated as invalid_grant"

    # Other OAuth failures are configuration problems, not a revoked grant.
    invalid_client = RefreshError(
        "invalid_client: Unauthorized",
        {"error": "invalid_client"},
        retryable=False,
    )
    assert not classifier(invalid_client), "invalid_client must not be treated as invalid_grant"

    plain_auth_error = GoogleAuthError("refresh token revoked")
    assert not classifier(plain_auth_error), "non-RefreshError failures must be rejected"


def _make_app(db_path: Path, fake: FakeYouTubeAPI) -> Flask:
    app = create_app(
        {
            "TESTING": True,
            "DATABASE_PATH": str(db_path),
            "YT_CLIENT_ID": "test-client-id",
            "YT_CLIENT_SECRET": "test-client-secret",
            "YOUTUBE_CLIENT_FACTORY": lambda: fake,
        }
    )
    with app.app_context():
        auth.save_refresh_token("revoked-refresh-token")
    return app


def _sync_snapshot(db_path: Path) -> dict[str, int]:
    with closing(db.connect(db_path)) as conn:
        return {
            table: conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in SYNC_TABLES
        }


def _last_sync_at(db_path: Path) -> str | None:
    with closing(db.connect(db_path)) as conn:
        return sync.get_last_sync_at(conn)


def _auth_row_count(db_path: Path) -> int:
    with closing(db.connect(db_path)) as conn:
        return conn.execute("SELECT COUNT(*) FROM auth").fetchone()[0]


def _playlist_row_count(db_path: Path) -> int:
    with closing(db.connect(db_path)) as conn:
        return conn.execute("SELECT COUNT(*) FROM playlists").fetchone()[0]


def test_sync_invalid_grant_requires_reauthentication_without_touching_local_state(
    db_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    fake = FakeYouTubeAPI()
    fake.add_playlist("p1", "One")
    fake.add_video("v1")
    fake.add_to_playlist("p1", "v1")
    app = _make_app(db_path, fake)
    client = app.test_client()

    seeded = client.post("/api/sync")
    assert seeded.status_code == 200
    local_state_before = _sync_snapshot(db_path)
    last_sync_at_before = _last_sync_at(db_path)
    assert _auth_row_count(db_path) == 1
    assert local_state_before["playlist_videos"] == 1
    assert last_sync_at_before is not None
    with closing(db.connect(db_path)) as conn:
        token_updated_at = conn.execute("SELECT updated_at FROM auth").fetchone()[0]

    # A legacy install has no consent timestamp, so the loop guard must treat
    # this token as old rather than as a token rejected immediately after consent.
    with closing(db.connect(db_path)) as conn:
        conn.execute("DELETE FROM app_state WHERE key = ?", (auth.AUTH_CONNECTED_AT_KEY,))
        conn.commit()

    fake.videos_error = _invalid_grant()

    with caplog.at_level(logging.WARNING, logger="app.api.errors"):
        response = client.post("/api/sync")

    assert response.status_code == 401
    body = response.get_json()
    assert body["error"] == "reauth_required"
    warnings = [record for record in caplog.records if record.name == "app.api.errors"]
    assert len(warnings) == 1, "recovery must log the rejected token exactly once"
    logged = warnings[0].getMessage()
    assert "invalid_grant" in logged
    assert "/api/sync" in logged
    assert token_updated_at in logged, "the log must identify the token by its updated_at"
    assert "revoked-refresh-token" not in logged, "the refresh token itself must never be logged"
    assert body["message"]
    assert body["details"] == {"reason": "invalid_grant", "auth_url": "/auth/login"}
    assert _auth_row_count(db_path) == 0
    assert _sync_snapshot(db_path) == local_state_before
    assert _last_sync_at(db_path) == last_sync_at_before


def test_fresh_token_rejected_after_consent_reports_configuration_error_without_redirect(
    db_path: Path,
) -> None:
    fake = FakeYouTubeAPI()
    fake.add_playlist("p1", "One")
    fake.add_video("v1")
    fake.add_to_playlist("p1", "v1")
    # Saving the token also records auth_connected_at as now, so this token
    # represents consent that has only just completed.
    app = _make_app(db_path, fake)
    client = app.test_client()

    with closing(db.connect(db_path)) as conn:
        stored_token = conn.execute("SELECT refresh_token FROM auth").fetchone()[0]
        consent_marker = conn.execute(
            "SELECT value FROM app_state WHERE key = ?", (auth.AUTH_CONNECTED_AT_KEY,)
        ).fetchone()
    assert stored_token == "revoked-refresh-token"
    assert consent_marker is not None, "saving a token must record the consent timestamp"

    fake.videos_error = _invalid_grant()

    response = client.post("/api/sync")

    # A token rejected moments after consent points at configuration, not at a
    # revoked grant, so recovery must stop instead of looping through consent.
    assert response.status_code == 502
    body = response.get_json()
    assert body["error"] == "youtube_error"

    message = body["message"].lower().replace("-", " ")
    for expected in (
        "yt_client_id",
        "yt_client_secret",
        "oauth client",
        "exists",
        "consent screen",
        "publish",
        "/auth/login",
    ):
        assert expected in message, f"configuration message must mention {expected!r}: {message}"

    details = body.get("details") or {}
    assert "auth_url" not in details, "the loop guard must not send the browser back to consent"
    assert "auth_url" not in body

    assert _auth_row_count(db_path) == 1, "the guard must keep the freshly issued token"
    with closing(db.connect(db_path)) as conn:
        assert conn.execute("SELECT refresh_token FROM auth").fetchone()[0] == stored_token


def test_playlist_mutation_invalid_grant_requires_reauthentication_without_local_write(
    db_path: Path,
) -> None:
    fake = FakeYouTubeAPI()
    app = _make_app(db_path, fake)
    client = app.test_client()

    # A legacy install has no consent timestamp, so the loop guard must treat
    # this token as old rather than as one rejected right after consent.
    with closing(db.connect(db_path)) as conn:
        conn.execute("DELETE FROM app_state WHERE key = ?", (auth.AUTH_CONNECTED_AT_KEY,))
        conn.commit()
    assert _auth_row_count(db_path) == 1
    assert _playlist_row_count(db_path) == 0

    fake.create_error = _invalid_grant()

    response = client.post("/api/playlists", json={"title": "Never written"})

    assert response.status_code == 401
    body = response.get_json()
    assert body["error"] == "reauth_required"
    assert body["details"]["reason"] == "invalid_grant"
    assert body["details"]["auth_url"] == "/auth/login"
    assert _auth_row_count(db_path) == 0
    assert _playlist_row_count(db_path) == 0


@pytest.mark.parametrize(
    ("marker", "label"),
    [
        ((datetime.now(UTC) - timedelta(seconds=121)).isoformat(), "older than 120 seconds"),
        ("not-a-timestamp", "unparseable"),
    ],
)
def test_old_or_unparseable_consent_marker_clears_the_token(
    db_path: Path,
    marker: str,
    label: str,
) -> None:
    """An old or unparseable consent timestamp must count as an old token."""
    fake = FakeYouTubeAPI()
    fake.add_playlist("p1", "One")
    fake.add_video("v1")
    fake.add_to_playlist("p1", "v1")
    app = _make_app(db_path, fake)
    client = app.test_client()

    with closing(db.connect(db_path)) as conn:
        conn.execute(
            "UPDATE app_state SET value = ? WHERE key = ?",
            (marker, auth.AUTH_CONNECTED_AT_KEY),
        )
        conn.commit()
    assert _auth_row_count(db_path) == 1

    fake.videos_error = _invalid_grant()
    response = client.post("/api/sync")

    assert response.status_code == 401, f"{label} marker must trigger recovery"
    body = response.get_json()
    assert body["error"] == "reauth_required"
    assert body["details"] == {"reason": "invalid_grant", "auth_url": "/auth/login"}
    assert _auth_row_count(db_path) == 0, f"{label} marker must clear the dead token"


def test_sync_invalid_grant_then_normal_request_requires_unauthorized_with_auth_url(
    db_path: Path,
) -> None:
    """After one request clears the token, later API calls use the plain 401."""
    fake = FakeYouTubeAPI()
    fake.add_playlist("p1", "One")
    fake.add_video("v1")
    fake.add_to_playlist("p1", "v1")
    app = _make_app(db_path, fake)
    client = app.test_client()
    with closing(db.connect(db_path)) as conn:
        conn.execute("DELETE FROM app_state WHERE key = ?", (auth.AUTH_CONNECTED_AT_KEY,))
        conn.commit()

    fake.videos_error = _invalid_grant()
    sync_response = client.post("/api/sync")

    assert sync_response.status_code == 401
    assert sync_response.get_json()["error"] == "reauth_required"
    assert _auth_row_count(db_path) == 0

    response = client.get("/api/playlists")

    assert response.status_code == 401
    body = response.get_json()
    assert body["error"] == "unauthorized"
    assert body["details"] == {"auth_url": "/auth/login"}
    assert "reason" not in body["details"], "unauthorized must not claim a revoked grant"


def test_api_request_without_stored_token_carries_auth_url(db_path: Path) -> None:
    """A token cleared by another tab still sends the browser back to consent."""
    app = create_app(
        {
            "TESTING": True,
            "DATABASE_PATH": str(db_path),
            "YT_CLIENT_ID": "test-client-id",
            "YT_CLIENT_SECRET": "test-client-secret",
            "YOUTUBE_CLIENT_FACTORY": lambda: FakeYouTubeAPI(),
        }
    )
    with closing(db.connect(db_path)) as connection:
        db.ensure_schema(connection)
    client = app.test_client()
    assert _auth_row_count(db_path) == 0

    response = client.get("/api/playlists")

    assert response.status_code == 401
    body = response.get_json()
    # The existing missing-token 401 keeps its code; the new detail is what lets
    # the frontend redirect after another tab cleared the token.
    assert body["error"] == "unauthorized"
    assert body["message"]
    assert body["details"]["auth_url"] == "/auth/login"
