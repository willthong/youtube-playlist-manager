"""Tests for copy/move/remove/reorder membership endpoints (fake YouTube)."""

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


def _note(db_path: Path, video_id: str) -> sqlite3.Row | None:
    with closing(db.connect(db_path)) as conn:
        return conn.execute("SELECT * FROM notes WHERE video_id = ?", (video_id,)).fetchone()


def _add_note(app: Flask, video_id: str, note: str) -> None:
    with app.app_context():
        conn = db.get_db()
        conn.execute(
            "INSERT INTO notes (video_id, note, updated_at) VALUES (?, ?, ?)",
            (video_id, note, "2024-05-05T00:00:00+00:00"),
        )
        conn.commit()


def test_copy_adds_destination_and_leaves_source_intact(
    app: Flask,
    client: FlaskClient,
    db_path: Path,
    fake: FakeYouTubeAPI,
) -> None:
    _seed(app, fake)

    response = client.post("/api/videos/v1/copy", json={"to_playlist_id": "p2"})

    assert response.status_code == 200
    body = response.get_json()
    assert body["video_id"] == "v1"
    assert body["playlist_id"] == "p2"
    assert body["position"] == 1
    assert body["playlist_ids"] == ["p1", "p2"]
    assert fake.items["p1"] == ["v1", "v2", "v3"]
    assert fake.items["p2"] == ["v2", "v1"]
    assert fake.inserted_items == [("p2", "v1")]
    assert _memberships(db_path) == [
        ("p1", "v1", 0),
        ("p1", "v2", 1),
        ("p1", "v3", 2),
        ("p2", "v2", 0),
        ("p2", "v1", 1),
    ]


def test_copy_to_existing_membership_is_idempotent(
    app: Flask,
    client: FlaskClient,
    db_path: Path,
    fake: FakeYouTubeAPI,
) -> None:
    _seed(app, fake)

    response = client.post("/api/videos/v1/copy", json={"to_playlist_id": "p1"})

    assert response.status_code == 200
    assert response.get_json()["playlist_ids"] == ["p1"]
    assert fake.inserted_items == []
    assert fake.items["p1"] == ["v1", "v2", "v3"]
    assert _memberships(db_path).count(("p1", "v1", 0)) == 1


def test_copy_failure_returns_502_and_leaves_local_state_unchanged(
    app: Flask,
    client: FlaskClient,
    db_path: Path,
    fake: FakeYouTubeAPI,
    youtube_http_error: Callable[..., HttpError],
) -> None:
    _seed(app, fake)
    before_memberships = _memberships(db_path)
    before_items = {playlist_id: list(ids) for playlist_id, ids in fake.items.items()}
    fake.insert_item_error = youtube_http_error(503, "insert failed")

    response = client.post("/api/videos/v1/copy", json={"to_playlist_id": "p2"})

    assert response.status_code == 502
    body = response.get_json()
    assert body["error"] == "youtube_error"
    assert body["message"] == "YouTube rejected the request: insert failed"
    assert body["details"]["status"] == 503
    assert _memberships(db_path) == before_memberships
    assert fake.items == before_items


def test_copy_quota_failure_returns_502_and_leaves_local_state_unchanged(
    app: Flask,
    client: FlaskClient,
    db_path: Path,
    fake: FakeYouTubeAPI,
    youtube_http_error: Callable[..., HttpError],
) -> None:
    _seed(app, fake)
    before_memberships = _memberships(db_path)
    before_items = {playlist_id: list(ids) for playlist_id, ids in fake.items.items()}
    fake.insert_item_error = youtube_http_error(
        403,
        "quota exceeded",
        youtube_reason="quotaExceeded",
        youtube_status="RESOURCE_EXHAUSTED",
    )

    response = client.post("/api/videos/v1/copy", json={"to_playlist_id": "p2"})

    assert response.status_code == 502
    body = response.get_json()
    assert body["error"] == "youtube_error"
    assert "quota" in body["message"].lower()
    assert body["details"]["quota"] is True
    assert _memberships(db_path) == before_memberships
    assert fake.items == before_items


def test_move_inserts_then_deletes_on_both_sides(
    app: Flask,
    client: FlaskClient,
    db_path: Path,
    fake: FakeYouTubeAPI,
) -> None:
    _seed(app, fake)

    response = client.post(
        "/api/videos/v1/move",
        json={"from_playlist_id": "p1", "to_playlist_id": "p2"},
    )

    assert response.status_code == 200
    body = response.get_json()
    assert body["video_id"] == "v1"
    assert body["from_playlist_id"] == "p1"
    assert body["to_playlist_id"] == "p2"
    assert body["position"] == 1
    assert body["playlist_ids"] == ["p2"]
    assert fake.items["p1"] == ["v2", "v3"]
    assert fake.items["p2"] == ["v2", "v1"]
    assert _memberships(db_path) == [
        ("p1", "v2", 0),
        ("p1", "v3", 1),
        ("p2", "v2", 0),
        ("p2", "v1", 1),
    ]


def test_move_destination_insert_failure_leaves_everything_unchanged(
    app: Flask,
    client: FlaskClient,
    db_path: Path,
    fake: FakeYouTubeAPI,
    youtube_http_error: Callable[..., HttpError],
) -> None:
    _seed(app, fake)
    before_memberships = _memberships(db_path)
    before_items = {playlist_id: list(ids) for playlist_id, ids in fake.items.items()}
    fake.insert_item_error = youtube_http_error(503, "insert failed")

    response = client.post(
        "/api/videos/v1/move",
        json={"from_playlist_id": "p1", "to_playlist_id": "p2"},
    )

    assert response.status_code == 502
    body = response.get_json()
    assert body["error"] == "youtube_error"
    assert body["details"]["status"] == 503
    assert _memberships(db_path) == before_memberships
    assert fake.items == before_items
    assert fake.deleted_items == []


def test_move_quota_failure_leaves_everything_unchanged(
    app: Flask,
    client: FlaskClient,
    db_path: Path,
    fake: FakeYouTubeAPI,
    youtube_http_error: Callable[..., HttpError],
) -> None:
    _seed(app, fake)
    before_memberships = _memberships(db_path)
    before_items = {playlist_id: list(ids) for playlist_id, ids in fake.items.items()}
    fake.insert_item_error = youtube_http_error(
        403,
        "quota exceeded",
        youtube_reason="quotaExceeded",
        youtube_status="RESOURCE_EXHAUSTED",
    )

    response = client.post(
        "/api/videos/v1/move",
        json={"from_playlist_id": "p1", "to_playlist_id": "p2"},
    )

    assert response.status_code == 502
    body = response.get_json()
    assert body["error"] == "youtube_error"
    assert "quota" in body["message"].lower()
    assert body["details"]["quota"] is True
    assert _memberships(db_path) == before_memberships
    assert fake.items == before_items
    assert fake.deleted_items == []


def test_move_source_delete_failure_compensates_destination(
    app: Flask,
    client: FlaskClient,
    db_path: Path,
    fake: FakeYouTubeAPI,
    youtube_http_error: Callable[..., HttpError],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed(app, fake)
    before_memberships = _memberships(db_path)
    real_delete = fake.delete_playlist_item
    calls: list[tuple[str, str]] = []

    def flaky_delete(playlist_id: str, video_id: str) -> None:
        calls.append((playlist_id, video_id))
        if len(calls) == 1:
            raise youtube_http_error(500, "delete failed")
        real_delete(playlist_id, video_id)

    monkeypatch.setattr(fake, "delete_playlist_item", flaky_delete)

    response = client.post(
        "/api/videos/v1/move",
        json={"from_playlist_id": "p1", "to_playlist_id": "p2"},
    )

    assert response.status_code == 502
    assert response.get_json()["error"] == "youtube_error"
    # The destination insert succeeded, then the source delete failed, so the
    # compensating delete removed the destination copy again.
    assert calls == [("p1", "v1"), ("p2", "v1")]
    assert fake.items["p1"] == ["v1", "v2", "v3"]
    assert fake.items["p2"] == ["v2"]
    assert _memberships(db_path) == before_memberships


def test_move_reports_structured_502_when_destination_rollback_also_fails(
    app: Flask,
    client: FlaskClient,
    db_path: Path,
    fake: FakeYouTubeAPI,
    youtube_http_error: Callable[..., HttpError],
) -> None:
    _seed(app, fake)
    before_memberships = _memberships(db_path)
    fake.delete_item_error = youtube_http_error(500, "delete failed")

    response = client.post(
        "/api/videos/v1/move",
        json={"from_playlist_id": "p1", "to_playlist_id": "p2"},
    )

    assert response.status_code == 502
    body = response.get_json()
    assert body["error"] == "youtube_error"
    assert body["details"]["status"] == 500
    assert body["details"]["rollback"]["error"] == "destination_delete_failed"
    assert _memberships(db_path) == before_memberships


def test_move_to_playlist_that_already_contains_video_skips_insert(
    app: Flask,
    client: FlaskClient,
    db_path: Path,
    fake: FakeYouTubeAPI,
) -> None:
    _seed(app, fake)

    response = client.post(
        "/api/videos/v2/move",
        json={"from_playlist_id": "p1", "to_playlist_id": "p2"},
    )

    assert response.status_code == 200
    assert fake.inserted_items == []
    assert fake.items["p1"] == ["v1", "v3"]
    assert fake.items["p2"] == ["v2"]
    assert _memberships(db_path) == [
        ("p1", "v1", 0),
        ("p1", "v3", 1),
        ("p2", "v2", 0),
    ]


def test_remove_membership_keeps_video_and_note(
    app: Flask,
    client: FlaskClient,
    db_path: Path,
    fake: FakeYouTubeAPI,
) -> None:
    _seed(app, fake)
    _add_note(app, "v2", "keep this note")

    response = client.delete("/api/playlists/p1/videos/v2")

    assert response.status_code == 200
    body = response.get_json()
    assert body["video_id"] == "v2"
    assert body["playlist_id"] == "p1"
    assert body["playlist_ids"] == ["p2"]
    assert body["removed"] is True
    assert fake.items["p1"] == ["v1", "v3"]
    assert _memberships(db_path) == [
        ("p1", "v1", 0),
        ("p1", "v3", 1),
        ("p2", "v2", 0),
    ]
    assert _videos(db_path)["v2"] == "available"
    assert _note(db_path, "v2")["note"] == "keep this note"


def test_remove_failure_returns_502_and_keeps_membership(
    app: Flask,
    client: FlaskClient,
    db_path: Path,
    fake: FakeYouTubeAPI,
    youtube_http_error: Callable[..., HttpError],
) -> None:
    _seed(app, fake)
    before = _memberships(db_path)
    fake.delete_item_error = youtube_http_error(500, "cannot remove")

    response = client.delete("/api/playlists/p1/videos/v2")

    assert response.status_code == 502
    assert response.get_json()["error"] == "youtube_error"
    assert _memberships(db_path) == before
    assert fake.items["p1"] == ["v1", "v2", "v3"]


def test_remove_quota_failure_returns_502_and_keeps_membership(
    app: Flask,
    client: FlaskClient,
    db_path: Path,
    fake: FakeYouTubeAPI,
    youtube_http_error: Callable[..., HttpError],
) -> None:
    _seed(app, fake)
    before = _memberships(db_path)
    fake.delete_item_error = youtube_http_error(
        403,
        "quota exceeded",
        youtube_reason="quotaExceeded",
        youtube_status="RESOURCE_EXHAUSTED",
    )

    response = client.delete("/api/playlists/p1/videos/v2")

    assert response.status_code == 502
    body = response.get_json()
    assert body["error"] == "youtube_error"
    assert "quota" in body["message"].lower()
    assert body["details"]["quota"] is True
    assert _memberships(db_path) == before
    assert fake.items["p1"] == ["v1", "v2", "v3"]


def test_reorder_updates_positions_on_both_sides(
    app: Flask,
    client: FlaskClient,
    db_path: Path,
    fake: FakeYouTubeAPI,
) -> None:
    _seed(app, fake)

    response = client.patch("/api/playlists/p1/videos/v3", json={"position": 0})

    assert response.status_code == 200
    body = response.get_json()
    assert body["video_id"] == "v3"
    assert body["playlist_id"] == "p1"
    assert body["position"] == 0
    assert fake.items["p1"] == ["v3", "v1", "v2"]
    assert _memberships(db_path) == [
        ("p1", "v3", 0),
        ("p1", "v1", 1),
        ("p1", "v2", 2),
        ("p2", "v2", 0),
    ]
    assert fake.updated_items == [("p1", "v3", 0)]


def test_reorder_quota_failure_returns_502_and_keeps_positions(
    app: Flask,
    client: FlaskClient,
    db_path: Path,
    fake: FakeYouTubeAPI,
    youtube_http_error: Callable[..., HttpError],
) -> None:
    _seed(app, fake)
    before = _memberships(db_path)
    fake.update_item_error = youtube_http_error(
        403,
        "quota exceeded",
        youtube_reason="quotaExceeded",
        youtube_status="RESOURCE_EXHAUSTED",
    )

    response = client.patch("/api/playlists/p1/videos/v3", json={"position": 0})

    assert response.status_code == 502
    body = response.get_json()
    assert body["error"] == "youtube_error"
    assert "quota" in body["message"].lower()
    assert body["details"]["quota"] is True
    assert _memberships(db_path) == before
    assert fake.items["p1"] == ["v1", "v2", "v3"]


def test_reorder_failure_returns_502_and_keeps_positions(
    app: Flask,
    client: FlaskClient,
    db_path: Path,
    fake: FakeYouTubeAPI,
    youtube_http_error: Callable[..., HttpError],
) -> None:
    _seed(app, fake)
    before = _memberships(db_path)
    fake.update_item_error = youtube_http_error(500, "cannot reorder")

    response = client.patch("/api/playlists/p1/videos/v3", json={"position": 0})

    assert response.status_code == 502
    assert response.get_json()["error"] == "youtube_error"
    assert _memberships(db_path) == before
    assert fake.items["p1"] == ["v1", "v2", "v3"]


@pytest.mark.parametrize(
    ("method", "path", "body"),
    (
        ("post", "/api/videos/missing/copy", {"to_playlist_id": "p1"}),
        ("post", "/api/videos/v1/copy", {"to_playlist_id": "missing"}),
        (
            "post",
            "/api/videos/missing/move",
            {"from_playlist_id": "p1", "to_playlist_id": "p2"},
        ),
        (
            "post",
            "/api/videos/v3/move",
            {"from_playlist_id": "p2", "to_playlist_id": "p1"},
        ),
        ("delete", "/api/playlists/p1/videos/missing", None),
        ("patch", "/api/playlists/p1/videos/missing", {"position": 0}),
        ("patch", "/api/playlists/p2/videos/v1", {"position": 0}),
    ),
)
def test_unknown_video_playlist_or_membership_returns_404(
    app: Flask,
    client: FlaskClient,
    fake: FakeYouTubeAPI,
    method: str,
    path: str,
    body: dict[str, object] | None,
) -> None:
    _seed(app, fake)

    response = (
        getattr(client, method)(path, json=body)
        if body is not None
        else getattr(client, method)(path)
    )

    assert response.status_code == 404
    assert response.get_json()["error"] == "not_found"
    assert fake.inserted_items == []
    assert fake.deleted_items == []
    assert fake.updated_items == []


@pytest.mark.parametrize(
    ("method", "path", "body"),
    (
        ("post", "/api/videos/v1/copy", {}),
        ("post", "/api/videos/v1/copy", {"to_playlist_id": ""}),
        ("post", "/api/videos/v1/move", {"from_playlist_id": "p1"}),
        ("patch", "/api/playlists/p1/videos/v1", {"position": -1}),
        ("patch", "/api/playlists/p1/videos/v1", {}),
    ),
)
def test_schema_invalid_membership_requests_return_422_without_side_effects(
    app: Flask,
    client: FlaskClient,
    db_path: Path,
    fake: FakeYouTubeAPI,
    method: str,
    path: str,
    body: dict[str, object],
) -> None:
    _seed(app, fake)
    before = _memberships(db_path)

    response = getattr(client, method)(path, json=body)

    assert response.status_code == 422
    assert _memberships(db_path) == before
    assert fake.inserted_items == []
    assert fake.deleted_items == []
    assert fake.updated_items == []


def test_move_to_the_same_playlist_returns_structured_422(
    app: Flask,
    client: FlaskClient,
    db_path: Path,
    fake: FakeYouTubeAPI,
) -> None:
    _seed(app, fake)
    before = _memberships(db_path)

    response = client.post(
        "/api/videos/v1/move",
        json={"from_playlist_id": "p1", "to_playlist_id": "p1"},
    )

    assert response.status_code == 422
    assert response.get_json()["error"] == "invalid_request"
    assert _memberships(db_path) == before
    assert fake.inserted_items == []
    assert fake.deleted_items == []


def test_membership_api_without_stored_token_returns_structured_401(
    db_path: Path,
    fake: FakeYouTubeAPI,
) -> None:
    client = _make_app(db_path, fake, authenticated=False).test_client()

    requests = (
        client.post("/api/videos/v1/copy", json={"to_playlist_id": "p1"}),
        client.post(
            "/api/videos/v1/move",
            json={"from_playlist_id": "p1", "to_playlist_id": "p2"},
        ),
        client.delete("/api/playlists/p1/videos/v1"),
        client.patch("/api/playlists/p1/videos/v1", json={"position": 0}),
    )

    for response in requests:
        assert response.status_code == 401
        body = response.get_json()
        assert body["error"] == "unauthorized"
        assert body["message"]
    assert fake.inserted_items == []
    assert fake.deleted_items == []
    assert fake.updated_items == []
