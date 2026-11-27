"""Tests for the per-video notes endpoints (Flask test client, fake YouTube)."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from flask import Flask
from flask.testing import FlaskClient

from app import auth, create_app, db, sync
from tests.fake_youtube import FakeYouTubeAPI


@pytest.fixture
def fake() -> FakeYouTubeAPI:
    """A scriptable in-memory YouTube."""
    return FakeYouTubeAPI()


def _make_app(
    db_path: Path,
    fake: FakeYouTubeAPI,
    *,
    authenticated: bool = True,
    factory: Callable[[], FakeYouTubeAPI] | None = None,
) -> Flask:
    app = create_app(
        {
            "TESTING": True,
            "DATABASE_PATH": str(db_path),
            "YT_CLIENT_ID": "test-client-id",
            "YT_CLIENT_SECRET": "test-client-secret",
            "YOUTUBE_CLIENT_FACTORY": factory or (lambda: fake),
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


def _seed(app: Flask, fake: FakeYouTubeAPI) -> None:
    """Three videos across two playlists, synced into the local database."""
    fake.add_playlist("p1", "One")
    fake.add_playlist("p2", "Two")
    for video_id in ("v1", "v2", "v3"):
        fake.add_video(video_id)
    fake.set_playlist_items("p1", ["v1", "v2", "v3"])
    fake.set_playlist_items("p2", ["v2"])
    with app.app_context():
        sync.sync_all(fake)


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


def _notes(db_path: Path) -> list[sqlite3.Row]:
    with closing(db.connect(db_path)) as conn:
        return list(conn.execute("SELECT * FROM notes ORDER BY video_id"))


def _fts_matches(db_path: Path, term: str) -> list[str]:
    with closing(db.connect(db_path)) as conn:
        rows = conn.execute(
            """
            SELECT v.id
            FROM videos_fts AS f
            JOIN videos AS v ON v.rowid = f.rowid
            WHERE videos_fts MATCH ?
            """,
            (term,),
        )
        return [row["id"] for row in rows]


def _assert_utc_timestamp(value: str) -> None:
    assert datetime.fromisoformat(value).utcoffset() == timedelta(0)


def test_get_note_is_empty_for_an_untouched_video(
    app: Flask,
    client: FlaskClient,
    fake: FakeYouTubeAPI,
) -> None:
    _seed(app, fake)

    response = client.get("/api/videos/v1/note")

    assert response.status_code == 200
    assert response.get_json() == {"video_id": "v1", "note": None, "updated_at": None}


def test_put_creates_then_updates_and_get_reads_it_back(
    app: Flask,
    client: FlaskClient,
    db_path: Path,
    fake: FakeYouTubeAPI,
) -> None:
    _seed(app, fake)

    created = client.put("/api/videos/v1/note", json={"note": "watch this again"})

    assert created.status_code == 200
    first = created.get_json()
    assert first["video_id"] == "v1"
    assert first["note"] == "watch this again"
    _assert_utc_timestamp(first["updated_at"])

    updated = client.put("/api/videos/v1/note", json={"note": "actually a gem"})

    assert updated.status_code == 200
    second = updated.get_json()
    assert second["note"] == "actually a gem"
    assert second["updated_at"] >= first["updated_at"]

    fetched = client.get("/api/videos/v1/note")
    assert fetched.status_code == 200
    assert fetched.get_json() == second
    assert len(_notes(db_path)) == 1

    # Notes are per video, so another tracked video stays untouched.
    assert client.get("/api/videos/v2/note").get_json()["note"] is None


def test_note_length_validation(
    app: Flask,
    client: FlaskClient,
    db_path: Path,
    fake: FakeYouTubeAPI,
) -> None:
    _seed(app, fake)

    rejected = client.put("/api/videos/v1/note", json={"note": "x" * 1001})

    assert rejected.status_code == 422
    assert "1000" in json.dumps(rejected.get_json())
    assert _notes(db_path) == []

    accepted = client.put("/api/videos/v1/note", json={"note": "x" * 1000})

    assert accepted.status_code == 200
    assert accepted.get_json()["note"] == "x" * 1000

    empty = client.put("/api/videos/v1/note", json={"note": ""})

    assert empty.status_code == 200
    assert empty.get_json()["note"] == ""


@pytest.mark.parametrize(
    ("method", "body"),
    (("get", None), ("put", {"note": "orphan note"})),
)
def test_unknown_video_returns_structured_404(
    app: Flask,
    client: FlaskClient,
    db_path: Path,
    fake: FakeYouTubeAPI,
    method: str,
    body: dict[str, str] | None,
) -> None:
    _seed(app, fake)

    response = (
        getattr(client, method)("/api/videos/missing/note", json=body)
        if body is not None
        else getattr(client, method)("/api/videos/missing/note")
    )

    assert response.status_code == 404
    assert response.get_json()["error"] == "not_found"
    assert _notes(db_path) == []


def test_note_survives_a_sync_that_marks_the_video_unavailable(
    app: Flask,
    client: FlaskClient,
    db_path: Path,
    fake: FakeYouTubeAPI,
) -> None:
    _seed(app, fake)
    client.put("/api/videos/v1/note", json={"note": "deep cut"})

    fake.delete_video("v1")
    with app.app_context():
        summary = sync.sync_all(fake)

    assert summary["videos_unavailable"] == 1
    assert _videos(db_path)["v1"] == "unavailable"
    assert all(video_id != "v1" for _, video_id, _ in _memberships(db_path))
    assert _fts_matches(db_path, "deep") == ["v1"]

    body = client.get("/api/videos/v1/note").get_json()
    assert body["video_id"] == "v1"
    assert body["note"] == "deep cut"
    assert body["updated_at"] is not None


def test_note_survives_copy_move_and_removing_every_membership(
    app: Flask,
    client: FlaskClient,
    db_path: Path,
    fake: FakeYouTubeAPI,
) -> None:
    _seed(app, fake)
    client.put("/api/videos/v1/note", json={"note": "carry me"})

    copied = client.post("/api/videos/v1/copy", json={"to_playlist_id": "p2"})
    assert copied.status_code == 200
    assert client.get("/api/videos/v1/note").get_json()["note"] == "carry me"

    moved = client.post(
        "/api/videos/v1/move",
        json={"from_playlist_id": "p1", "to_playlist_id": "p2"},
    )
    assert moved.status_code == 200
    assert moved.get_json()["playlist_ids"] == ["p2"]
    assert client.get("/api/videos/v1/note").get_json()["note"] == "carry me"

    removed = client.delete("/api/playlists/p2/videos/v1")

    assert removed.status_code == 200
    assert removed.get_json()["playlist_ids"] == []
    assert all(video_id != "v1" for _, video_id, _ in _memberships(db_path))
    assert _videos(db_path)["v1"] == "available"
    body = client.get("/api/videos/v1/note").get_json()
    assert body["note"] == "carry me"
    assert body["updated_at"] is not None


def test_note_edit_is_immediately_searchable(
    app: Flask,
    client: FlaskClient,
    db_path: Path,
    fake: FakeYouTubeAPI,
) -> None:
    _seed(app, fake)

    client.put("/api/videos/v1/note", json={"note": "whiskered gem"})
    assert _fts_matches(db_path, "whiskered") == ["v1"]

    client.put("/api/videos/v1/note", json={"note": "replaced remark"})
    assert _fts_matches(db_path, "whiskered") == []
    assert _fts_matches(db_path, "replaced") == ["v1"]

    cleared = client.put("/api/videos/v1/note", json={"note": ""})

    assert cleared.status_code == 200
    assert cleared.get_json()["note"] == ""
    assert _fts_matches(db_path, "replaced") == []


def test_note_routes_work_without_oauth_and_never_call_youtube(
    db_path: Path,
    fake: FakeYouTubeAPI,
) -> None:
    def explode() -> FakeYouTubeAPI:
        raise AssertionError("note routes must never build a YouTube client")

    app = _make_app(db_path, fake, authenticated=False, factory=explode)
    _seed(app, fake)
    with app.app_context():
        assert auth.get_refresh_token() is None
    client = app.test_client()

    created = client.put("/api/videos/v1/note", json={"note": "local only"})
    fetched = client.get("/api/videos/v1/note")
    missing = client.get("/api/videos/missing/note")

    assert created.status_code == 200
    assert created.get_json()["note"] == "local only"
    assert fetched.status_code == 200
    assert fetched.get_json()["note"] == "local only"
    assert missing.status_code == 404
    assert missing.get_json()["error"] == "not_found"
