"""Tests for ``GET /api/search`` (Flask test client, temp database, no network)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from flask import Flask
from flask.testing import FlaskClient

from app import create_app, db

#: Videos seeded for every search test. ``v4`` belongs to no playlist.
VIDEOS = [
    ("v1", "Beetle documentary", "Nature Channel", 3600, "available"),
    ("v2", "Cooking pasta", "Chef Beetle", 900, "available"),
    ("v3", "Old tape", "Archive", 120, "unavailable"),
    ("v4", "Gardening basics", "Green Thumb", 600, "available"),
]

#: Notes seeded for every search test; ``v2`` deliberately has none.
NOTES = [
    ("v1", "great macro shots"),
    ("v3", "beetroot harvesting"),
    ("v4", "garden tips"),
]

#: ``v1`` is in both playlists, which is what the membership list must show.
MEMBERSHIPS = [
    ("p1", "v1", 0),
    ("p1", "v2", 1),
    ("p2", "v1", 0),
    ("p2", "v3", 1),
]


@pytest.fixture
def app(db_path: Path) -> Flask:
    """A fresh app; search must work without saving a refresh token."""
    return create_app({"TESTING": True, "DATABASE_PATH": str(db_path)})


@pytest.fixture
def client(app: Flask) -> FlaskClient:
    return app.test_client()


@pytest.fixture
def seeded(app: Flask) -> Flask:
    """Insert videos, notes and memberships directly (triggers feed FTS)."""
    with app.app_context():
        conn = db.get_db()
        conn.executemany(
            "INSERT INTO videos (id, title, channel, duration, status) VALUES (?, ?, ?, ?, ?)",
            VIDEOS,
        )
        conn.executemany(
            "INSERT INTO playlists (id, title) VALUES (?, ?)",
            [("p1", "One"), ("p2", "Two")],
        )
        conn.executemany(
            "INSERT INTO playlist_videos (playlist_id, video_id, position) VALUES (?, ?, ?)",
            MEMBERSHIPS,
        )
        conn.executemany("INSERT INTO notes (video_id, note) VALUES (?, ?)", NOTES)
        conn.commit()
    return app


def _search(client: FlaskClient, **params: Any) -> dict[str, Any]:
    response = client.get("/api/search", query_string=params)
    assert response.status_code == 200, response.get_data(as_text=True)
    return response.get_json()


def _ids(payload: dict[str, Any]) -> list[str]:
    return [video["id"] for video in payload["videos"]]


def _by_id(payload: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {video["id"]: video for video in payload["videos"]}


def test_q_matches_title_channel_and_note(
    client: FlaskClient,
    seeded: Flask,
) -> None:
    assert _ids(_search(client, q="documentary")) == ["v1"]
    assert _ids(_search(client, q="chef")) == ["v2"]
    assert _ids(_search(client, q="beetroot")) == ["v3"]


def test_q_uses_prefix_matching(client: FlaskClient, seeded: Flask) -> None:
    payload = _search(client, q="beet")

    # Title (Beetle), channel (Chef Beetle) and note (beetroot) all prefix-match.
    assert set(_ids(payload)) == {"v1", "v2", "v3"}
    assert payload["count"] == 3


def test_q_is_case_insensitive(client: FlaskClient, seeded: Flask) -> None:
    assert set(_ids(_search(client, q="BEETLE"))) == {"v1", "v2"}
    assert set(_ids(_search(client, q="BeEtRoOt"))) == {"v3"}


@pytest.mark.parametrize(
    "q",
    ['"', "*", "-", "OR", 'beet" OR *', '"*"', "title:foo", "NEAR(", "a-b", "'"],
)
def test_fts_dangerous_input_does_not_error(
    client: FlaskClient,
    seeded: Flask,
    q: str,
) -> None:
    response = client.get("/api/search", query_string={"q": q})

    assert response.status_code == 200, response.get_data(as_text=True)


def test_filter_by_playlist_id(client: FlaskClient, seeded: Flask) -> None:
    payload = _search(client, playlist_id="p2")

    assert set(_ids(payload)) == {"v1", "v3"}
    assert payload["count"] == 2


def test_filter_by_has_note_true_and_false(client: FlaskClient, seeded: Flask) -> None:
    with_note = _search(client, has_note="true")
    without_note = _search(client, has_note="false")

    assert set(_ids(with_note)) == {"v1", "v3", "v4"}
    assert _ids(without_note) == ["v2"]


def test_filter_by_status(client: FlaskClient, seeded: Flask) -> None:
    payload = _search(client, status="unavailable")

    assert _ids(payload) == ["v3"]
    assert payload["videos"][0]["status"] == "unavailable"

    available = _search(client, status="available")

    assert set(_ids(available)) == {"v1", "v2", "v4"}


def test_filters_combine_with_q(client: FlaskClient, seeded: Flask) -> None:
    # "beet" matches v1, v2 and v3; p1 drops v3 and has_note drops v2.
    payload = _search(client, q="beet", playlist_id="p1", has_note="true")

    assert _ids(payload) == ["v1"]
    assert payload["count"] == 1


def test_all_filters_combine_with_q(client: FlaskClient, seeded: Flask) -> None:
    payload = _search(
        client,
        q="beet",
        playlist_id="p2",
        has_note="true",
        status="unavailable",
    )

    assert _ids(payload) == ["v3"]
    assert payload["count"] == 1


def test_results_include_note_and_every_playlist_membership(
    client: FlaskClient,
    seeded: Flask,
) -> None:
    video = _by_id(_search(client, q="beetle"))["v1"]

    assert video["note"] == "great macro shots"
    assert video["playlist_ids"] == ["p1", "p2"]
    assert video["title"] == "Beetle documentary"
    assert video["channel"] == "Nature Channel"
    assert video["duration"] == 3600
    assert video["status"] == "available"
    assert video["watch_url"] == "https://www.youtube.com/watch?v=v1"
    assert video["thumbnail_url"] == "https://i.ytimg.com/vi/v1/mqdefault.jpg"


def test_video_without_note_still_returns(client: FlaskClient, seeded: Flask) -> None:
    video = _by_id(_search(client, q="pasta"))["v2"]

    assert video["note"] is None
    assert video["note_updated_at"] is None


def test_video_without_a_playlist_has_an_empty_membership_list(
    client: FlaskClient,
    seeded: Flask,
) -> None:
    video = _by_id(_search(client, q="gardening"))["v4"]

    assert video["playlist_ids"] == []


def test_empty_q_with_filters(client: FlaskClient, seeded: Flask) -> None:
    payload = _search(client, q="", status="unavailable")

    assert _ids(payload) == ["v3"]


def test_empty_q_without_filters_returns_all_videos(
    client: FlaskClient,
    seeded: Flask,
) -> None:
    payload = _search(client)

    assert payload["count"] == len(VIDEOS)
    assert set(_ids(payload)) == {video[0] for video in VIDEOS}


def test_punctuation_only_q_is_treated_as_no_text_filter(
    client: FlaskClient,
    seeded: Flask,
) -> None:
    payload = _search(client, q='"*--')

    assert payload["count"] == len(VIDEOS)


def test_limit_and_offset_page_items_but_count_all_matches(
    client: FlaskClient,
    seeded: Flask,
) -> None:
    # Title order: Beetle documentary, Cooking pasta, Gardening basics, Old tape.
    payload = _search(client, limit=1, offset=1)

    assert payload["count"] == len(VIDEOS)
    assert _ids(payload) == ["v2"]


def test_unknown_status_is_rejected(client: FlaskClient, seeded: Flask) -> None:
    response = client.get("/api/search", query_string={"status": "deleted"})

    assert response.status_code == 422


def test_search_is_local_only_and_needs_no_refresh_token(
    app: Flask,
    client: FlaskClient,
) -> None:
    with app.app_context():
        refreshed = db.get_db().execute("SELECT count(*) FROM auth").fetchone()[0]
    assert refreshed == 0

    assert client.get("/api/search").status_code == 200


def test_note_edits_are_searchable_immediately(
    client: FlaskClient,
    seeded: Flask,
) -> None:
    response = client.put("/api/videos/v2/note", json={"note": "beetle recipe"})

    assert response.status_code == 200
    assert _ids(_search(client, q="beetle")) == ["v1", "v2"]
