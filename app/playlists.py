"""Local persistence for playlists and their memberships.

The REST API pushes every mutation to YouTube first and only then calls these
helpers, so a database write always reflects a request YouTube already
accepted. Readers and writers share one connection supplied by the caller;
committing stays with the caller so a request can apply its writes atomically.
"""

from __future__ import annotations

import sqlite3
from typing import Any

#: Playlist columns mirrored from the YouTube resource.
PLAYLIST_FIELDS: tuple[str, ...] = ("id", "title", "published_at", "etag")


def list_playlists(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Return every local playlist with its membership count, newest first."""
    rows = conn.execute(
        """
        SELECT p.id, p.title, p.published_at, COUNT(pv.video_id) AS video_count
        FROM playlists AS p
        LEFT JOIN playlist_videos AS pv ON pv.playlist_id = p.id
        GROUP BY p.id
        ORDER BY coalesce(p.published_at, '') DESC, p.id
        """
    )
    return [dict(row) for row in rows]


def get_playlist(conn: sqlite3.Connection, playlist_id: str) -> dict[str, Any] | None:
    """Return one local playlist, or ``None`` when it is not tracked."""
    row = conn.execute(
        "SELECT id, title, published_at FROM playlists WHERE id = ?",
        (playlist_id,),
    ).fetchone()
    return dict(row) if row is not None else None


def playlist_from_resource(resource: dict[str, Any]) -> dict[str, Any]:
    """Flatten a ``playlists.insert``/``playlists.list`` resource into columns."""
    snippet = resource.get("snippet") or {}
    return {
        "id": resource.get("id"),
        "title": snippet.get("title"),
        "published_at": snippet.get("publishedAt"),
        "etag": resource.get("etag"),
    }


def insert_playlist(conn: sqlite3.Connection, resource: dict[str, Any]) -> dict[str, Any]:
    """Insert (or refresh) a playlist from a YouTube resource and return it."""
    row = playlist_from_resource(resource)
    if not row["id"]:
        raise ValueError("YouTube playlist resource is missing an id")
    conn.execute(
        """
        INSERT INTO playlists (id, title, published_at, etag)
        VALUES (:id, :title, :published_at, :etag)
        ON CONFLICT (id) DO UPDATE SET
            title = excluded.title,
            published_at = excluded.published_at,
            etag = excluded.etag
        """,
        row,
    )
    return {field: row[field] for field in ("id", "title", "published_at")}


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
    orphaned = sorted(video_id for video_id in members if not _has_membership(conn, video_id))
    return {
        "id": playlist_id,
        "deleted": True,
        "memberships_removed": memberships_removed,
        "orphaned_video_ids": orphaned,
    }


def _has_membership(conn: sqlite3.Connection, video_id: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM playlist_videos WHERE video_id = ? LIMIT 1",
        (video_id,),
    ).fetchone()
    return row is not None
