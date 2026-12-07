"""Presentation URLs for videos.

Templates and browser code receive these values from Python instead of
hard-coding external URLs. That keeps the HTML/JS free of literal network
addresses and gives every video a thumbnail even when the stored YouTube
thumbnail URL is missing.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

#: Public YouTube watch page for a video id.
WATCH_URL = "https://www.youtube.com/watch?v={video_id}"

#: YouTube's predictable thumbnail endpoint for a video id.
THUMBNAIL_URL = "https://i.ytimg.com/vi/{video_id}/mqdefault.jpg"


def watch_url(video_id: str) -> str:
    """Return the public watch URL for ``video_id``."""
    return WATCH_URL.format(video_id=quote(str(video_id), safe=""))


def thumbnail_url(video_id: str, stored: str | None) -> str:
    """Return the stored thumbnail, falling back to YouTube's default URL."""
    if stored:
        return stored
    return THUMBNAIL_URL.format(video_id=quote(str(video_id), safe=""))


def attach_media_urls(videos: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Add ``watch_url`` and a guaranteed ``thumbnail_url`` to every video."""
    return [
        {
            **video,
            "watch_url": watch_url(video["id"]),
            "thumbnail_url": thumbnail_url(video["id"], video.get("thumbnail_url")),
        }
        for video in videos
    ]
