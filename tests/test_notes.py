"""Tests for the local notes repository helpers and their FTS triggers."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta

import pytest

from app import notes


def _insert_video(conn: sqlite3.Connection, video_id: str, title: str = "Video") -> None:
    conn.execute("INSERT INTO videos (id, title) VALUES (?, ?)", (video_id, title))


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


def test_get_note_is_none_until_written(conn: sqlite3.Connection) -> None:
    _insert_video(conn, "v1")

    assert notes.get_note(conn, "v1") is None


def test_upsert_note_creates_then_replaces_with_utc_timestamp(
    conn: sqlite3.Connection,
) -> None:
    _insert_video(conn, "v1")

    first = notes.upsert_note(conn, "v1", "first thought")

    assert first["video_id"] == "v1"
    assert first["note"] == "first thought"
    assert datetime.fromisoformat(first["updated_at"]).utcoffset() == timedelta(0)

    second = notes.upsert_note(conn, "v1", "second thought")

    assert second["note"] == "second thought"
    assert second["updated_at"] >= first["updated_at"]
    assert conn.execute("SELECT count(*) FROM notes").fetchone()[0] == 1
    assert notes.get_note(conn, "v1") == second


def test_attach_notes_adds_fields_without_mutating_the_input(
    conn: sqlite3.Connection,
) -> None:
    _insert_video(conn, "v1")
    _insert_video(conn, "v2")
    saved = notes.upsert_note(conn, "v1", "remember this")
    videos = [{"id": "v1", "title": "One"}, {"id": "v2", "title": "Two"}]

    attached = notes.attach_notes(conn, videos)

    assert attached == [
        {
            "id": "v1",
            "title": "One",
            "note": "remember this",
            "note_updated_at": saved["updated_at"],
        },
        {"id": "v2", "title": "Two", "note": None, "note_updated_at": None},
    ]
    assert videos == [{"id": "v1", "title": "One"}, {"id": "v2", "title": "Two"}]


def test_attach_notes_looks_up_across_lookup_chunks(
    conn: sqlite3.Connection,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(notes, "_LOOKUP_CHUNK", 2)
    video_ids = [f"v{index}" for index in range(5)]
    for video_id in video_ids:
        _insert_video(conn, video_id)
    notes.upsert_note(conn, "v0", "first note")
    notes.upsert_note(conn, "v4", "last note")

    attached = notes.attach_notes(conn, [{"id": video_id} for video_id in video_ids])

    assert [video["note"] for video in attached] == ["first note", None, None, None, "last note"]


def test_upsert_is_immediately_searchable_and_clearing_reindexes(
    conn: sqlite3.Connection,
) -> None:
    _insert_video(conn, "v1", title="Unrelated title")

    notes.upsert_note(conn, "v1", "whiskered gem")
    assert _fts_matches(conn, "whiskered") == ["v1"]

    notes.upsert_note(conn, "v1", "replaced remark")
    assert _fts_matches(conn, "whiskered") == []
    assert _fts_matches(conn, "replaced") == ["v1"]

    # Clearing the note reindexes the row without losing the title.
    notes.upsert_note(conn, "v1", "")
    assert _fts_matches(conn, "replaced") == []
    assert _fts_matches(conn, "Unrelated") == ["v1"]

    conn.execute("DELETE FROM notes WHERE video_id = 'v1'")
    assert _fts_matches(conn, "Unrelated") == ["v1"]
