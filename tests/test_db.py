"""Tests for the SQLite schema, migrations and FTS triggers."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from app import create_app, db

EXPECTED_TABLES = {
    "app_state",
    "auth",
    "notes",
    "playlist_videos",
    "playlists",
    "videos",
}
EXPECTED_TRIGGERS = {
    "notes_ad",
    "notes_ai",
    "notes_au",
    "videos_ad",
    "videos_ai",
    "videos_au",
}


def _object_names(conn: sqlite3.Connection, kind: str) -> set[str]:
    rows = conn.execute(
        "SELECT name FROM sqlite_master WHERE type = ? AND name NOT LIKE 'sqlite_%'",
        (kind,),
    )
    return {row["name"] for row in rows}


def _insert_video(conn: sqlite3.Connection, video_id: str, title: str, channel: str) -> None:
    conn.execute(
        "INSERT INTO videos (id, title, channel) VALUES (?, ?, ?)",
        (video_id, title, channel),
    )


def _fts_matches(conn: sqlite3.Connection, term: str) -> list[str]:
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


def test_fresh_init_creates_tables_fts_and_triggers(db_path: Path) -> None:
    db.init_db(db_path)

    with closing(db.connect(db_path)) as conn:
        assert _object_names(conn, "table") >= EXPECTED_TABLES
        assert "videos_fts" in _object_names(conn, "table")
        assert _object_names(conn, "trigger") == EXPECTED_TRIGGERS

        _insert_video(conn, "v1", "Intro to SQLite", "Database School")
        assert _fts_matches(conn, "SQLite") == ["v1"]
        assert _fts_matches(conn, "Database") == ["v1"]


def test_reopening_existing_database_is_idempotent(db_path: Path) -> None:
    db.init_db(db_path)

    with closing(db.connect(db_path)) as conn:
        version = db.schema_version(conn)
        _insert_video(conn, "v1", "Keep me", "Channel")
        conn.commit()
        tables = _object_names(conn, "table")
        triggers = _object_names(conn, "trigger")

    # Re-running init on the same file must not error or duplicate anything.
    db.init_db(db_path)
    db.init_db(db_path)

    with closing(db.connect(db_path)) as conn:
        assert db.ensure_schema(conn) == version
        assert _object_names(conn, "table") == tables
        assert _object_names(conn, "trigger") == triggers
        assert conn.execute("SELECT count(*) FROM videos").fetchone()[0] == 1
        assert _fts_matches(conn, "Keep") == ["v1"]


def test_schema_version_is_recorded(db_path: Path) -> None:
    db.init_db(db_path)

    with closing(db.connect(db_path)) as conn:
        assert db.MIGRATIONS[-1][0] == db.SCHEMA_VERSION
        assert db.schema_version(conn) == db.SCHEMA_VERSION
        assert conn.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION
        # Nothing pending once the current version is applied.
        assert db.ensure_schema(conn) == db.SCHEMA_VERSION


def test_playlists_default_to_visible(db_path: Path) -> None:
    db.init_db(db_path)

    with closing(db.connect(db_path)) as conn:
        conn.execute("INSERT INTO playlists (id, title) VALUES ('p1', 'One')")
        row = conn.execute("SELECT hidden FROM playlists WHERE id = 'p1'").fetchone()

    assert row["hidden"] == 0


def test_hidden_column_is_added_to_an_existing_v1_database(db_path: Path) -> None:
    with closing(db.connect(db_path)) as conn:
        conn.executescript(db.MIGRATIONS[0][1])
        conn.execute("PRAGMA user_version = 1")
        conn.execute("INSERT INTO playlists (id, title) VALUES ('p1', 'Existing')")
        conn.commit()

    db.init_db(db_path)

    with closing(db.connect(db_path)) as conn:
        assert db.schema_version(conn) == db.SCHEMA_VERSION
        row = conn.execute("SELECT title, hidden FROM playlists WHERE id = 'p1'").fetchone()
    assert row["title"] == "Existing"
    assert row["hidden"] == 0


def test_foreign_keys_are_enforced(conn: sqlite3.Connection) -> None:
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1

    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO playlist_videos (playlist_id, video_id) VALUES (?, ?)",
            ("missing-playlist", "missing-video"),
        )

    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO notes (video_id, note) VALUES ('nope', 'orphan note')")

    _insert_video(conn, "v1", "Title", "Channel")
    conn.execute("INSERT INTO playlists (id, title) VALUES ('p1', 'Playlist')")
    conn.execute("INSERT INTO playlist_videos (playlist_id, video_id) VALUES ('p1', 'v1')")

    # Membership rows cascade when the playlist goes away.
    conn.execute("DELETE FROM playlists WHERE id = 'p1'")
    assert conn.execute("SELECT count(*) FROM playlist_videos").fetchone()[0] == 0


def test_note_length_is_capped_at_1000(conn: sqlite3.Connection) -> None:
    _insert_video(conn, "v1", "Title", "Channel")

    conn.execute("INSERT INTO notes (video_id, note) VALUES (?, ?)", ("v1", "x" * 1000))

    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO notes (video_id, note) VALUES (?, ?)", ("v1", "x" * 1001))

    _insert_video(conn, "v2", "Another", "Channel")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO notes (video_id, note) VALUES (?, ?)", ("v2", "x" * 1001))


def test_fts_tracks_title_and_note_changes(conn: sqlite3.Connection) -> None:
    _insert_video(conn, "v1", "Original title", "Channel")
    assert _fts_matches(conn, "Original") == ["v1"]

    conn.execute("UPDATE videos SET title = 'Renamed clip' WHERE id = 'v1'")
    assert _fts_matches(conn, "Original") == []
    assert _fts_matches(conn, "Renamed") == ["v1"]

    conn.execute("INSERT INTO notes (video_id, note) VALUES ('v1', 'remember this gem')")
    assert _fts_matches(conn, "gem") == ["v1"]

    conn.execute("UPDATE notes SET note = 'replaced remark' WHERE video_id = 'v1'")
    assert _fts_matches(conn, "gem") == []
    assert _fts_matches(conn, "remark") == ["v1"]

    conn.execute("DELETE FROM notes WHERE video_id = 'v1'")
    assert _fts_matches(conn, "remark") == []
    assert _fts_matches(conn, "Renamed") == ["v1"]

    conn.execute("DELETE FROM videos WHERE id = 'v1'")
    assert _fts_matches(conn, "Renamed") == []


def test_flask_app_uses_configured_database_path(tmp_path: Path) -> None:
    app = create_app({"TESTING": True, "DATABASE_PATH": str(tmp_path / "flask.db")})

    with app.app_context():
        conn = db.get_db()
        assert db.schema_version(conn) == db.SCHEMA_VERSION
        assert db.get_db() is conn
        assert _object_names(conn, "table") >= EXPECTED_TABLES

    # Teardown closed the connection, so the data survives in the file.
    with closing(db.connect(tmp_path / "flask.db")) as reopened:
        assert db.schema_version(reopened) == db.SCHEMA_VERSION
