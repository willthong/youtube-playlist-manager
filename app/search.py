"""Local-only full-text search over videos, their channels and their notes.

Search runs against the ``videos_fts`` FTS5 table described in :mod:`app.db`;
its ``rowid`` mirrors ``videos.rowid``, so joining on that id yields the stored
video and lets :func:`app.notes.attach_notes` add the note to every payload.

Query semantics
---------------
* ``q`` is split into word tokens and each token becomes a quoted FTS5 prefix
  term (``"beet"*``). Tokens contain only word characters, so quotes,
  asterisks, ``-`` and operators such as ``OR`` in user input are ordinary text
  rather than FTS syntax. Multiple tokens must all match (FTS5's implicit AND).
* An empty or punctuation-only ``q`` applies no text filter.
* ``playlist_id``, ``has_note`` and ``status`` combine with AND.
* Results are ordered by title (case-insensitive) and id. ``limit``/``offset``
  page the items while ``count`` always reports the total number of matches.

This module never opens a network connection.
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Iterable
from typing import Any

from app.media import attach_media_urls
from app.notes import attach_notes

#: Largest page a caller may request; ``None`` means every match.
MAX_LIMIT = 500

#: Values accepted for the ``status`` filter.
STATUSES: tuple[str, ...] = ("available", "unavailable")

#: ``unicode61`` splits on punctuation and whitespace, so word runs are tokens.
_TOKEN_RE = re.compile(r"\w+", re.UNICODE)

#: Keeps the ``IN (...)`` membership lookup below SQLite's parameter limit.
_LOOKUP_CHUNK = 500


def build_fts_query(text: str | None) -> str | None:
    """Turn user text into safe FTS5 prefix terms, or ``None`` for no filter."""
    tokens = _TOKEN_RE.findall(text or "")
    if not tokens:
        return None
    return " ".join(_prefix_term(token) for token in tokens)


def _prefix_term(token: str) -> str:
    """Quote one token so it is literal FTS5 text, then mark it as a prefix."""
    escaped = token.replace('"', '""')
    return f'"{escaped}"*'


def search_videos(
    conn: sqlite3.Connection,
    *,
    q: str | None = None,
    playlist_id: str | None = None,
    has_note: bool | None = None,
    status: str | None = None,
    limit: int | None = None,
    offset: int = 0,
) -> dict[str, Any]:
    """Return matching videos with their note and playlist memberships.

    The payload is ``{"count": <total matches>, "videos": [...]}``. Every video
    carries ``id``, ``title``, ``channel``, ``duration``, ``status``,
    ``thumbnail_url``, ``watch_url``, ``playlist_ids`` plus the
    ``note``/``note_updated_at`` fields added by :func:`app.notes.attach_notes`.
    """
    if status is not None and status not in STATUSES:
        raise ValueError(f"status must be one of {', '.join(STATUSES)}")
    if limit is not None and not 1 <= limit <= MAX_LIMIT:
        raise ValueError(f"limit must be between 1 and {MAX_LIMIT}")
    if offset < 0:
        raise ValueError("offset must not be negative")

    fts_query = build_fts_query(q)
    joins, conditions, params = _where(fts_query, playlist_id, has_note, status)
    from_sql = f"FROM videos AS v {joins} WHERE {' AND '.join(conditions)}"

    count = conn.execute(f"SELECT count(*) {from_sql}", params).fetchone()[0]

    rows = conn.execute(
        f"""
        SELECT v.id, v.title, v.channel, v.duration, v.status, v.thumbnail_url
        {from_sql}
        ORDER BY v.title COLLATE NOCASE, v.id
        LIMIT ? OFFSET ?
        """,
        (*params, -1 if limit is None else limit, offset),
    ).fetchall()
    videos = [dict(row) for row in rows]

    memberships = _playlist_ids_by_video(conn, [video["id"] for video in videos])
    with_memberships = [
        {**video, "playlist_ids": memberships.get(video["id"], [])} for video in videos
    ]
    return {"count": count, "videos": attach_media_urls(attach_notes(conn, with_memberships))}


def _where(
    fts_query: str | None,
    playlist_id: str | None,
    has_note: bool | None,
    status: str | None,
) -> tuple[str, list[str], list[Any]]:
    """Build the JOIN clause, AND-ed conditions and their bound parameters."""
    joins = ""
    conditions = ["1 = 1"]
    params: list[Any] = []

    if fts_query is not None:
        joins = "JOIN videos_fts AS f ON f.rowid = v.rowid"
        conditions.append("videos_fts MATCH ?")
        params.append(fts_query)

    if playlist_id is not None:
        conditions.append(
            "EXISTS (SELECT 1 FROM playlist_videos AS pv"
            " WHERE pv.video_id = v.id AND pv.playlist_id = ?)"
        )
        params.append(playlist_id)

    if has_note is not None:
        note_lookup = "EXISTS (SELECT 1 FROM notes AS n WHERE n.video_id = v.id)"
        conditions.append(note_lookup if has_note else f"NOT {note_lookup}")

    if status is not None:
        conditions.append("v.status = ?")
        params.append(status)

    return joins, conditions, params


def _playlist_ids_by_video(
    conn: sqlite3.Connection,
    video_ids: Iterable[str],
) -> dict[str, list[str]]:
    """Return every playlist id per video, in one lookup per parameter chunk."""
    ids = list(dict.fromkeys(video_ids))
    memberships: dict[str, list[str]] = {video_id: [] for video_id in ids}
    for start in range(0, len(ids), _LOOKUP_CHUNK):
        chunk = ids[start : start + _LOOKUP_CHUNK]
        placeholders = ", ".join("?" for _ in chunk)
        rows = conn.execute(
            f"""
            SELECT video_id, playlist_id
            FROM playlist_videos
            WHERE video_id IN ({placeholders})
            ORDER BY playlist_id
            """,
            chunk,
        )
        for row in rows:
            memberships[row["video_id"]].append(row["playlist_id"])
    return memberships
