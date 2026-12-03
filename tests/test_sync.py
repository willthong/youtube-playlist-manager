"""Tests for the pull-and-reconcile sync engine (no network, fake client)."""

from __future__ import annotations

import json
import logging
import sqlite3
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from flask import Flask
from flask.testing import FlaskClient
from googleapiclient.errors import HttpError

from app import create_app, db, sync, youtube_client
from app.sync import LAST_SYNC_KEY, get_last_sync_at, sync_all
from app.youtube_api import PlaylistNotFoundError
from tests.fake_youtube import FakeYouTubeAPI


@pytest.fixture
def fake() -> FakeYouTubeAPI:
    """A scriptable in-memory YouTube."""
    return FakeYouTubeAPI()


def _playlists(conn: sqlite3.Connection) -> dict[str, str]:
    return {
        row["id"]: row["title"]
        for row in conn.execute("SELECT id, title FROM playlists ORDER BY id")
    }


def _memberships(conn: sqlite3.Connection) -> list[tuple[str, str, int]]:
    rows = conn.execute(
        """
        SELECT playlist_id, video_id, position FROM playlist_videos
        ORDER BY playlist_id, position, video_id
        """
    )
    return [(row["playlist_id"], row["video_id"], row["position"]) for row in rows]


def _video(conn: sqlite3.Connection, video_id: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM videos WHERE id = ?", (video_id,)).fetchone()


def _note(conn: sqlite3.Connection, video_id: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM notes WHERE video_id = ?", (video_id,)).fetchone()


def _add_note(conn: sqlite3.Connection, video_id: str, note: str) -> None:
    conn.execute(
        "INSERT INTO notes (video_id, note, updated_at) VALUES (?, ?, ?)",
        (video_id, note, "2024-05-05T00:00:00+00:00"),
    )
    conn.commit()


def _set_state(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        """
        INSERT INTO app_state (key, value) VALUES (?, ?)
        ON CONFLICT (key) DO UPDATE SET value = excluded.value
        """,
        (key, value),
    )
    conn.commit()


def test_only_private_playlists_are_imported(
    conn: sqlite3.Connection, fake: FakeYouTubeAPI
) -> None:
    for index, (pid, privacy) in enumerate(
        (("private", "private"), ("public", "public"), ("unlisted", "unlisted")), start=1
    ):
        fake.add_video(f"v{index}")
        fake.add_playlist(pid, pid.title(), privacy=privacy)
        fake.add_to_playlist(pid, f"v{index}")

    summary = sync_all(fake, conn=conn)

    assert _playlists(conn) == {"private": "Private"}
    assert _memberships(conn) == [("private", "v1", 0)]
    assert summary["playlists_added"] == 1
    assert summary["videos_added"] == 1
    # Ignored playlists are not even fetched.
    assert fake.item_requests == ["private"]


def test_playlist_flipped_to_public_is_removed_locally(
    conn: sqlite3.Connection, fake: FakeYouTubeAPI
) -> None:
    fake.add_video("v1")
    fake.add_playlist("p1", "Private")
    fake.add_to_playlist("p1", "v1")
    sync_all(fake, conn=conn)

    fake.playlists["p1"]["status"]["privacyStatus"] = "public"
    summary = sync_all(fake, conn=conn)

    assert _playlists(conn) == {}
    assert _memberships(conn) == []
    assert summary["playlists_removed"] == 1
    # The video is untouched because it still exists on YouTube.
    assert _video(conn, "v1")["status"] == "available"


def test_sync_preserves_the_local_hidden_flag(
    conn: sqlite3.Connection, fake: FakeYouTubeAPI
) -> None:
    fake.add_playlist("p1", "Mine")
    fake.add_video("v1")
    fake.add_to_playlist("p1", "v1")
    sync_all(fake, conn=conn)
    conn.execute("UPDATE playlists SET hidden = 1 WHERE id = 'p1'")
    conn.commit()

    fake.playlists["p1"]["snippet"]["title"] = "Renamed on YouTube"
    sync_all(fake, conn=conn)

    row = conn.execute("SELECT title, hidden FROM playlists WHERE id = 'p1'").fetchone()
    assert row["title"] == "Renamed on YouTube"
    assert row["hidden"] == 1


def test_video_added_directly_on_youtube_is_imported(
    conn: sqlite3.Connection, fake: FakeYouTubeAPI
) -> None:
    fake.add_playlist("p1", "Mine")
    fake.add_video("v1")
    fake.add_to_playlist("p1", "v1")
    sync_all(fake, conn=conn)

    fake.add_video("v2", title="New on YouTube", duration="PT2M3S")
    fake.add_to_playlist("p1", "v2")
    summary = sync_all(fake, conn=conn)

    assert summary["videos_added"] == 1
    assert summary["memberships_added"] == 1
    video = _video(conn, "v2")
    assert video["title"] == "New on YouTube"
    assert video["duration"] == 123
    assert video["status"] == "available"
    assert _memberships(conn) == [("p1", "v1", 0), ("p1", "v2", 1)]


def test_video_removed_from_a_playlist_is_mirrored(
    conn: sqlite3.Connection, fake: FakeYouTubeAPI
) -> None:
    fake.add_playlist("p1", "One")
    fake.add_playlist("p2", "Two")
    for video_id in ("v1", "v2"):
        fake.add_video(video_id)
    fake.set_playlist_items("p1", ["v1", "v2"])
    fake.set_playlist_items("p2", ["v1"])
    sync_all(fake, conn=conn)

    fake.remove_from_playlist("p1", "v1")
    summary = sync_all(fake, conn=conn)

    assert _memberships(conn) == [("p1", "v2", 0), ("p2", "v1", 0)]
    assert summary["memberships_removed"] == 1
    assert summary["videos_unavailable"] == 0
    assert _video(conn, "v1")["status"] == "available"


def test_video_removed_from_its_only_playlist_keeps_its_row(
    conn: sqlite3.Connection, fake: FakeYouTubeAPI
) -> None:
    fake.add_playlist("p1", "Mine")
    fake.add_video("v1", title="Still on YouTube")
    fake.add_to_playlist("p1", "v1")
    sync_all(fake, conn=conn)
    _add_note(conn, "v1", "keep this")

    fake.remove_from_playlist("p1", "v1")
    summary = sync_all(fake, conn=conn)

    assert _memberships(conn) == []
    assert summary["videos_unavailable"] == 0
    video = _video(conn, "v1")
    assert video["status"] == "available"
    assert video["title"] == "Still on YouTube"
    assert _note(conn, "v1")["note"] == "keep this"


def test_deleted_video_becomes_orphan_and_keeps_its_note(
    conn: sqlite3.Connection, fake: FakeYouTubeAPI
) -> None:
    fake.add_playlist("p1", "Mine")
    for video_id in ("v1", "v2"):
        fake.add_video(video_id)
    fake.set_playlist_items("p1", ["v1", "v2"])
    sync_all(fake, conn=conn)
    _add_note(conn, "v1", "a gem")

    fake.delete_video("v1")
    summary = sync_all(fake, conn=conn)

    assert _video(conn, "v1")["status"] == "unavailable"
    assert _video(conn, "v2")["status"] == "available"
    assert _memberships(conn) == [("p1", "v2", 0)]
    note = _note(conn, "v1")
    assert note is not None
    assert note["note"] == "a gem"
    assert summary["videos_unavailable"] == 1
    assert conn.execute("SELECT count(*) FROM videos").fetchone()[0] == 2


def test_video_made_private_is_unavailable_but_listed_in_playlist_items(
    conn: sqlite3.Connection, fake: FakeYouTubeAPI
) -> None:
    fake.add_playlist("p1", "Mine")
    fake.add_video("v1")
    fake.add_video("v2")
    fake.set_playlist_items("p1", ["v1", "v2"])
    sync_all(fake, conn=conn)
    _add_note(conn, "v1", "private now")

    # Private videos stay in playlistItems but vanish from videos.list.
    fake.delete_video("v1", keep_in_playlists=True)
    summary = sync_all(fake, conn=conn)

    assert _video(conn, "v1")["status"] == "unavailable"
    # YouTube still lists the private item, so v2 keeps its real position.
    assert _memberships(conn) == [("p1", "v2", 1)]
    assert _note(conn, "v1")["note"] == "private now"
    assert summary["videos_unavailable"] == 1


def test_deleted_playlist_removes_playlist_and_memberships_only(
    conn: sqlite3.Connection, fake: FakeYouTubeAPI
) -> None:
    fake.add_video("v1")
    fake.add_playlist("p1", "Doomed")
    fake.add_playlist("p2", "Survivor")
    fake.set_playlist_items("p1", ["v1"])
    fake.set_playlist_items("p2", ["v1"])
    sync_all(fake, conn=conn)
    _add_note(conn, "v1", "still here")

    fake.delete_playlist("p1")
    summary = sync_all(fake, conn=conn)

    assert _playlists(conn) == {"p2": "Survivor"}
    assert _memberships(conn) == [("p2", "v1", 0)]
    assert _video(conn, "v1")["status"] == "available"
    assert _note(conn, "v1")["note"] == "still here"
    assert summary["playlists_removed"] == 1
    assert summary["memberships_removed"] == 1


def test_unreadable_playlist_is_skipped_without_failing_the_sync(
    conn: sqlite3.Connection, fake: FakeYouTubeAPI
) -> None:
    # ``playlists.list(mine=true)`` returns system playlists such as Watch later,
    # but ``playlistItems.list`` rejects them with 404 playlistNotFound.
    fake.add_playlist("WL", "Watch later")
    fake.add_playlist("p1", "Mine")
    fake.add_video("v1")
    fake.add_to_playlist("p1", "v1")
    fake.item_errors["WL"] = PlaylistNotFoundError("WL")

    summary = sync_all(fake, conn=conn)

    assert _playlists(conn) == {"p1": "Mine"}
    assert _memberships(conn) == [("p1", "v1", 0)]
    assert summary["playlists_added"] == 1
    assert summary["playlists_removed"] == 0


def test_playlist_that_becomes_unreadable_is_removed_locally(
    conn: sqlite3.Connection, fake: FakeYouTubeAPI
) -> None:
    fake.add_playlist("p1", "Mine")
    fake.add_video("v1")
    fake.add_to_playlist("p1", "v1")
    sync_all(fake, conn=conn)
    _add_note(conn, "v1", "still here")

    fake.item_errors["p1"] = PlaylistNotFoundError("p1")
    summary = sync_all(fake, conn=conn)

    assert _playlists(conn) == {}
    assert _memberships(conn) == []
    assert summary["playlists_removed"] == 1
    assert summary["memberships_removed"] == 1
    # The video and its note survive; only the playlist is gone.
    assert _video(conn, "v1")["status"] == "available"
    assert _note(conn, "v1")["note"] == "still here"


def test_other_playlist_read_errors_still_fail_the_sync(
    conn: sqlite3.Connection,
    fake: FakeYouTubeAPI,
    youtube_http_error: Callable[..., HttpError],
) -> None:
    fake.add_playlist("p1", "Mine")
    fake.item_errors["p1"] = youtube_http_error(503, "backend down")

    with pytest.raises(HttpError):
        sync_all(fake, conn=conn)

    assert _playlists(conn) == {}
    assert get_last_sync_at(conn) is None


def test_reorder_on_youtube_is_mirrored(conn: sqlite3.Connection, fake: FakeYouTubeAPI) -> None:
    fake.add_playlist("p1", "Mine")
    for video_id in ("v1", "v2", "v3"):
        fake.add_video(video_id)
    fake.set_playlist_items("p1", ["v1", "v2", "v3"])
    sync_all(fake, conn=conn)

    fake.set_playlist_items("p1", ["v3", "v1", "v2"])
    summary = sync_all(fake, conn=conn)

    assert _memberships(conn) == [("p1", "v3", 0), ("p1", "v1", 1), ("p1", "v2", 2)]
    assert summary["memberships_updated"] == 3
    assert summary["memberships_added"] == 0
    assert summary["memberships_removed"] == 0


def test_videos_are_fetched_in_batches_of_fifty(
    conn: sqlite3.Connection, fake: FakeYouTubeAPI
) -> None:
    fake.add_playlist("p1", "Bulk")
    video_ids = [f"v{index:03d}" for index in range(120)]
    for video_id in video_ids:
        fake.add_video(video_id)
    fake.set_playlist_items("p1", video_ids)

    summary = sync_all(fake, conn=conn)

    assert summary["videos_added"] == 120
    assert summary["memberships_added"] == 120
    assert [len(batch) for batch in fake.video_batches] == [50, 50, 20]
    assert [video_id for batch in fake.video_batches for video_id in batch] == video_ids
    assert conn.execute("SELECT count(*) FROM videos").fetchone()[0] == 120


def test_video_deleted_after_losing_its_last_membership_becomes_unavailable(
    conn: sqlite3.Connection, fake: FakeYouTubeAPI
) -> None:
    fake.add_playlist("p1", "Mine")
    fake.add_video("v1", title="Kept metadata")
    fake.add_to_playlist("p1", "v1")
    sync_all(fake, conn=conn)
    _add_note(conn, "v1", "remember me")

    fake.remove_from_playlist("p1", "v1")
    sync_all(fake, conn=conn)
    assert _video(conn, "v1")["status"] == "available"
    assert _memberships(conn) == []

    # The video already has no membership, so it only reaches videos.list via
    # the local "still available" lookup; an empty result means it is gone.
    fake.delete_video("v1")
    summary = sync_all(fake, conn=conn)

    assert summary["videos_unavailable"] == 1
    assert summary["memberships_removed"] == 0
    assert _video(conn, "v1")["status"] == "unavailable"
    assert _video(conn, "v1")["title"] == "Kept metadata"
    assert _note(conn, "v1")["note"] == "remember me"
    assert fake.video_batches[-1] == ["v1"]


def test_notes_are_never_touched_by_sync(conn: sqlite3.Connection, fake: FakeYouTubeAPI) -> None:
    fake.add_playlist("p1", "Mine")
    fake.add_video("v1", title="Original title")
    fake.add_video("v2")
    fake.set_playlist_items("p1", ["v1", "v2"])
    sync_all(fake, conn=conn)
    _add_note(conn, "v1", "local only")
    before = tuple(_note(conn, "v1"))

    # Churn everything YouTube owns: title, playlist title, order, new video.
    fake.playlists["p1"]["snippet"]["title"] = "Renamed playlist"
    fake.videos["v1"]["snippet"]["title"] = "Renamed video"
    fake.set_playlist_items("p1", ["v2", "v1"])
    fake.add_video("v3")
    fake.add_to_playlist("p1", "v3")
    sync_all(fake, conn=conn)

    assert tuple(_note(conn, "v1")) == before
    assert _note(conn, "v1")["note"] == "local only"
    assert _video(conn, "v1")["title"] == "Renamed video"
    assert _playlists(conn) == {"p1": "Renamed playlist"}


def test_last_sync_at_is_recorded_in_utc(conn: sqlite3.Connection, fake: FakeYouTubeAPI) -> None:
    fake.add_playlist("p1", "Mine")
    assert get_last_sync_at(conn) is None

    summary = sync_all(fake, conn=conn)

    stored = get_last_sync_at(conn)
    assert stored == summary["last_sync_at"]
    assert stored is not None
    parsed = datetime.fromisoformat(stored)
    assert parsed.utcoffset() == timedelta(0)

    second = sync_all(fake, conn=conn)
    assert second["last_sync_at"] >= stored
    assert get_last_sync_at(conn) == second["last_sync_at"]
    rows = conn.execute("SELECT count(*) FROM app_state WHERE key = ?", (LAST_SYNC_KEY,))
    assert rows.fetchone()[0] == 1


def test_sync_defaults_to_real_client_build(
    db_path: Path, fake: FakeYouTubeAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = create_app({"TESTING": True, "DATABASE_PATH": str(db_path)})
    fake.add_playlist("p1", "Mine")
    monkeypatch.setattr(sync, "build_client", lambda: fake)

    with app.app_context():
        summary = sync_all()

        assert summary["playlists_added"] == 1
        assert get_last_sync_at() == summary["last_sync_at"]
        assert db.get_db().execute("SELECT count(*) FROM playlists").fetchone()[0] == 1


def test_no_skipped_playlists_is_an_empty_list(
    conn: sqlite3.Connection, fake: FakeYouTubeAPI
) -> None:
    fake.add_playlist("p1", "Mine")
    fake.add_video("v1")
    fake.add_to_playlist("p1", "v1")

    summary = sync_all(fake, conn=conn)

    assert summary["skipped_playlists"] == []
    assert sync.get_last_sync_skips(conn) == []


def test_non_private_playlists_are_reported_as_skipped(
    conn: sqlite3.Connection, fake: FakeYouTubeAPI
) -> None:
    fake.add_video("v1")
    fake.add_playlist("pub", "Public One", privacy="public")
    fake.add_playlist("unl", "Unlisted One", privacy="unlisted")
    fake.add_playlist("p1", "Mine")
    fake.add_to_playlist("p1", "v1")

    summary = sync_all(fake, conn=conn)

    assert summary["skipped_playlists"] == [
        {"id": "pub", "title": "Public One", "reason": "not_private", "privacy_status": "public"},
        {
            "id": "unl",
            "title": "Unlisted One",
            "reason": "not_private",
            "privacy_status": "unlisted",
        },
    ]
    assert _playlists(conn) == {"p1": "Mine"}


def test_unreadable_playlist_is_reported_as_skipped(
    conn: sqlite3.Connection, fake: FakeYouTubeAPI
) -> None:
    fake.add_playlist("WL", "Watch later")
    fake.add_playlist("p1", "Mine")
    fake.add_video("v1")
    fake.add_to_playlist("p1", "v1")
    fake.item_errors["WL"] = PlaylistNotFoundError("WL")

    summary = sync_all(fake, conn=conn)

    assert summary["skipped_playlists"] == [
        {
            "id": "WL",
            "title": "Watch later",
            "reason": "unreadable",
            "privacy_status": "private",
        },
    ]


def test_skipped_playlists_follow_the_order_youtube_lists_them(
    conn: sqlite3.Connection, fake: FakeYouTubeAPI
) -> None:
    fake.add_playlist("pub", "Public One", privacy="public")
    fake.add_playlist("WL", "Watch later")
    fake.add_playlist("unl", "Unlisted One", privacy="unlisted")
    fake.add_playlist("p1", "Mine")
    fake.item_errors["WL"] = PlaylistNotFoundError("WL")

    summary = sync_all(fake, conn=conn)

    assert [skip["id"] for skip in summary["skipped_playlists"]] == ["pub", "WL", "unl"]
    assert [skip["reason"] for skip in summary["skipped_playlists"]] == [
        "not_private",
        "unreadable",
        "not_private",
    ]


def test_missing_privacy_status_counts_as_private_and_is_not_skipped(
    conn: sqlite3.Connection, fake: FakeYouTubeAPI
) -> None:
    fake.add_playlist("p1", "Mine")
    del fake.playlists["p1"]["status"]["privacyStatus"]
    fake.add_video("v1")
    fake.add_to_playlist("p1", "v1")

    summary = sync_all(fake, conn=conn)

    assert summary["skipped_playlists"] == []
    assert _playlists(conn) == {"p1": "Mine"}


def test_playlist_without_id_is_not_reported_as_skipped(
    conn: sqlite3.Connection, fake: FakeYouTubeAPI
) -> None:
    fake.add_playlist("", "No id")

    summary = sync_all(fake, conn=conn)

    assert summary["skipped_playlists"] == []
    assert _playlists(conn) == {}


def test_missing_title_is_reported_as_none(conn: sqlite3.Connection, fake: FakeYouTubeAPI) -> None:
    fake.add_playlist("pub", "Temporary", privacy="public")
    del fake.playlists["pub"]["snippet"]["title"]

    summary = sync_all(fake, conn=conn)

    assert summary["skipped_playlists"] == [
        {"id": "pub", "title": None, "reason": "not_private", "privacy_status": "public"},
    ]


def test_each_skipped_playlist_is_logged_at_warning(
    conn: sqlite3.Connection, fake: FakeYouTubeAPI, caplog: pytest.LogCaptureFixture
) -> None:
    fake.add_playlist("pub", "Recipes", privacy="unlisted")
    fake.add_playlist("WL", "Watch later")
    fake.item_errors["WL"] = PlaylistNotFoundError("WL")

    with caplog.at_level(logging.WARNING, logger="app.sync"):
        sync_all(fake, conn=conn)

    warnings = [
        record
        for record in caplog.records
        if record.name == "app.sync" and record.levelno == logging.WARNING
    ]
    assert len(warnings) == 2
    messages = [record.getMessage() for record in warnings]
    assert any(
        "pub" in message and "Recipes" in message and "not_private" in message
        for message in messages
    )
    assert any(
        "WL" in message and "Watch later" in message and "unreadable" in message
        for message in messages
    )


def test_skipped_playlists_are_persisted_after_a_sync(
    conn: sqlite3.Connection, fake: FakeYouTubeAPI
) -> None:
    fake.add_playlist("pub", "Recipes", privacy="public")
    fake.add_playlist("WL", "Watch later")
    fake.item_errors["WL"] = PlaylistNotFoundError("WL")

    summary = sync_all(fake, conn=conn)

    expected = [
        {"id": "pub", "title": "Recipes", "reason": "not_private", "privacy_status": "public"},
        {
            "id": "WL",
            "title": "Watch later",
            "reason": "unreadable",
            "privacy_status": "private",
        },
    ]
    assert summary["skipped_playlists"] == expected
    assert sync.get_last_sync_skips(conn) == expected


def test_empty_skips_overwrite_a_stale_persisted_value(
    conn: sqlite3.Connection, fake: FakeYouTubeAPI
) -> None:
    stale = [{"id": "old", "title": "Old", "reason": "not_private", "privacy_status": "public"}]
    _set_state(conn, sync.LAST_SYNC_SKIPS_KEY, json.dumps(stale))
    fake.add_playlist("p1", "Mine")

    summary = sync_all(fake, conn=conn)

    assert summary["skipped_playlists"] == []
    assert sync.get_last_sync_skips(conn) == []


def test_get_last_sync_skips_is_empty_without_a_stored_value(conn: sqlite3.Connection) -> None:
    assert sync.get_last_sync_skips(conn) == []


@pytest.mark.parametrize("stored", ["not json", '{"skips": []}', '"unreadable"'])
def test_get_last_sync_skips_ignores_unusable_json(conn: sqlite3.Connection, stored: str) -> None:
    _set_state(conn, sync.LAST_SYNC_SKIPS_KEY, stored)

    assert sync.get_last_sync_skips(conn) == []


def test_get_last_sync_skips_uses_the_app_context_connection(db_path: Path) -> None:
    app = create_app({"TESTING": True, "DATABASE_PATH": str(db_path)})
    expected = [
        {"id": "PL123", "title": "Recipes", "reason": "unreadable", "privacy_status": "private"}
    ]

    with app.app_context():
        _set_state(db.get_db(), sync.LAST_SYNC_SKIPS_KEY, json.dumps(expected))

        assert sync.get_last_sync_skips() == expected


def test_failed_sync_does_not_persist_skips(
    conn: sqlite3.Connection,
    fake: FakeYouTubeAPI,
    youtube_http_error: Callable[..., HttpError],
) -> None:
    fake.add_playlist("pub", "Recipes", privacy="public")
    fake.add_playlist("p1", "Mine")
    fake.add_video("v1")
    fake.add_to_playlist("p1", "v1")
    fake.videos_error = youtube_http_error(503, "backend down")

    with pytest.raises(HttpError):
        sync_all(fake, conn=conn)

    assert get_last_sync_at(conn) is None
    assert sync.get_last_sync_skips(conn) == []


def test_app_factory_never_calls_youtube(db_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def explode(*args: object, **kwargs: object) -> None:
        raise AssertionError("app startup must not talk to YouTube")

    monkeypatch.setattr(youtube_client, "build", explode)

    app = create_app({"TESTING": True, "DATABASE_PATH": str(db_path)})
    client: FlaskClient = app.test_client()

    assert client.get("/healthz").status_code == 200
    assert isinstance(app, Flask)
