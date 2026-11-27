"""Local-only per-video notes.

A note belongs to the **video**, not to a playlist membership: copying a video,
moving it, removing it from every playlist, or a sync marking it unavailable
never touches ``notes``. Notes are never sent to YouTube and no helper here
opens a network connection.

Payload contract
----------------
Any future helper that builds a video payload (search results in issue #8, the
playlist/UI payloads) **must** include the ``note`` field. Build those payloads
by passing the video dicts through :func:`attach_notes` so the field can never
be forgotten; it attaches ``note`` (``None`` when the video has no note) and
``note_updated_at`` alongside the existing keys.

Readers and writers share one connection supplied by the caller; committing
stays with the caller so a request can apply its writes atomically.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any

#: Longest note accepted; mirrors the ``notes.note`` CHECK constraint.
NOTE_MAX_LENGTH = 1000

#: Keeps the ``IN (...)`` lookup well below SQLite's bound-parameter limit.
_LOOKUP_CHUNK = 500


def get_note(conn: sqlite3.Connection, video_id: str) -> dict[str, Any] | None:
    """Return the stored note row, or ``None`` when the video has no note."""
    row = conn.execute(
        "SELECT video_id, note, updated_at FROM notes WHERE video_id = ?",
        (video_id,),
    ).fetchone()
    return dict(row) if row is not None else None


def upsert_note(conn: sqlite3.Connection, video_id: str, note: str) -> dict[str, Any]:
    """Insert or replace a video's note and return the saved row.

    ``updated_at`` is always a fresh UTC ISO-8601 timestamp. Length is enforced
    by the caller (the API returns 422) and by the schema CHECK as a backstop.
    """
    updated_at = datetime.now(UTC).isoformat()
    conn.execute(
        """
        INSERT INTO notes (video_id, note, updated_at)
        VALUES (?, ?, ?)
        ON CONFLICT (video_id) DO UPDATE SET
            note = excluded.note,
            updated_at = excluded.updated_at
        """,
        (video_id, note, updated_at),
    )
    saved = get_note(conn, video_id)
    if saved is None:  # pragma: no cover - the write above just created it
        raise RuntimeError(f"note for {video_id} disappeared after upsert")
    return saved


def attach_notes(
    conn: sqlite3.Connection,
    videos: Iterable[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Return copies of ``videos`` with ``note``/``note_updated_at`` attached.

    Every video payload helper must use this so ``note`` is part of the contract:
    search (#8) and the UI read the field from video dicts rather than issuing a
    request per row. A video without a note gets ``note=None`` and
    ``note_updated_at=None``.
    """
    items = list(videos)
    notes_by_video = _notes_by_video(conn, _video_ids(items))
    attached: list[dict[str, Any]] = []
    for video in items:
        row = notes_by_video.get(video.get("id"))
        attached.append(
            {
                **video,
                "note": row["note"] if row is not None else None,
                "note_updated_at": row["updated_at"] if row is not None else None,
            }
        )
    return attached


def _video_ids(videos: list[dict[str, Any]]) -> list[str]:
    """Unique non-empty ids, preserving order."""
    return list(dict.fromkeys(video_id for video in videos if (video_id := video.get("id"))))


def _notes_by_video(
    conn: sqlite3.Connection,
    video_ids: list[str],
) -> dict[str, sqlite3.Row]:
    """Look up notes for ``video_ids`` in chunks, indexed by video id."""
    found: dict[str, sqlite3.Row] = {}
    for start in range(0, len(video_ids), _LOOKUP_CHUNK):
        chunk = video_ids[start : start + _LOOKUP_CHUNK]
        placeholders = ", ".join("?" for _ in chunk)
        rows = conn.execute(
            f"""
            SELECT video_id, note, updated_at
            FROM notes
            WHERE video_id IN ({placeholders})
            """,
            chunk,
        )
        found.update({row["video_id"]: row for row in rows})
    return found
