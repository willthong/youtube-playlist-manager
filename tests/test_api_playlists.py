"""Tests for the playlist REST endpoints (Flask test client, fake YouTube)."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from contextlib import closing
from pathlib import Path

import pytest
from flask import Flask
from flask.testing import FlaskClient
from googleapiclient.errors import HttpError

from app import auth, create_app, db, sync
from tests.fake_youtube import FakeYouTubeAPI


@pytest.fixture
def fake() -> FakeYouTubeAPI:
    """A scriptable in-memory YouTube."""
    return FakeYouTubeAPI()


def _make_app(db_path: Path, fake: FakeYouTubeAPI, *, authenticated: bool = True) -> Flask:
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
def app(db_path: Path, fake: FakeYouTubeAPI) -> Flask:
    return _make_app(db_path, fake)


@pytest.fixture
def client(app: Flask) -> FlaskClient:
    return app.test_client()


def _playlist_ids(db_path: Path) -> list[str]:
    with closing(db.connect(db_path)) as conn:
        return [row["id"] for row in conn.execute("SELECT id FROM playlists ORDER BY id")]


def _memberships(db_path: Path) -> list[tuple[str, str, int]]:
    with closing(db.connect(db_path)) as conn:
        rows = conn.execute(
            """
            SELECT playlist_id, video_id, position FROM playlist_videos
            ORDER BY playlist_id, position, video_id
            """
        )
        return [(row["playlist_id"], row["video_id"], row["position"]) for row in rows]


def _videos(db_path: Path) -> dict[str, str]:
    with closing(db.connect(db_path)) as conn:
        return {row["id"]: row["status"] for row in conn.execute("SELECT id, status FROM videos")}


def _note(db_path: Path, video_id: str) -> sqlite3.Row | None:
    with closing(db.connect(db_path)) as conn:
        return conn.execute("SELECT * FROM notes WHERE video_id = ?", (video_id,)).fetchone()


def test_create_list_delete_round_trip(
    client: FlaskClient,
    db_path: Path,
    fake: FakeYouTubeAPI,
) -> None:
    created = client.post("/api/playlists", json={"title": "  Roadtrip  "})

    assert created.status_code == 201
    body = created.get_json()
    assert body["title"] == "Roadtrip"
    playlist_id = body["id"]
    assert playlist_id
    assert fake.created_titles == ["Roadtrip"]
    assert fake.playlists[playlist_id]["status"]["privacyStatus"] == "private"

    listed = client.get("/api/playlists")

    assert listed.status_code == 200
    assert listed.get_json() == [
        {
            "id": playlist_id,
            "title": "Roadtrip",
            "published_at": body["published_at"],
            "hidden": False,
            "video_count": 0,
        }
    ]

    deleted = client.delete(f"/api/playlists/{playlist_id}")

    assert deleted.status_code == 200
    assert deleted.get_json() == {
        "id": playlist_id,
        "deleted": True,
        "memberships_removed": 0,
        "orphaned_video_ids": [],
    }
    assert fake.deleted_playlist_ids == [playlist_id]
    assert client.get("/api/playlists").get_json() == []
    assert _playlist_ids(db_path) == []


def test_list_reports_hidden_state_for_each_playlist(
    client: FlaskClient,
) -> None:
    visible_id = client.post("/api/playlists", json={"title": "Visible"}).get_json()["id"]
    hidden_id = client.post("/api/playlists", json={"title": "Hidden"}).get_json()["id"]

    client.put(f"/api/playlists/{hidden_id}/hidden", json={"hidden": True})

    listed = client.get("/api/playlists").get_json()
    assert {playlist["id"]: playlist["hidden"] for playlist in listed} == {
        visible_id: False,
        hidden_id: True,
    }


def test_new_playlists_are_created_private(
    client: FlaskClient,
    fake: FakeYouTubeAPI,
) -> None:
    playlist_id = client.post("/api/playlists", json={"title": "Secret"}).get_json()["id"]

    assert fake.playlists[playlist_id]["status"] == {"privacyStatus": "private"}


def test_create_failure_returns_502_and_leaves_local_state_unchanged(
    client: FlaskClient,
    db_path: Path,
    fake: FakeYouTubeAPI,
    youtube_http_error: Callable[..., HttpError],
) -> None:
    fake.create_error = youtube_http_error(503, "backend down")

    response = client.post("/api/playlists", json={"title": "Never created"})

    assert response.status_code == 502
    body = response.get_json()
    assert body["error"] == "youtube_error"
    assert body["message"] == "YouTube rejected the request: backend down"
    assert body["details"] == {
        "status": 503,
        "reason": "backend down",
        "detail": [{"reason": "backendError", "message": "backend down"}],
    }
    assert _playlist_ids(db_path) == []
    assert fake.playlists == {}
    assert fake.created_titles == []


def test_create_quota_failure_returns_502_with_quota_message_and_no_playlist(
    client: FlaskClient,
    db_path: Path,
    fake: FakeYouTubeAPI,
    youtube_http_error: Callable[..., HttpError],
) -> None:
    fake.create_error = youtube_http_error(
        403,
        "quota exceeded",
        youtube_reason="quotaExceeded",
        youtube_status="RESOURCE_EXHAUSTED",
    )

    response = client.post("/api/playlists", json={"title": "Never created"})

    assert response.status_code == 502
    body = response.get_json()
    assert body["error"] == "youtube_error"
    assert "quota" in body["message"].lower()
    assert body["details"]["quota"] is True
    assert body["details"]["detail"][0]["reason"] == "quotaExceeded"
    assert _playlist_ids(db_path) == []
    assert fake.created_titles == []


def test_delete_quota_failure_returns_502_and_keeps_playlist(
    client: FlaskClient,
    db_path: Path,
    fake: FakeYouTubeAPI,
    youtube_http_error: Callable[..., HttpError],
) -> None:
    playlist_id = client.post("/api/playlists", json={"title": "Keep me"}).get_json()["id"]
    fake.delete_error = youtube_http_error(
        403,
        "quota exceeded",
        youtube_reason="quotaExceeded",
        youtube_status="RESOURCE_EXHAUSTED",
    )

    response = client.delete(f"/api/playlists/{playlist_id}")

    assert response.status_code == 502
    body = response.get_json()
    assert body["error"] == "youtube_error"
    assert "quota" in body["message"].lower()
    assert body["details"]["quota"] is True
    assert _playlist_ids(db_path) == [playlist_id]
    assert playlist_id in fake.playlists


def test_delete_failure_returns_502_and_keeps_playlist(
    client: FlaskClient,
    db_path: Path,
    fake: FakeYouTubeAPI,
    youtube_http_error: Callable[..., HttpError],
) -> None:
    playlist_id = client.post("/api/playlists", json={"title": "Keep me"}).get_json()["id"]
    fake.delete_error = youtube_http_error(500, "cannot delete")

    response = client.delete(f"/api/playlists/{playlist_id}")

    assert response.status_code == 502
    body = response.get_json()
    assert body["error"] == "youtube_error"
    assert body["details"]["status"] == 500
    assert _playlist_ids(db_path) == [playlist_id]
    assert playlist_id in fake.playlists


def test_delete_removes_memberships_but_keeps_videos_and_notes(
    app: Flask,
    client: FlaskClient,
    db_path: Path,
    fake: FakeYouTubeAPI,
) -> None:
    fake.add_playlist("p1", "One")
    fake.add_playlist("p2", "Two")
    for video_id in ("v1", "v2", "v3"):
        fake.add_video(video_id)
    fake.add_to_playlist("p1", "v1")
    fake.add_to_playlist("p1", "v2")
    fake.add_to_playlist("p1", "v3")
    fake.add_to_playlist("p2", "v3")

    with app.app_context():
        sync.sync_all(fake)
        conn = db.get_db()
        conn.execute(
            "INSERT INTO notes (video_id, note, updated_at) VALUES (?, ?, ?)",
            ("v1", "watch this again", "2024-05-05T00:00:00+00:00"),
        )
        conn.execute(
            "INSERT INTO notes (video_id, note, updated_at) VALUES (?, ?, ?)",
            ("v3", "still in p2", "2024-05-05T00:00:00+00:00"),
        )
        conn.commit()

    listed = client.get("/api/playlists").get_json()
    assert {(playlist["id"], playlist["video_count"]) for playlist in listed} == {
        ("p1", 3),
        ("p2", 1),
    }

    response = client.delete("/api/playlists/p1")

    assert response.status_code == 200
    assert response.get_json() == {
        "id": "p1",
        "deleted": True,
        "memberships_removed": 3,
        # v3 still belongs to p2, so only v1 and v2 lost their last membership.
        "orphaned_video_ids": ["v1", "v2"],
    }
    assert _playlist_ids(db_path) == ["p2"]
    assert _memberships(db_path) == [("p2", "v3", 0)]
    assert _videos(db_path) == {"v1": "available", "v2": "available", "v3": "available"}
    assert _note(db_path, "v1")["note"] == "watch this again"
    assert _note(db_path, "v3")["note"] == "still in p2"


def test_delete_unknown_playlist_returns_structured_404(
    client: FlaskClient,
    fake: FakeYouTubeAPI,
) -> None:
    response = client.delete("/api/playlists/missing")

    assert response.status_code == 404
    assert response.get_json()["error"] == "not_found"
    assert fake.deleted_playlist_ids == []


def test_blank_title_is_rejected_without_touching_youtube(
    client: FlaskClient,
    db_path: Path,
    fake: FakeYouTubeAPI,
) -> None:
    response = client.post("/api/playlists", json={"title": "   "})

    assert response.status_code == 422
    assert response.get_json()["error"] == "invalid_request"
    assert fake.created_titles == []
    assert _playlist_ids(db_path) == []


def test_api_without_stored_token_returns_structured_401(
    db_path: Path,
    fake: FakeYouTubeAPI,
) -> None:
    client = _make_app(db_path, fake, authenticated=False).test_client()

    requests = (
        client.get("/api/playlists"),
        client.post("/api/playlists", json={"title": "Nope"}),
        client.delete("/api/playlists/p1"),
    )

    for response in requests:
        assert response.status_code == 401
        body = response.get_json()
        assert body["error"] == "unauthorized"
        assert body["message"]
    assert fake.created_titles == []
    assert fake.deleted_playlist_ids == []
    assert _playlist_ids(db_path) == []
