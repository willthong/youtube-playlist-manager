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

from app.youtube_client import build_youtube_service

PLAYLISTS_PART = "snippet,status"
PLAYLIST_ITEMS_PART = "snippet,contentDetails"
VIDEOS_PART = "snippet,contentDetails"

#: YouTube caps ``maxResults`` and comma-separated ``id`` lists at 50.
BATCH_SIZE = 50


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
        """Return all items of ``playlist_id`` in playlist order."""
        return self._collect(
            self._service.playlistItems(),
            PLAYLIST_ITEMS_PART,
            playlistId=playlist_id,
        )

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


def _unique(values: Iterable[str]) -> list[str]:
    """Deduplicate while preserving order and dropping empty values."""
    return [value for value in dict.fromkeys(values) if value]


def _chunks(values: list[str], size: int) -> Iterator[list[str]]:
    for start in range(0, len(values), size):
        yield values[start : start + size]
