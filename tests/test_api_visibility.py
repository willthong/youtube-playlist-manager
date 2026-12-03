"""Tests for the local-only playlist visibility endpoint."""

from __future__ import annotations

from contextlib import closing
from pathlib import Path

import pytest
from flask import Flask
from flask.testing import FlaskClient

from app import create_app, db
from tests.fake_youtube import FakeYouTubeAPI


@pytest.fixture
def fake() -> FakeYouTubeAPI:
    return FakeYouTubeAPI()


@pytest.fixture
def app(db_path: Path, fake: FakeYouTubeAPI) -> Flask:
    # Deliberately no stored refresh token: hiding is a local preference and
    # must work without OAuth consent.
    return create_app(
        {
            "TESTING": True,
            "DATABASE_PATH": str(db_path),
            "YT_CLIENT_ID": "test-client-id",
            "YT_CLIENT_SECRET": "test-client-secret",
            "YOUTUBE_CLIENT_FACTORY": lambda: fake,
        }
    )


@pytest.fixture
def client(app: Flask) -> FlaskClient:
    return app.test_client()


def _seed_playlist(app: Flask, playlist_id: str, title: str) -> None:
    with app.app_context():
        conn = db.get_db()
        conn.execute(
            "INSERT INTO playlists (id, title, published_at) VALUES (?, ?, ?)",
            (playlist_id, title, "2024-01-01T00:00:00Z"),
        )
        conn.commit()


def _hidden(db_path: Path, playlist_id: str) -> int:
    with closing(db.connect(db_path)) as conn:
        row = conn.execute("SELECT hidden FROM playlists WHERE id = ?", (playlist_id,)).fetchone()
        assert row is not None
        return int(row["hidden"])


def test_hide_and_unhide_persist_without_touching_youtube(
    app: Flask,
    client: FlaskClient,
    db_path: Path,
    fake: FakeYouTubeAPI,
) -> None:
    _seed_playlist(app, "p1", "Roadtrip")
    fake.add_playlist("p1", "Roadtrip")

    hidden = client.put("/api/playlists/p1/hidden", json={"hidden": True})

    assert hidden.status_code == 200
    assert hidden.get_json() == {"id": "p1", "hidden": True}
    assert _hidden(db_path, "p1") == 1
    assert fake.playlist_requests == 0
    assert fake.created_titles == []
    assert fake.deleted_playlist_ids == []

    shown = client.put("/api/playlists/p1/hidden", json={"hidden": False})

    assert shown.status_code == 200
    assert shown.get_json() == {"id": "p1", "hidden": False}
    assert _hidden(db_path, "p1") == 0
    assert fake.playlist_requests == 0


def test_unknown_playlist_returns_structured_404(
    client: FlaskClient,
    fake: FakeYouTubeAPI,
) -> None:
    response = client.put("/api/playlists/missing/hidden", json={"hidden": True})

    assert response.status_code == 404
    assert response.get_json()["error"] == "not_found"
    assert fake.playlist_requests == 0


def test_visibility_body_is_validated(
    app: Flask,
    client: FlaskClient,
    db_path: Path,
) -> None:
    _seed_playlist(app, "p1", "Roadtrip")

    response = client.put("/api/playlists/p1/hidden", json={})

    assert response.status_code == 422
    assert _hidden(db_path, "p1") == 0
