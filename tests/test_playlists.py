"""Interface tests for the local playlist/video persistence module."""

from __future__ import annotations

import sqlite3
from typing import Any

from app import playlists


def playlist_resource(
    playlist_id: str | None,
    *,
    title: str | None = "Mine",
    published_at: str | None = "2024-01-01T00:00:00Z",
    etag: str | None = "playlist-etag",
) -> dict[str, Any]:
    resource: dict[str, Any] = {"etag": etag}
    if playlist_id is not None:
        resource["id"] = playlist_id
    resource["snippet"] = {"title": title, "publishedAt": published_at}
    return resource


def video_resource(
    video_id: str | None,
    *,
    title: str | None = "Video",
    channel: str | None = "Channel",
    duration: str | None = "PT1M2S",
    etag: str | None = "video-etag",
) -> dict[str, Any]:
    resource: dict[str, Any] = {"etag": etag}
    if video_id is not None:
        resource["id"] = video_id
    resource["snippet"] = {
        "title": title,
        "channelTitle": channel,
        "channelId": "channel-1",
        "publishedAt": "2024-02-02T00:00:00Z",
        "thumbnails": {"default": {"url": "https://example.test/thumb.jpg"}},
    }
    content: dict[str, Any] = {}
    if duration is not None:
        content["duration"] = duration
    resource["contentDetails"] = content
    return resource


def stored_playlist(conn: sqlite3.Connection, playlist_id: str) -> sqlite3.Row:
    return conn.execute("SELECT * FROM playlists WHERE id = ?", (playlist_id,)).fetchone()


def stored_video(conn: sqlite3.Connection, video_id: str) -> sqlite3.Row:
    return conn.execute("SELECT * FROM videos WHERE id = ?", (video_id,)).fetchone()


def test_upsert_playlist_adds_skips_and_updates_only_changed_fields(
    conn: sqlite3.Connection,
) -> None:
    assert playlists.upsert_playlist(conn, playlist_resource("p1")) == "added"
    conn.execute("UPDATE playlists SET hidden = 1 WHERE id = 'p1'")

    # A missing id is ignored, and an unchanged resource is not an update.
    assert playlists.upsert_playlist(conn, playlist_resource(None)) is None
    assert playlists.upsert_playlist(conn, playlist_resource("p1")) is None

    assert playlists.upsert_playlist(conn, playlist_resource("p1", title="Renamed")) == "updated"
    row = stored_playlist(conn, "p1")
    assert row["title"] == "Renamed"
    assert row["hidden"] == 1  # local preference survives the YouTube refresh
    assert row["published_at"] == "2024-01-01T00:00:00Z"


def test_upsert_playlist_does_not_clear_fields_youtube_omits(
    conn: sqlite3.Connection,
) -> None:
    playlists.upsert_playlist(conn, playlist_resource("p1", etag="old"))
    assert playlists.upsert_playlist(conn, playlist_resource("p1", etag=None)) is None

    assert stored_playlist(conn, "p1")["etag"] == "old"


def test_video_from_resource_maps_metadata_and_duration() -> None:
    row = playlists.video_from_resource(
        video_resource("v1", title="Title", channel="Maker", duration="PT1H2M3S")
    )

    assert row == {
        "id": "v1",
        "title": "Title",
        "channel": "Maker",
        "channel_id": "channel-1",
        "duration": 3723,
        "published_at": "2024-02-02T00:00:00Z",
        "thumbnail_url": "https://example.test/thumb.jpg",
        "etag": "video-etag",
    }


def test_upsert_video_adds_updates_and_preserves_omitted_metadata(
    conn: sqlite3.Connection,
) -> None:
    assert playlists.upsert_video(conn, video_resource("v1")) == "added"
    assert playlists.upsert_video(conn, video_resource("v1")) is None

    assert (
        playlists.upsert_video(conn, video_resource("v1", title="Renamed", channel=None))
        == "updated"
    )
    row = stored_video(conn, "v1")
    assert row["title"] == "Renamed"
    assert row["channel"] == "Channel"  # missing field did not clear it
    assert row["duration"] == 62
    assert row["status"] == playlists.AVAILABLE


def test_upsert_video_restores_a_video_youtube_serves_again(
    conn: sqlite3.Connection,
) -> None:
    playlists.mark_video_unavailable(conn, "v1")
    assert stored_video(conn, "v1")["status"] == playlists.UNAVAILABLE

    assert playlists.upsert_video(conn, video_resource("v1")) == "updated"
    assert stored_video(conn, "v1")["status"] == playlists.AVAILABLE


def test_mark_video_unavailable_inserts_once_and_then_reports_no_change(
    conn: sqlite3.Connection,
) -> None:
    assert playlists.mark_video_unavailable(conn, "missing") is True
    assert stored_video(conn, "missing")["status"] == playlists.UNAVAILABLE
    assert playlists.mark_video_unavailable(conn, "missing") is False

    playlists.upsert_video(conn, video_resource("v1"))
    assert playlists.mark_video_unavailable(conn, "v1") is True
    assert playlists.mark_video_unavailable(conn, "v1") is False
