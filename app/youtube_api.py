"""Facade over the YouTube Data API.

The sync engine and the REST API talk to this class instead of
``googleapiclient`` directly, so tests can substitute an in-memory fake without
touching the network or the OAuth machinery.

Methods return the raw API resource dicts (``id``, ``snippet``,
``contentDetails``, ``status``, ``etag``) rather than local dataclasses, which
keeps a fake and the real client indistinguishable to callers. Pagination and
the 50-id ``videos.list`` batching limit live here so callers never deal with
them.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from typing import Any

from googleapiclient.errors import HttpError

from app.youtube_client import build_youtube_service

PLAYLISTS_PART = "snippet,status"
PLAYLIST_ITEMS_PART = "snippet,contentDetails"
PLAYLIST_ITEM_WRITE_PART = "snippet"
VIDEOS_PART = "snippet,contentDetails"

#: YouTube caps ``maxResults`` and comma-separated ``id`` lists at 50.
BATCH_SIZE = 50


class PlaylistItemNotFoundError(LookupError):
    """Raised when a video is not an item of the expected playlist."""


class PlaylistNotFoundError(LookupError):
    """Raised when YouTube will not serve a playlist's items.

    ``playlists.list(mine=true)`` can return playlists that
    ``playlistItems.list`` then rejects with HTTP 404 ``playlistNotFound``.
    System playlists such as Watch later and Liked videos behave this way, and a
    playlist deleted between the two calls looks the same. Callers that only
    enumerate playlists (the sync engine) skip these instead of failing.
    """


class YouTubeAPI:
    """Thin wrapper around an authorized YouTube v3 service."""

    def __init__(self, service: Any) -> None:
        self._service = service

    def list_my_playlists(self) -> list[dict[str, Any]]:
        """Return every playlist owned by the authenticated account.

        Includes public and unlisted playlists; :mod:`app.sync` filters them.
        """
        return self._collect(self._service.playlists(), PLAYLISTS_PART, mine=True)

    def list_playlist_items(self, playlist_id: str) -> list[dict[str, Any]]:
        """Return all items of ``playlist_id`` in playlist order.

        Raises :class:`PlaylistNotFoundError` when YouTube returns 404: the
        playlist is gone or is one of the system playlists it will not serve.
        """
        try:
            return self._collect(
                self._service.playlistItems(),
                PLAYLIST_ITEMS_PART,
                playlistId=playlist_id,
            )
        except HttpError as exc:
            if exc.status_code == 404:
                raise PlaylistNotFoundError(playlist_id) from exc
            raise

    def find_playlist_item_id(self, playlist_id: str, video_id: str) -> str | None:
        """Return YouTube's item id for ``video_id`` in ``playlist_id``.

        ``playlistItems.delete`` and ``playlistItems.update`` address items by
        their playlist-item id, which the local schema intentionally does not
        mirror. Listing the playlist is the only way to resolve one, so it is
        done here instead of leaking the extra lookup into callers.
        """
        for item in self.list_playlist_items(playlist_id):
            if video_id_from_playlist_item(item) == video_id:
                return item.get("id")
        return None

    def get_videos(self, video_ids: Iterable[str]) -> list[dict[str, Any]]:
        """Return metadata for the requested ids that still exist.

        Requests are batched ``BATCH_SIZE`` ids at a time. Deleted or private
        videos simply do not appear in the result, so the returned list may be
        shorter than the request (or empty).
        """
        items: list[dict[str, Any]] = []
        for chunk in _chunks(_unique(video_ids), BATCH_SIZE):
            response = (
                self._service.videos()
                .list(part=VIDEOS_PART, id=",".join(chunk), maxResults=len(chunk))
                .execute()
            )
            items.extend(response.get("items", []))
        return items

    def create_playlist(self, title: str) -> dict[str, Any]:
        """Insert a private playlist and return the created resource."""
        body = {
            "snippet": {"title": title},
            "status": {"privacyStatus": "private"},
        }
        return self._service.playlists().insert(part=PLAYLISTS_PART, body=body).execute()

    def delete_playlist(self, playlist_id: str) -> None:
        """Delete a playlist on YouTube; its items go with it."""
        self._service.playlists().delete(id=playlist_id).execute()

    def insert_playlist_item(self, playlist_id: str, video_id: str) -> dict[str, Any]:
        """Append ``video_id`` to ``playlist_id`` and return the new item."""
        body = {
            "snippet": {
                "playlistId": playlist_id,
                "resourceId": {"kind": "youtube#video", "videoId": video_id},
            }
        }
        return (
            self._service.playlistItems().insert(part=PLAYLIST_ITEM_WRITE_PART, body=body).execute()
        )

    def delete_playlist_item(self, playlist_id: str, video_id: str) -> None:
        """Remove ``video_id`` from ``playlist_id``; resolve the item id first."""
        item_id = self._require_playlist_item_id(playlist_id, video_id)
        self._service.playlistItems().delete(id=item_id).execute()

    def update_playlist_item(
        self,
        playlist_id: str,
        video_id: str,
        position: int,
    ) -> dict[str, Any]:
        """Move ``video_id`` to ``position`` (zero-based) within a playlist."""
        item_id = self._require_playlist_item_id(playlist_id, video_id)
        body = {
            "id": item_id,
            "snippet": {
                "playlistId": playlist_id,
                "resourceId": {"kind": "youtube#video", "videoId": video_id},
                "position": position,
            },
        }
        return (
            self._service.playlistItems().update(part=PLAYLIST_ITEM_WRITE_PART, body=body).execute()
        )

    def _require_playlist_item_id(self, playlist_id: str, video_id: str) -> str:
        item_id = self.find_playlist_item_id(playlist_id, video_id)
        if not item_id:
            raise PlaylistItemNotFoundError(f"Video {video_id} is not in playlist {playlist_id}")
        return item_id

    @staticmethod
    def _collect(resource: Any, part: str, **kwargs: Any) -> list[dict[str, Any]]:
        """Walk every page of a ``list`` request and return the merged items."""
        items: list[dict[str, Any]] = []
        request = resource.list(part=part, maxResults=BATCH_SIZE, **kwargs)
        while request is not None:
            response = request.execute()
            items.extend(response.get("items", []))
            request = resource.list_next(request, response)
        return items


def build_client() -> YouTubeAPI:
    """Build the real client from the stored refresh token."""
    return YouTubeAPI(build_youtube_service())


def video_id_from_playlist_item(item: dict[str, Any]) -> str | None:
    """Extract the video id from the several shapes YouTube uses for items."""
    snippet = item.get("snippet") or {}
    content = item.get("contentDetails") or {}
    resource = snippet.get("resourceId") or {}
    return content.get("videoId") or snippet.get("videoId") or resource.get("videoId")


def _unique(values: Iterable[str]) -> list[str]:
    """Deduplicate while preserving order and dropping empty values."""
    return [value for value in dict.fromkeys(values) if value]


def _chunks(values: list[str], size: int) -> Iterator[list[str]]:
    for start in range(0, len(values), size):
        yield values[start : start + size]
