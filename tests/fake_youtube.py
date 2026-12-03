"""In-memory stand-in for :class:`app.youtube_api.YouTubeAPI`.

The fake keeps a playlist list, a video catalog and per-playlist ordered item
ids, and returns raw API resource dicts from the same read and write methods as
the real client, so the two stay interchangeable. Tests mutate the fake to
script "what happened on YouTube", then call ``app.sync.sync_all(fake)`` or a
REST endpoint with it. No network, no OAuth.
"""

from __future__ import annotations

from typing import Any

from app.youtube_api import BATCH_SIZE, PlaylistItemNotFoundError

DEFAULT_PUBLISHED_AT = "2024-01-01T00:00:00Z"


class FakeYouTubeAPI:
    """Scriptable fake implementing the read surface used by the sync engine."""

    def __init__(self) -> None:
        self.playlists: dict[str, dict[str, Any]] = {}
        self.videos: dict[str, dict[str, Any]] = {}
        self.items: dict[str, list[str]] = {}
        #: Recorded calls, handy for assertions about batching/pagination.
        self.playlist_requests = 0
        self.item_requests: list[str] = []
        self.video_batches: list[list[str]] = []
        #: Recorded mutations, handy for asserting the API pushed to YouTube.
        self.created_titles: list[str] = []
        self.deleted_playlist_ids: list[str] = []
        self.inserted_items: list[tuple[str, str]] = []
        self.deleted_items: list[tuple[str, str]] = []
        self.updated_items: list[tuple[str, str, int]] = []
        #: Set to an exception to make the matching write fail like YouTube would.
        self.create_error: Exception | None = None
        self.delete_error: Exception | None = None
        self.insert_item_error: Exception | None = None
        self.delete_item_error: Exception | None = None
        self.update_item_error: Exception | None = None
        #: Set to an exception to make ``videos.list`` fail mid-sync.
        self.videos_error: Exception | None = None
        #: Per-playlist exceptions raised by ``list_playlist_items``, e.g. a
        #: ``PlaylistNotFoundError`` for a system playlist YouTube will not serve.
        self.item_errors: dict[str, Exception] = {}
        self._playlist_counter = 0

    # -- scripting "what happened on YouTube" ------------------------------
    def add_playlist(
        self,
        playlist_id: str,
        title: str,
        *,
        privacy: str = "private",
        published_at: str = DEFAULT_PUBLISHED_AT,
    ) -> dict[str, Any]:
        """Create a playlist owned by the account (any privacy status)."""
        playlist = {
            "kind": "youtube#playlist",
            "etag": f"playlist-etag-{playlist_id}",
            "id": playlist_id,
            "snippet": {"title": title, "publishedAt": published_at},
            "status": {"privacyStatus": privacy},
        }
        self.playlists[playlist_id] = playlist
        self.items[playlist_id] = []
        return playlist

    def add_video(
        self,
        video_id: str,
        title: str | None = None,
        *,
        channel: str = "Test Channel",
        duration: str = "PT1M0S",
        published_at: str = DEFAULT_PUBLISHED_AT,
        thumbnail_url: str = "https://example.test/thumb.jpg",
    ) -> dict[str, Any]:
        """Add a video that currently exists on YouTube."""
        video = {
            "kind": "youtube#video",
            "etag": f"video-etag-{video_id}",
            "id": video_id,
            "snippet": {
                "title": title or f"Video {video_id}",
                "channelTitle": channel,
                "channelId": f"channel-{channel}",
                "publishedAt": published_at,
                "thumbnails": {"default": {"url": thumbnail_url}},
            },
            "contentDetails": {"duration": duration},
        }
        self.videos[video_id] = video
        return video

    def add_to_playlist(self, playlist_id: str, video_id: str, position: int | None = None) -> None:
        """Append a video (or insert it at ``position``) on YouTube."""
        ids = self.items.setdefault(playlist_id, [])
        if position is None or position >= len(ids):
            ids.append(video_id)
        else:
            ids.insert(position, video_id)

    def remove_from_playlist(self, playlist_id: str, video_id: str) -> None:
        """Remove one membership on YouTube; the video itself still exists."""
        self.items[playlist_id].remove(video_id)

    def set_playlist_items(self, playlist_id: str, video_ids: list[str]) -> None:
        """Replace a playlist's contents/order in one step."""
        self.items[playlist_id] = list(video_ids)

    def delete_playlist(self, playlist_id: str) -> None:
        """Delete a playlist on YouTube; its items go with it."""
        if self.delete_error is not None:
            raise self.delete_error
        self.deleted_playlist_ids.append(playlist_id)
        self.playlists.pop(playlist_id, None)
        self.items.pop(playlist_id, None)

    def delete_video(self, video_id: str, *, keep_in_playlists: bool = False) -> None:
        """Delete a video from YouTube.

        With ``keep_in_playlists`` the id stays in playlist items while
        ``videos.list`` stops returning it, which mirrors a video turned private
        (YouTube keeps private ids in playlists but hides their metadata).
        """
        self.videos.pop(video_id, None)
        if keep_in_playlists:
            return
        for ids in self.items.values():
            while video_id in ids:
                ids.remove(video_id)

    # -- YouTubeAPI write surface ------------------------------------------
    def insert_playlist_item(self, playlist_id: str, video_id: str) -> dict[str, Any]:
        """Append a video to a playlist and return the created item resource."""
        if self.insert_item_error is not None:
            raise self.insert_item_error
        ids = self.items.setdefault(playlist_id, [])
        ids.append(video_id)
        self.inserted_items.append((playlist_id, video_id))
        return self._playlist_item_resource(playlist_id, video_id, len(ids) - 1)

    def delete_playlist_item(self, playlist_id: str, video_id: str) -> None:
        """Remove a video from a playlist, finding it by playlist + video id."""
        if self.delete_item_error is not None:
            raise self.delete_item_error
        ids = self.items.get(playlist_id, [])
        if video_id not in ids:
            raise PlaylistItemNotFoundError(f"Video {video_id} is not in playlist {playlist_id}")
        ids.remove(video_id)
        self.deleted_items.append((playlist_id, video_id))

    def update_playlist_item(
        self,
        playlist_id: str,
        video_id: str,
        position: int,
    ) -> dict[str, Any]:
        """Move a playlist item to a zero-based position, shifting the rest."""
        if self.update_item_error is not None:
            raise self.update_item_error
        ids = self.items.get(playlist_id, [])
        if video_id not in ids:
            raise PlaylistItemNotFoundError(f"Video {video_id} is not in playlist {playlist_id}")
        ids.remove(video_id)
        target = max(0, min(position, len(ids)))
        ids.insert(target, video_id)
        self.updated_items.append((playlist_id, video_id, position))
        return self._playlist_item_resource(playlist_id, video_id, target)

    def create_playlist(self, title: str) -> dict[str, Any]:
        """Insert a private playlist and return the created resource."""
        if self.create_error is not None:
            raise self.create_error
        self._playlist_counter += 1
        playlist_id = f"fake-playlist-{self._playlist_counter}"
        self.created_titles.append(title)
        return self.add_playlist(playlist_id, title, privacy="private")

    # -- YouTubeAPI read surface -------------------------------------------
    def list_my_playlists(self) -> list[dict[str, Any]]:
        """Return every playlist, public/unlisted included (as ``mine=true``)."""
        self.playlist_requests += 1
        return [dict(playlist) for playlist in self.playlists.values()]

    def list_playlist_items(self, playlist_id: str) -> list[dict[str, Any]]:
        """Return a playlist's items in order, positions starting at zero."""
        self.item_requests.append(playlist_id)
        error = self.item_errors.get(playlist_id)
        if error is not None:
            raise error
        return [
            self._playlist_item_resource(playlist_id, video_id, index)
            for index, video_id in enumerate(self.items.get(playlist_id, []))
        ]

    def get_videos(self, video_ids: list[str]) -> list[dict[str, Any]]:
        """Return metadata only for ids that still exist, like ``videos.list``.

        Requests are deduplicated and split at :data:`app.youtube_api.BATCH_SIZE`,
        mirroring the real facade. ``video_batches`` records every requested
        batch even when ``videos_error`` makes the call fail, so tests can assert
        batching and rollback together.
        """
        requested = list(dict.fromkeys(video_ids))
        found: list[dict[str, Any]] = []
        for start in range(0, len(requested), BATCH_SIZE):
            batch = requested[start : start + BATCH_SIZE]
            self.video_batches.append(batch)
            if self.videos_error is not None:
                raise self.videos_error
            found.extend(self.videos[video_id] for video_id in batch if video_id in self.videos)
        return found

    @staticmethod
    def _playlist_item_resource(
        playlist_id: str,
        video_id: str,
        position: int,
    ) -> dict[str, Any]:
        return {
            "kind": "youtube#playlistItem",
            "etag": f"item-etag-{playlist_id}-{video_id}-{position}",
            "id": f"{playlist_id}:{video_id}",
            "snippet": {
                "playlistId": playlist_id,
                "videoId": video_id,
                "position": position,
                "resourceId": {"kind": "youtube#video", "videoId": video_id},
            },
            "contentDetails": {"videoId": video_id},
        }
