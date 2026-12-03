"""Pull-and-reconcile sync engine.

:func:`sync_all` imports the account's **private** playlists from YouTube and
reconciles the local tables. YouTube always wins for playlist membership and
order; notes live only in this app and are never read or written by the sync.

Reconcile rules
---------------
* Only ``privacyStatus == 'private'`` playlists are imported. Public and
  unlisted playlists are ignored, and a playlist flipped to public/unlisted is
  treated as gone.
* Videos still returned by ``videos.list`` are inserted (new) or refreshed
  (existing metadata).
* A video ``videos.list`` does not return (deleted or made private) is marked
  ``status = 'unavailable'`` and every one of its memberships is removed. Its
  note is kept, so the video becomes an orphan.
* A video that is still on YouTube but no longer in any imported playlist keeps
  its row as ``available`` with no memberships.
* A playlist that disappeared from YouTube is deleted locally; its memberships
  go with it while orphaned videos and their notes survive.
* A playlist YouTube lists but refuses to serve (404 ``playlistNotFound``, as
  system playlists like Watch later do) is treated as absent: it is not
  imported, and a local copy is removed. One unreadable playlist never fails
  the whole sync; other upstream errors still abort and roll back.
* Memberships are mirrored exactly, including ``position``.
* Nothing but playlists and memberships is ever hard-deleted.

The engine performs no network I/O itself and is not wired into request
handling. Pass a client implementing the read methods of
:class:`app.youtube_api.YouTubeAPI` (a fake in tests) or let it build the real
one from the stored refresh token.

The returned summary is a flat ``dict`` of counters for the API/UI (issue #9):
``playlists_added``, ``playlists_updated``, ``playlists_removed``,
``videos_added``, ``videos_updated``, ``videos_unavailable``,
``memberships_added``, ``memberships_updated``, ``memberships_removed``, the
``skipped_playlists`` the sync left out (with their ids, titles, reasons and
privacy statuses) and the recorded ``last_sync_at`` timestamp.
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
from datetime import UTC, datetime
from typing import Any

from app.db import get_db
from app.youtube_api import PlaylistNotFoundError, YouTubeAPI, build_client

logger = logging.getLogger(__name__)

#: ``app_state`` key holding the UTC ISO-8601 timestamp of the last successful sync.
LAST_SYNC_KEY = "last_sync_at"

#: ``app_state`` key holding a JSON list of the playlists the last sync skipped.
LAST_SYNC_SKIPS_KEY = "last_sync_skips"

AVAILABLE = "available"
UNAVAILABLE = "unavailable"
PRIVATE = "private"

#: Summary counters, all zero before the first change is applied.
SUMMARY_COUNTERS: tuple[str, ...] = (
    "playlists_added",
    "playlists_updated",
    "playlists_removed",
    "videos_added",
    "videos_updated",
    "videos_unavailable",
    "memberships_added",
    "memberships_updated",
    "memberships_removed",
)

_VIDEO_FIELDS: tuple[str, ...] = (
    "title",
    "channel",
    "channel_id",
    "duration",
    "published_at",
    "thumbnail_url",
    "etag",
)

_PLAYLIST_FIELDS: tuple[str, ...] = ("title", "published_at", "etag")

_DURATION_RE = re.compile(
    r"P(?:(?P<days>\d+)D)?"
    r"(?:T(?:(?P<hours>\d+)H)?(?:(?P<minutes>\d+)M)?(?:(?P<seconds>\d+)S)?)?"
)


def sync_all(
    client: YouTubeAPI | None = None,
    *,
    conn: sqlite3.Connection | None = None,
) -> dict[str, Any]:
    """Pull YouTube state and reconcile it into the local database.

    Returns the summary dict described in the module docstring. Everything is
    applied in one transaction: an error from the client rolls the sync back.
    """
    api = client if client is not None else build_client()
    connection = conn if conn is not None else get_db()
    summary: dict[str, Any] = dict.fromkeys(SUMMARY_COUNTERS, 0)

    try:
        readable, remote_items, skipped_playlists = _readable_playlists(api)
        remote_playlist_ids = set(remote_items)

        _upsert_playlists(connection, readable, summary)
        _delete_missing_playlists(connection, remote_playlist_ids, summary)

        local_memberships = _local_memberships(connection)
        local_videos = _local_videos(connection)

        remote_video_ids = {item["video_id"] for items in remote_items.values() for item in items}
        # Videos that dropped out of every playlist still deserve one lookup: a
        # video removed from a playlist is not necessarily gone from YouTube.
        ids_to_fetch = remote_video_ids | {
            video_id
            for video_id, video in local_videos.items()
            if video["status"] == AVAILABLE and video_id not in remote_video_ids
        }
        fetched = {
            video["id"]: video
            for video in api.get_videos(sorted(ids_to_fetch))
            if video.get("id") in ids_to_fetch
        }

        unavailable: set[str] = set()
        for video_id in sorted(ids_to_fetch):
            metadata = fetched.get(video_id)
            if metadata is None:
                if _mark_unavailable(connection, video_id, local_videos.get(video_id)):
                    summary["videos_unavailable"] += 1
                unavailable.add(video_id)
            else:
                _apply_metadata(connection, metadata, summary)

        summary["memberships_removed"] += _drop_memberships(connection, unavailable)

        for playlist_id, items in remote_items.items():
            _mirror_memberships(
                connection,
                playlist_id,
                items,
                local_memberships.get(playlist_id, {}),
                unavailable,
                summary,
            )

        last_sync_at = datetime.now(UTC).isoformat()
        _set_state(connection, LAST_SYNC_KEY, last_sync_at)
        _set_state(connection, LAST_SYNC_SKIPS_KEY, json.dumps(skipped_playlists))
        summary["last_sync_at"] = last_sync_at
        summary["skipped_playlists"] = skipped_playlists
        connection.commit()
    except BaseException:
        connection.rollback()
        raise

    return summary


def get_last_sync_at(conn: sqlite3.Connection | None = None) -> str | None:
    """Return the recorded ``last_sync_at`` value, or ``None`` before a sync."""
    connection = conn if conn is not None else get_db()
    return _get_state(connection, LAST_SYNC_KEY)


def get_last_sync_skips(conn: sqlite3.Connection | None = None) -> list[dict[str, Any]]:
    """Return the playlists skipped by the last successful sync.

    Returns ``[]`` when no sync has recorded a value yet or the stored JSON is
    unusable, so callers never have to guard the result.
    """
    connection = conn if conn is not None else get_db()
    value = _get_state(connection, LAST_SYNC_SKIPS_KEY)
    if value is None:
        return []
    try:
        decoded = json.loads(value)
    except TypeError, ValueError:
        return []
    return decoded if isinstance(decoded, list) else []


def _readable_playlists(
    api: YouTubeAPI,
) -> tuple[list[dict[str, Any]], dict[str, list[dict[str, Any]]], list[dict[str, Any]]]:
    """Read private playlists and their items, recording every playlist skipped.

    Returns the playlists that were read successfully, their items, and one
    skip entry per playlist left out, in the order YouTube listed them. A
    missing privacy status counts as private. Public and unlisted playlists are
    not manageable here. A 404 means the playlist is a system playlist (Watch
    later, Liked videos) or was deleted after being listed; either way it is
    left out instead of failing the whole reconcile.
    """
    readable: list[dict[str, Any]] = []
    items_by_playlist: dict[str, list[dict[str, Any]]] = {}
    skipped: list[dict[str, Any]] = []
    for playlist in api.list_my_playlists():
        playlist_id = playlist.get("id")
        if not playlist_id:
            continue
        status = playlist.get("status") or {}
        privacy = status.get("privacyStatus")
        if privacy is not None and privacy != PRIVATE:
            skipped.append(_skip_entry(playlist, "not_private", privacy))
            continue
        try:
            items = _fetch_items(api, playlist_id)
        except PlaylistNotFoundError:
            skipped.append(_skip_entry(playlist, "unreadable", privacy))
            continue
        readable.append(playlist)
        items_by_playlist[playlist_id] = items
    return readable, items_by_playlist, skipped


def _skip_entry(playlist: dict[str, Any], reason: str, privacy: str | None) -> dict[str, Any]:
    """Describe one skipped playlist and log why it was left out."""
    playlist_id = str(playlist.get("id"))
    title = (playlist.get("snippet") or {}).get("title")
    label = f"'{title}' ({playlist_id})" if title else f"({playlist_id})"
    logger.warning("Skipping YouTube playlist %s: %s", label, reason)
    return {
        "id": playlist_id,
        "title": title,
        "reason": reason,
        "privacy_status": privacy,
    }


def _fetch_items(api: YouTubeAPI, playlist_id: str) -> list[dict[str, Any]]:
    """Read one playlist's items as ``{video_id, position, etag}`` dicts."""
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, raw in enumerate(api.list_playlist_items(playlist_id)):
        snippet = raw.get("snippet") or {}
        content = raw.get("contentDetails") or {}
        resource = snippet.get("resourceId") or {}
        video_id = content.get("videoId") or snippet.get("videoId") or resource.get("videoId")
        if not video_id or video_id in seen:
            continue
        seen.add(video_id)
        position = snippet.get("position")
        items.append(
            {
                "video_id": video_id,
                "position": index if position is None else position,
                "etag": raw.get("etag"),
            }
        )
    return items


def _local_memberships(
    connection: sqlite3.Connection,
) -> dict[str, dict[str, sqlite3.Row]]:
    """Index local memberships as ``playlist_id -> video_id -> row``."""
    memberships: dict[str, dict[str, sqlite3.Row]] = {}
    rows = connection.execute("SELECT playlist_id, video_id, position, etag FROM playlist_videos")
    for row in rows:
        memberships.setdefault(row["playlist_id"], {})[row["video_id"]] = row
    return memberships


def _local_videos(connection: sqlite3.Connection) -> dict[str, sqlite3.Row]:
    """Index local videos by id (id and status are all the sync needs up-front)."""
    return {row["id"]: row for row in connection.execute("SELECT id, status FROM videos")}


def _upsert_playlists(
    connection: sqlite3.Connection,
    playlists: list[dict[str, Any]],
    summary: dict[str, Any],
) -> None:
    """Insert new playlists and refresh changed metadata on existing ones."""
    for playlist in playlists:
        row = _playlist_row(playlist)
        playlist_id = row["id"]
        if not playlist_id:
            continue

        existing = connection.execute(
            "SELECT * FROM playlists WHERE id = ?", (playlist_id,)
        ).fetchone()
        if existing is None:
            connection.execute(
                "INSERT INTO playlists (id, title, published_at, etag) VALUES (?, ?, ?, ?)",
                (playlist_id, row["title"], row["published_at"], row["etag"]),
            )
            summary["playlists_added"] += 1
            continue

        changes = {
            field: row[field]
            for field in _PLAYLIST_FIELDS
            if row[field] is not None and existing[field] != row[field]
        }
        if changes:
            assignments = ", ".join(f"{field} = ?" for field in changes)
            connection.execute(
                f"UPDATE playlists SET {assignments} WHERE id = ?",
                (*changes.values(), playlist_id),
            )
            summary["playlists_updated"] += 1


def _delete_missing_playlists(
    connection: sqlite3.Connection,
    remote_ids: set[str],
    summary: dict[str, Any],
) -> None:
    """Delete playlists YouTube no longer lists; videos and notes survive."""
    local_ids = {row["id"] for row in connection.execute("SELECT id FROM playlists")}
    for playlist_id in sorted(local_ids - remote_ids):
        removed = connection.execute(
            "DELETE FROM playlist_videos WHERE playlist_id = ?", (playlist_id,)
        ).rowcount
        connection.execute("DELETE FROM playlists WHERE id = ?", (playlist_id,))
        summary["playlists_removed"] += 1
        summary["memberships_removed"] += removed


def _apply_metadata(
    connection: sqlite3.Connection,
    metadata: dict[str, Any],
    summary: dict[str, Any],
) -> None:
    """Insert or refresh one video row from a ``videos.list`` resource."""
    row = _video_row(metadata)
    video_id = row["id"]
    if not video_id:
        return

    existing = connection.execute("SELECT * FROM videos WHERE id = ?", (video_id,)).fetchone()
    if existing is None:
        connection.execute(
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
        summary["videos_added"] += 1
        return

    # Never clobber a column the API omitted this time; always restore status.
    changes = {
        field: row[field]
        for field in _VIDEO_FIELDS
        if row[field] is not None and existing[field] != row[field]
    }
    if existing["status"] != AVAILABLE:
        changes["status"] = AVAILABLE
    if not changes:
        return

    assignments = ", ".join(f"{field} = ?" for field in changes)
    connection.execute(
        f"UPDATE videos SET {assignments} WHERE id = ?",
        (*changes.values(), video_id),
    )
    summary["videos_updated"] += 1


def _mark_unavailable(
    connection: sqlite3.Connection,
    video_id: str,
    existing: sqlite3.Row | None,
) -> bool:
    """Flag a video unavailable; return whether the row actually changed."""
    if existing is None:
        connection.execute("INSERT INTO videos (id, status) VALUES (?, ?)", (video_id, UNAVAILABLE))
        return True
    if existing["status"] == AVAILABLE:
        connection.execute("UPDATE videos SET status = ? WHERE id = ?", (UNAVAILABLE, video_id))
        return True
    return False


def _drop_memberships(connection: sqlite3.Connection, video_ids: set[str]) -> int:
    """Remove every membership of the given videos; return the rows deleted."""
    removed = 0
    for video_id in sorted(video_ids):
        removed += connection.execute(
            "DELETE FROM playlist_videos WHERE video_id = ?", (video_id,)
        ).rowcount
    return removed


def _mirror_memberships(
    connection: sqlite3.Connection,
    playlist_id: str,
    items: list[dict[str, Any]],
    current: dict[str, sqlite3.Row],
    unavailable: set[str],
    summary: dict[str, Any],
) -> None:
    """Make local memberships match YouTube exactly, positions included."""
    desired: dict[str, dict[str, Any]] = {}
    for item in items:
        video_id = item["video_id"]
        if video_id and video_id not in unavailable:
            desired.setdefault(video_id, item)

    for video_id, item in desired.items():
        existing = current.get(video_id)
        if existing is None:
            connection.execute(
                """
                INSERT INTO playlist_videos (playlist_id, video_id, position, etag)
                VALUES (?, ?, ?, ?)
                """,
                (playlist_id, video_id, item["position"], item["etag"]),
            )
            summary["memberships_added"] += 1
        elif (existing["position"], existing["etag"]) != (item["position"], item["etag"]):
            connection.execute(
                """
                UPDATE playlist_videos SET position = ?, etag = ?
                WHERE playlist_id = ? AND video_id = ?
                """,
                (item["position"], item["etag"], playlist_id, video_id),
            )
            summary["memberships_updated"] += 1

    for video_id in current.keys() - desired.keys():
        # Unavailable videos were already dropped above; only count real rows.
        summary["memberships_removed"] += connection.execute(
            "DELETE FROM playlist_videos WHERE playlist_id = ? AND video_id = ?",
            (playlist_id, video_id),
        ).rowcount


def _playlist_row(playlist: dict[str, Any]) -> dict[str, Any]:
    snippet = playlist.get("snippet") or {}
    return {
        "id": playlist.get("id"),
        "title": snippet.get("title"),
        "published_at": snippet.get("publishedAt"),
        "etag": playlist.get("etag"),
    }


def _video_row(video: dict[str, Any]) -> dict[str, Any]:
    snippet = video.get("snippet") or {}
    content = video.get("contentDetails") or {}
    thumbnails = snippet.get("thumbnails") or {}
    thumbnail = thumbnails.get("default") or thumbnails.get("medium") or {}
    return {
        "id": video.get("id"),
        "title": snippet.get("title"),
        "channel": snippet.get("channelTitle"),
        "channel_id": snippet.get("channelId"),
        "duration": _parse_duration(content.get("duration")),
        "published_at": snippet.get("publishedAt"),
        "thumbnail_url": thumbnail.get("url"),
        "etag": video.get("etag"),
    }


def _parse_duration(value: str | None) -> int | None:
    """Convert an ISO-8601 duration such as ``PT1H2M3S`` into seconds."""
    if not value:
        return None
    match = _DURATION_RE.fullmatch(value)
    if match is None:
        return None
    parts = {name: int(amount) if amount else 0 for name, amount in match.groupdict().items()}
    return parts["days"] * 86400 + parts["hours"] * 3600 + parts["minutes"] * 60 + parts["seconds"]


def _get_state(connection: sqlite3.Connection, key: str) -> str | None:
    """Return the stored ``app_state`` value for ``key``, or ``None`` if unset."""
    row = connection.execute("SELECT value FROM app_state WHERE key = ?", (key,)).fetchone()
    return row["value"] if row is not None else None


def _set_state(connection: sqlite3.Connection, key: str, value: str) -> None:
    connection.execute(
        """
        INSERT INTO app_state (key, value) VALUES (?, ?)
        ON CONFLICT (key) DO UPDATE SET value = excluded.value
        """,
        (key, value),
    )
