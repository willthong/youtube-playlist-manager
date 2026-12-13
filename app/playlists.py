"""Local persistence for playlists, videos and their memberships.

This module owns the translation from YouTube resource dicts to local rows and
the upserts that apply them, so the sync engine and the REST API share one
implementation instead of each maintaining its own SQL. Upserts report whether
they added or updated a row, which lets the sync engine keep its counters
without re-querying. YouTube owns the metadata; local-only values such as
``playlists.hidden`` and notes are preserved across an upsert.

The REST API pushes every mutation to YouTube first and only then calls these
helpers, so a database write always reflects a request YouTube already
accepted. Readers and writers share one connection supplied by the caller;
committing stays with the caller so a request can apply its writes atomically.
"""

from __future__ import annotations

import re
import sqlite3
from typing import Any, Literal

from app.media import attach_media_urls
from app.notes import attach_notes

AVAILABLE = "available"
UNAVAILABLE = "unavailable"

#: Playlist columns mirrored from the YouTube resource.
PLAYLIST_FIELDS: tuple[str, ...] = ("id", "title", "published_at", "etag")

#: Video columns mirrored from the YouTube resource (``status`` is managed here).
VIDEO_FIELDS: tuple[str, ...] = (
    "title",
    "channel",
    "channel_id",
    "duration",
    "published_at",
    "thumbnail_url",
    "etag",
)

#: Outcome of an upsert, so a caller can report what changed without re-querying.
Change = Literal["added", "updated"]

_DURATION_RE = re.compile(
    r"P(?:(?P<days>\d+)D)?"
    r"(?:T(?:(?P<hours>\d+)H)?(?:(?P<minutes>\d+)M)?(?:(?P<seconds>\d+)S)?)?"
)

#: Keeps the ``IN (...)`` membership lookup below SQLite's parameter limit.
_LOOKUP_CHUNK = 500

#: A video is orphaned when YouTube stopped serving it or no playlist holds it.
_ORPHANED_CONDITION = """(
    v.status = 'unavailable'
    OR NOT EXISTS (SELECT 1 FROM playlist_videos AS pv WHERE pv.video_id = v.id)
)"""


def list_playlists(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Return every local playlist with its membership count, newest first."""
    rows = conn.execute(
        """
        SELECT p.id, p.title, p.published_at, p.hidden, COUNT(pv.video_id) AS video_count
        FROM playlists AS p
        LEFT JOIN playlist_videos AS pv ON pv.playlist_id = p.id
        GROUP BY p.id
        ORDER BY coalesce(p.published_at, '') DESC, p.id
        """
    )
    return [{**dict(row), "hidden": bool(row["hidden"])} for row in rows]


def get_playlist(conn: sqlite3.Connection, playlist_id: str) -> dict[str, Any] | None:
    """Return one local playlist, or ``None`` when it is not tracked."""
    row = conn.execute(
        "SELECT id, title, published_at, hidden FROM playlists WHERE id = ?",
        (playlist_id,),
    ).fetchone()
    return {**dict(row), "hidden": bool(row["hidden"])} if row is not None else None


def list_playlist_videos(
    conn: sqlite3.Connection,
    playlist_id: str,
) -> list[dict[str, Any]]:
    """Return a playlist's videos in display order, with their local notes.

    Rows come from ``playlist_videos`` joined to ``videos`` and are ordered by
    the zero-based ``position`` (nulls last, then insertion order). The video
    payloads are passed through :func:`app.notes.attach_notes` so every row has
    ``note``/``note_updated_at`` without a query per row.
    """
    rows = conn.execute(
        """
        SELECT
            pv.playlist_id,
            pv.position,
            v.id,
            v.title,
            v.channel,
            v.channel_id,
            v.duration,
            v.published_at,
            v.thumbnail_url,
            v.status,
            v.etag
        FROM playlist_videos AS pv
        JOIN videos AS v ON v.id = pv.video_id
        WHERE pv.playlist_id = ?
        ORDER BY pv.position IS NULL, pv.position, pv.rowid
        """,
        (playlist_id,),
    )
    return attach_media_urls(attach_notes(conn, [dict(row) for row in rows]))


def list_orphaned_videos(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Return videos that are unavailable or belong to no playlist, with notes.

    Every payload is passed through :func:`app.notes.attach_notes` so the
    orphaned view can edit notes like any other row, and carries ``playlists``:
    the remaining memberships as ``{"id", "title"}`` dicts. Unavailable videos
    come first, then title order.
    """
    rows = conn.execute(
        f"""
        SELECT
            v.id,
            v.title,
            v.channel,
            v.channel_id,
            v.duration,
            v.published_at,
            v.thumbnail_url,
            v.status,
            v.etag
        FROM videos AS v
        WHERE {_ORPHANED_CONDITION}
        ORDER BY v.status = 'unavailable' DESC, v.title COLLATE NOCASE, v.id
        """
    ).fetchall()
    videos = attach_media_urls(attach_notes(conn, [dict(row) for row in rows]))
    memberships = playlist_memberships_by_video(conn, [video["id"] for video in videos])
    return [{**video, "playlists": memberships.get(video["id"], [])} for video in videos]


def playlist_memberships_by_video(
    conn: sqlite3.Connection,
    video_ids: list[str],
) -> dict[str, list[dict[str, Any]]]:
    """Return each video's playlists as ``{"id", "title"}``, in title order."""
    ids = list(dict.fromkeys(video_ids))
    memberships: dict[str, list[dict[str, Any]]] = {video_id: [] for video_id in ids}
    for start in range(0, len(ids), _LOOKUP_CHUNK):
        chunk = ids[start : start + _LOOKUP_CHUNK]
        placeholders = ", ".join("?" for _ in chunk)
        rows = conn.execute(
            f"""
            SELECT pv.video_id, p.id AS playlist_id, p.title AS playlist_title
            FROM playlist_videos AS pv
            JOIN playlists AS p ON p.id = pv.playlist_id
            WHERE pv.video_id IN ({placeholders})
            ORDER BY p.title COLLATE NOCASE, p.id
            """,
            chunk,
        )
        for row in rows:
            memberships[row["video_id"]].append(
                {"id": row["playlist_id"], "title": row["playlist_title"]}
            )
    return memberships


def playlist_from_resource(resource: dict[str, Any]) -> dict[str, Any]:
    """Flatten a ``playlists.insert``/``playlists.list`` resource into columns."""
    snippet = resource.get("snippet") or {}
    return {
        "id": resource.get("id"),
        "title": snippet.get("title"),
        "published_at": snippet.get("publishedAt"),
        "etag": resource.get("etag"),
    }


def upsert_playlist(conn: sqlite3.Connection, resource: dict[str, Any]) -> Change | None:
    """Insert or refresh a playlist from a YouTube resource.

    Returns ``"added"``/``"updated"`` so the sync engine can count changes, or
    ``None`` when the resource has no id or nothing changed. An update never
    clears a column the API omitted this time, and it preserves the local
    ``hidden`` preference because that is not a YouTube-owned column.
    """
    row = playlist_from_resource(resource)
    playlist_id = row["id"]
    if not playlist_id:
        return None

    existing = conn.execute("SELECT * FROM playlists WHERE id = ?", (playlist_id,)).fetchone()
    if existing is None:
        conn.execute(
            """
            INSERT INTO playlists (id, title, published_at, etag)
            VALUES (:id, :title, :published_at, :etag)
            """,
            row,
        )
        return "added"

    changes = {
        field: row[field]
        for field in PLAYLIST_FIELDS[1:]
        if row[field] is not None and existing[field] != row[field]
    }
    if not changes:
        return None
    assignments = ", ".join(f"{field} = ?" for field in changes)
    conn.execute(
        f"UPDATE playlists SET {assignments} WHERE id = ?",
        (*changes.values(), playlist_id),
    )
    return "updated"


def insert_playlist(conn: sqlite3.Connection, resource: dict[str, Any]) -> dict[str, Any]:
    """Insert (or refresh) a playlist from a YouTube resource and return it."""
    playlist_id = playlist_from_resource(resource)["id"]
    if not playlist_id:
        raise ValueError("YouTube playlist resource is missing an id")
    upsert_playlist(conn, resource)
    stored = get_playlist(conn, playlist_id)
    if stored is None:  # pragma: no cover - the write above just created it
        raise RuntimeError(f"playlist {playlist_id} disappeared after upsert")
    return stored


def set_playlist_hidden(
    conn: sqlite3.Connection,
    playlist_id: str,
    hidden: bool,
) -> dict[str, Any] | None:
    """Set a playlist's local visibility; return it, or ``None`` if unknown.

    Hiding is a UI preference stored only in this database. It is deliberately
    not sent to YouTube, and sync preserves it while refreshing metadata.
    """
    updated = conn.execute(
        "UPDATE playlists SET hidden = ? WHERE id = ?",
        (1 if hidden else 0, playlist_id),
    ).rowcount
    if not updated:
        return None
    return get_playlist(conn, playlist_id)


def delete_playlist(conn: sqlite3.Connection, playlist_id: str) -> dict[str, Any] | None:
    """Delete a playlist and its memberships, keeping videos and notes.

    Videos that lose their last membership are ``orphaned``: they keep their
    row (and notes, and status) but belong to no playlist. Returns ``None``
    when the playlist was not tracked, otherwise a summary naming those videos.
    """
    if get_playlist(conn, playlist_id) is None:
        return None

    members = [
        row["video_id"]
        for row in conn.execute(
            "SELECT video_id FROM playlist_videos WHERE playlist_id = ?",
            (playlist_id,),
        )
    ]
    memberships_removed = conn.execute(
        "DELETE FROM playlist_videos WHERE playlist_id = ?",
        (playlist_id,),
    ).rowcount
    conn.execute("DELETE FROM playlists WHERE id = ?", (playlist_id,))
    orphaned = sorted(_videos_without_membership(conn, members))
    return {
        "id": playlist_id,
        "deleted": True,
        "memberships_removed": memberships_removed,
        "orphaned_video_ids": orphaned,
    }


def _videos_without_membership(conn: sqlite3.Connection, video_ids: list[str]) -> list[str]:
    """Return the ids that belong to no playlist, using chunked lookups."""
    ids = list(dict.fromkeys(video_ids))
    remaining: set[str] = set()
    for start in range(0, len(ids), _LOOKUP_CHUNK):
        chunk = ids[start : start + _LOOKUP_CHUNK]
        placeholders = ", ".join("?" for _ in chunk)
        rows = conn.execute(
            f"""
            SELECT DISTINCT video_id
            FROM playlist_videos
            WHERE video_id IN ({placeholders})
            """,
            chunk,
        )
        remaining.update(row["video_id"] for row in rows)
    return [video_id for video_id in ids if video_id not in remaining]


def video_from_resource(resource: dict[str, Any]) -> dict[str, Any]:
    """Flatten a ``videos.list`` resource into local columns."""
    snippet = resource.get("snippet") or {}
    content = resource.get("contentDetails") or {}
    thumbnails = snippet.get("thumbnails") or {}
    thumbnail = thumbnails.get("default") or thumbnails.get("medium") or {}
    return {
        "id": resource.get("id"),
        "title": snippet.get("title"),
        "channel": snippet.get("channelTitle"),
        "channel_id": snippet.get("channelId"),
        "duration": _parse_duration(content.get("duration")),
        "published_at": snippet.get("publishedAt"),
        "thumbnail_url": thumbnail.get("url"),
        "etag": resource.get("etag"),
    }


def upsert_video(conn: sqlite3.Connection, resource: dict[str, Any]) -> Change | None:
    """Insert or refresh a video from a ``videos.list`` resource.

    Returns ``"added"``/``"updated"``, or ``None`` when the resource has no id
    or nothing changed. An update never clears a column the API omitted, and a
    video YouTube serves again is restored to ``available``.
    """
    row = video_from_resource(resource)
    video_id = row["id"]
    if not video_id:
        return None

    existing = conn.execute("SELECT * FROM videos WHERE id = ?", (video_id,)).fetchone()
    if existing is None:
        conn.execute(
            """
            INSERT INTO videos
                (id, title, channel, channel_id, duration, published_at,
                 thumbnail_url, status, etag)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                video_id,
                row["title"],
                row["channel"],
                row["channel_id"],
                row["duration"],
                row["published_at"],
                row["thumbnail_url"],
                AVAILABLE,
                row["etag"],
            ),
        )
        return "added"

    changes = {
        field: row[field]
        for field in VIDEO_FIELDS
        if row[field] is not None and existing[field] != row[field]
    }
    if existing["status"] != AVAILABLE:
        changes["status"] = AVAILABLE
    if not changes:
        return None
    assignments = ", ".join(f"{field} = ?" for field in changes)
    conn.execute(
        f"UPDATE videos SET {assignments} WHERE id = ?",
        (*changes.values(), video_id),
    )
    return "updated"


def mark_video_unavailable(conn: sqlite3.Connection, video_id: str) -> bool:
    """Flag a video unavailable; return whether the row actually changed."""
    row = conn.execute("SELECT status FROM videos WHERE id = ?", (video_id,)).fetchone()
    if row is None:
        conn.execute("INSERT INTO videos (id, status) VALUES (?, ?)", (video_id, UNAVAILABLE))
        return True
    if row["status"] == AVAILABLE:
        conn.execute("UPDATE videos SET status = ? WHERE id = ?", (UNAVAILABLE, video_id))
        return True
    return False


def get_video(conn: sqlite3.Connection, video_id: str) -> dict[str, Any] | None:
    """Return the locally tracked video, or ``None`` when it is unknown."""
    row = conn.execute(
        "SELECT id, title, status FROM videos WHERE id = ?",
        (video_id,),
    ).fetchone()
    return dict(row) if row is not None else None


def get_membership(
    conn: sqlite3.Connection,
    playlist_id: str,
    video_id: str,
) -> dict[str, Any] | None:
    """Return one membership row, or ``None`` when the pair is not tracked."""
    row = conn.execute(
        """
        SELECT playlist_id, video_id, position, etag
        FROM playlist_videos
        WHERE playlist_id = ? AND video_id = ?
        """,
        (playlist_id, video_id),
    ).fetchone()
    return dict(row) if row is not None else None


def video_playlist_ids(conn: sqlite3.Connection, video_id: str) -> list[str]:
    """Return every playlist id the video currently belongs to."""
    rows = conn.execute(
        "SELECT playlist_id FROM playlist_videos WHERE video_id = ? ORDER BY playlist_id",
        (video_id,),
    )
    return [row["playlist_id"] for row in rows]


def insert_membership(
    conn: sqlite3.Connection,
    playlist_id: str,
    video_id: str,
    position: int,
    etag: str | None = None,
) -> None:
    """Insert a membership (or refresh its position) for a video."""
    conn.execute(
        """
        INSERT INTO playlist_videos (playlist_id, video_id, position, etag)
        VALUES (?, ?, ?, ?)
        ON CONFLICT (playlist_id, video_id) DO UPDATE SET
            position = excluded.position,
            etag = excluded.etag
        """,
        (playlist_id, video_id, position, etag),
    )


def remove_membership(
    conn: sqlite3.Connection,
    playlist_id: str,
    video_id: str,
) -> bool:
    """Delete one membership; return whether a row was actually removed."""
    deleted = conn.execute(
        "DELETE FROM playlist_videos WHERE playlist_id = ? AND video_id = ?",
        (playlist_id, video_id),
    ).rowcount
    return deleted > 0


def next_position(conn: sqlite3.Connection, playlist_id: str) -> int:
    """Return the position at which an appended video will land."""
    row = conn.execute(
        """
        SELECT coalesce(max(position), -1) + 1 AS position
        FROM playlist_videos
        WHERE playlist_id = ?
        """,
        (playlist_id,),
    ).fetchone()
    return int(row["position"])


def compact_positions(conn: sqlite3.Connection, playlist_id: str) -> None:
    """Renumber a playlist's memberships to ``0..n-1`` in their current order."""
    _write_positions(conn, playlist_id, _ordered_video_ids(conn, playlist_id))


def reorder_membership(
    conn: sqlite3.Connection,
    playlist_id: str,
    video_id: str,
    position: int,
) -> int:
    """Move ``video_id`` to ``position`` locally and return the clamped position."""
    video_ids = _ordered_video_ids(conn, playlist_id)
    try:
        current = video_ids.index(video_id)
    except ValueError:
        return -1
    video_ids.pop(current)
    target = max(0, min(position, len(video_ids)))
    video_ids.insert(target, video_id)
    _write_positions(conn, playlist_id, video_ids)
    return target


def _parse_duration(value: str | None) -> int | None:
    """Convert an ISO-8601 duration such as ``PT1H2M3S`` into seconds."""
    if not value:
        return None
    match = _DURATION_RE.fullmatch(value)
    if match is None:
        return None
    parts = {name: int(amount) if amount else 0 for name, amount in match.groupdict().items()}
    return parts["days"] * 86400 + parts["hours"] * 3600 + parts["minutes"] * 60 + parts["seconds"]


def _ordered_video_ids(conn: sqlite3.Connection, playlist_id: str) -> list[str]:
    rows = conn.execute(
        """
        SELECT video_id
        FROM playlist_videos
        WHERE playlist_id = ?
        ORDER BY position IS NULL, position, rowid
        """,
        (playlist_id,),
    )
    return [row["video_id"] for row in rows]


def _write_positions(
    conn: sqlite3.Connection,
    playlist_id: str,
    video_ids: list[str],
) -> None:
    for position, video_id in enumerate(video_ids):
        conn.execute(
            """
            UPDATE playlist_videos SET position = ?
            WHERE playlist_id = ? AND video_id = ?
            """,
            (position, playlist_id, video_id),
        )
