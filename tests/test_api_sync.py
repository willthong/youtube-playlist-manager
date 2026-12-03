"""Tests for ``POST /api/sync`` (Flask test client, fake YouTube, no network)."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import closing
from datetime import datetime
from pathlib import Path

import pytest
from flask import Flask
from flask.testing import FlaskClient
from googleapiclient.errors import HttpError

from app import auth, create_app, db, sync
from app.youtube_api import PlaylistNotFoundError
from tests.fake_youtube import FakeYouTubeAPI

TABLES = ("playlists", "videos", "playlist_videos", "notes")


def _make_app(
    db_path: Path,
    fake: FakeYouTubeAPI,
    *,
    authenticated: bool = True,
) -> Flask:
    app = create_app(
        {
            "TESTING": True,
            "DATABASE_PATH": str(db_path),
            "YT_CLIENT_ID": "test-client-id",
            "YT_CLIENT_SECRET": "test-client-secret",
            "YOUTUBE_CLIENT_FACTORY": lambda: fake,
        }
    )
    if authenticated:
        with app.app_context():
            auth.save_refresh_token("refresh-token")
    return app


@pytest.fixture
def fake() -> FakeYouTubeAPI:
    return FakeYouTubeAPI()


@pytest.fixture
def app(db_path: Path, fake: FakeYouTubeAPI) -> Flask:
    return _make_app(db_path, fake)


@pytest.fixture
def client(app: Flask) -> FlaskClient:
    return app.test_client()


def _snapshot(db_path: Path) -> dict[str, int]:
    with closing(db.connect(db_path)) as conn:
        return {
            table: conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] for table in TABLES
        }


def _memberships(db_path: Path) -> list[tuple[str, str, int]]:
    with closing(db.connect(db_path)) as conn:
        rows = conn.execute(
            """
            SELECT playlist_id, video_id, position FROM playlist_videos
            ORDER BY playlist_id, position, video_id
            """
        )
        return [(row["playlist_id"], row["video_id"], row["position"]) for row in rows]


def _last_sync_at(db_path: Path) -> str | None:
    with closing(db.connect(db_path)) as conn:
        return sync.get_last_sync_at(conn)


def test_sync_returns_summary_and_records_last_sync_at(
    client: FlaskClient,
    fake: FakeYouTubeAPI,
    db_path: Path,
) -> None:
    fake.add_playlist("p1", "One")
    for video_id in ("v1", "v2"):
        fake.add_video(video_id)
        fake.add_to_playlist("p1", video_id)

    response = client.post("/api/sync")

    assert response.status_code == 200
    body = response.get_json()
    assert body["playlists_added"] == 1
    assert body["playlists_updated"] == 0
    assert body["playlists_removed"] == 0
    assert body["videos_added"] == 2
    assert body["videos_updated"] == 0
    assert body["videos_unavailable"] == 0
    assert body["memberships_added"] == 2
    assert body["memberships_updated"] == 0
    assert body["memberships_removed"] == 0

    stored = _last_sync_at(db_path)
    assert stored is not None
    assert body["last_sync_at"] == stored
    assert datetime.fromisoformat(body["last_sync_at"]).tzinfo is not None
    assert _memberships(db_path) == [("p1", "v1", 0), ("p1", "v2", 1)]


def test_second_sync_reconciles_further_changes(
    client: FlaskClient,
    fake: FakeYouTubeAPI,
    db_path: Path,
) -> None:
    fake.add_playlist("p1", "One")
    fake.add_video("v1")
    fake.add_video("v2")
    fake.add_to_playlist("p1", "v1")
    fake.add_to_playlist("p1", "v2")

    first = client.post("/api/sync")
    assert first.status_code == 200
    first_sync_at = first.get_json()["last_sync_at"]

    fake.add_video("v3")
    fake.set_playlist_items("p1", ["v1", "v3"])

    second = client.post("/api/sync")

    assert second.status_code == 200
    body = second.get_json()
    assert body["playlists_added"] == 0
    assert body["videos_added"] == 1
    assert body["memberships_added"] == 1
    assert body["memberships_removed"] == 1
    assert body["last_sync_at"] >= first_sync_at
    assert body["last_sync_at"] == _last_sync_at(db_path)
    assert _memberships(db_path) == [("p1", "v1", 0), ("p1", "v3", 1)]


def test_sync_without_token_returns_structured_401(
    db_path: Path,
    fake: FakeYouTubeAPI,
) -> None:
    client = _make_app(db_path, fake, authenticated=False).test_client()

    response = client.post("/api/sync")

    assert response.status_code == 401
    body = response.get_json()
    assert body["error"] == "unauthorized"
    assert body["message"]
    assert fake.playlist_requests == 0
    assert _snapshot(db_path) == dict.fromkeys(TABLES, 0)


def test_upstream_failure_returns_structured_502_and_rolls_back(
    client: FlaskClient,
    db_path: Path,
    fake: FakeYouTubeAPI,
    youtube_http_error: Callable[..., HttpError],
) -> None:
    fake.videos_error = youtube_http_error(503, "backend down")
    fake.add_playlist("p1", "One")
    fake.add_video("v1")
    fake.add_to_playlist("p1", "v1")

    response = client.post("/api/sync")

    assert response.status_code == 502
    body = response.get_json()
    assert body["error"] == "youtube_error"
    assert body["message"] == "YouTube rejected the request: backend down"
    assert body["details"]["status"] == 503
    # The playlist insert happened before videos.list failed, then rolled back.
    assert _snapshot(db_path) == dict.fromkeys(TABLES, 0)
    assert _last_sync_at(db_path) is None


def test_sync_quota_failure_returns_structured_502_and_rolls_back(
    client: FlaskClient,
    db_path: Path,
    fake: FakeYouTubeAPI,
    youtube_http_error: Callable[..., HttpError],
) -> None:
    fake.videos_error = youtube_http_error(
        403,
        "quota exceeded",
        youtube_reason="quotaExceeded",
        youtube_status="RESOURCE_EXHAUSTED",
    )
    fake.add_playlist("p1", "One")
    fake.add_video("v1")
    fake.add_to_playlist("p1", "v1")

    response = client.post("/api/sync")

    assert response.status_code == 502
    body = response.get_json()
    assert body["error"] == "youtube_error"
    assert "quota" in body["message"].lower()
    assert body["details"]["quota"] is True
    assert _snapshot(db_path) == dict.fromkeys(TABLES, 0)
    assert _last_sync_at(db_path) is None


def test_unreadable_system_playlist_does_not_fail_sync(
    client: FlaskClient,
    fake: FakeYouTubeAPI,
    db_path: Path,
) -> None:
    fake.add_playlist("WL", "Watch later")
    fake.add_playlist("p1", "One")
    fake.add_video("v1")
    fake.add_to_playlist("p1", "v1")
    fake.item_errors["WL"] = PlaylistNotFoundError("WL")

    response = client.post("/api/sync")

    assert response.status_code == 200
    body = response.get_json()
    assert body["playlists_added"] == 1
    assert body["memberships_added"] == 1
    assert body["last_sync_at"] == _last_sync_at(db_path)
    assert _memberships(db_path) == [("p1", "v1", 0)]


def test_failed_mutation_stays_local_then_next_sync_reconciles_to_remote(
    app: Flask,
    client: FlaskClient,
    db_path: Path,
    fake: FakeYouTubeAPI,
    youtube_http_error: Callable[..., HttpError],
) -> None:
    fake.add_playlist("p1", "One")
    fake.add_playlist("p2", "Two")
    for video_id in ("v1", "v2", "v3"):
        fake.add_video(video_id)
    fake.set_playlist_items("p1", ["v1", "v2"])
    fake.set_playlist_items("p2", ["v2"])
    with app.app_context():
        sync.sync_all(fake)

    before = _memberships(db_path)
    fake.insert_item_error = youtube_http_error(
        403,
        "quota exceeded",
        youtube_reason="quotaExceeded",
        youtube_status="RESOURCE_EXHAUSTED",
    )

    failed = client.post("/api/videos/v1/copy", json={"to_playlist_id": "p2"})

    assert failed.status_code == 502
    assert "quota" in failed.get_json()["message"].lower()
    assert _memberships(db_path) == before
    assert fake.items["p1"] == ["v1", "v2"]
    assert fake.items["p2"] == ["v2"]

    # YouTube truth changes independently; the next sync must win over the
    # failed local mutation and mirror the remote playlists exactly.
    fake.insert_item_error = None
    fake.set_playlist_items("p1", ["v2"])
    fake.set_playlist_items("p2", ["v2", "v3"])

    synced = client.post("/api/sync")

    assert synced.status_code == 200
    assert _memberships(db_path) == [("p1", "v2", 0), ("p2", "v2", 0), ("p2", "v3", 1)]


def test_sync_summary_reports_skipped_playlists(
    client: FlaskClient,
    fake: FakeYouTubeAPI,
) -> None:
    fake.add_playlist("p1", "One")
    fake.add_playlist("pub", "Public list", privacy="public")
    fake.add_playlist("WL", "Watch later")
    fake.add_video("v1")
    fake.add_to_playlist("p1", "v1")
    fake.item_errors["WL"] = PlaylistNotFoundError("WL")

    response = client.post("/api/sync")

    assert response.status_code == 200
    body = response.get_json()
    assert body["playlists_added"] == 1
    assert body["skipped_playlists"] == [
        {
            "id": "pub",
            "title": "Public list",
            "reason": "not_private",
            "privacy_status": "public",
        },
        {
            "id": "WL",
            "title": "Watch later",
            "reason": "unreadable",
            "privacy_status": "private",
        },
    ]


def test_sync_summary_skipped_playlists_is_empty_when_nothing_skipped(
    client: FlaskClient,
    fake: FakeYouTubeAPI,
) -> None:
    fake.add_playlist("p1", "One")
    fake.add_video("v1")
    fake.add_to_playlist("p1", "v1")

    response = client.post("/api/sync")

    assert response.status_code == 200
    assert response.get_json()["skipped_playlists"] == []
