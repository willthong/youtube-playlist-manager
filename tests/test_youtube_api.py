"""Tests for the read-only YouTube API facade (fake service, no network)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from googleapiclient.errors import HttpError

from app import youtube_api


class FakeRequest:
    """Stand-in for a googleapiclient HttpRequest."""

    def __init__(self, response: dict[str, Any]) -> None:
        self._response = response

    def execute(self) -> dict[str, Any]:
        return self._response


class FakeCollection:
    """Paged collection whose ``list``/``list_next`` walk canned responses."""

    def __init__(
        self,
        pages: list[dict[str, Any]],
        *,
        insert_response: dict[str, Any] | None = None,
        update_response: dict[str, Any] | None = None,
    ) -> None:
        self.pages = pages
        self.error: Exception | None = None
        self.calls: list[dict[str, Any]] = []
        self.write_calls: list[tuple[str, dict[str, Any]]] = []
        self.insert_response = insert_response or {}
        self.update_response = update_response or {}
        self._cursor = 0

    def list(self, **kwargs: Any) -> FakeRequest:
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        self._cursor = 0
        return FakeRequest(self.pages[0] if self.pages else {"items": []})

    def list_next(self, request: FakeRequest, response: dict[str, Any]) -> FakeRequest | None:
        self._cursor += 1
        if self._cursor >= len(self.pages):
            return None
        return FakeRequest(self.pages[self._cursor])

    def insert(self, **kwargs: Any) -> FakeRequest:
        self.write_calls.append(("insert", kwargs))
        return FakeRequest(self.insert_response)

    def delete(self, **kwargs: Any) -> FakeRequest:
        self.write_calls.append(("delete", kwargs))
        return FakeRequest({})

    def update(self, **kwargs: Any) -> FakeRequest:
        self.write_calls.append(("update", kwargs))
        return FakeRequest(self.update_response)


class FakeVideosCollection:
    """``videos.list`` that records id chunks and omits unknown ids."""

    def __init__(self, catalog: dict[str, dict[str, Any]]) -> None:
        self.catalog = catalog
        self.calls: list[dict[str, Any]] = []

    def list(self, **kwargs: Any) -> FakeRequest:
        self.calls.append(kwargs)
        ids = kwargs["id"].split(",")
        return FakeRequest(
            {"items": [self.catalog[video_id] for video_id in ids if video_id in self.catalog]}
        )


class FakeService:
    def __init__(
        self,
        *,
        playlists: list[dict[str, Any]] | None = None,
        playlist_items: list[dict[str, Any]] | None = None,
        videos: dict[str, dict[str, Any]] | None = None,
        insert_response: dict[str, Any] | None = None,
        item_insert_response: dict[str, Any] | None = None,
        item_update_response: dict[str, Any] | None = None,
    ) -> None:
        self.playlists_collection = FakeCollection(playlists or [], insert_response=insert_response)
        self.playlist_items_collection = FakeCollection(
            playlist_items or [],
            insert_response=item_insert_response,
            update_response=item_update_response,
        )
        self.videos_collection = FakeVideosCollection(videos or {})

    def playlists(self) -> FakeCollection:
        return self.playlists_collection

    def playlistItems(self) -> FakeCollection:
        return self.playlist_items_collection

    def videos(self) -> FakeVideosCollection:
        return self.videos_collection


def test_list_my_playlists_paginates_and_asks_for_private_metadata() -> None:
    service = FakeService(
        playlists=[
            {"items": [{"id": "p1"}], "nextPageToken": "next"},
            {"items": [{"id": "p2"}]},
        ]
    )

    items = youtube_api.YouTubeAPI(service).list_my_playlists()

    assert [item["id"] for item in items] == ["p1", "p2"]
    assert service.playlists_collection.calls == [
        {"part": youtube_api.PLAYLISTS_PART, "maxResults": 50, "mine": True}
    ]
    assert "status" in youtube_api.PLAYLISTS_PART


def test_list_playlist_items_paginates_for_the_requested_playlist() -> None:
    service = FakeService(
        playlist_items=[
            {"items": [{"id": "i1"}], "nextPageToken": "next"},
            {"items": [{"id": "i2"}]},
        ]
    )

    items = youtube_api.YouTubeAPI(service).list_playlist_items("p1")

    assert [item["id"] for item in items] == ["i1", "i2"]
    assert service.playlist_items_collection.calls == [
        {
            "part": youtube_api.PLAYLIST_ITEMS_PART,
            "maxResults": 50,
            "playlistId": "p1",
        }
    ]


def test_list_playlist_items_maps_404_to_playlist_not_found(
    youtube_http_error: Callable[..., HttpError],
) -> None:
    service = FakeService()
    service.playlist_items_collection.error = youtube_http_error(
        404,
        "The playlist identified with the request's playlistId parameter cannot be found.",
        youtube_reason="playlistNotFound",
        youtube_status="NOT_FOUND",
    )

    with pytest.raises(youtube_api.PlaylistNotFoundError):
        youtube_api.YouTubeAPI(service).list_playlist_items("WL")


def test_list_playlist_items_leaves_other_errors_alone(
    youtube_http_error: Callable[..., HttpError],
) -> None:
    service = FakeService()
    service.playlist_items_collection.error = youtube_http_error(503, "backend down")

    with pytest.raises(HttpError):
        youtube_api.YouTubeAPI(service).list_playlist_items("p1")


def test_get_videos_batches_fifty_ids_and_skips_missing_videos() -> None:
    catalog = {f"v{index:03d}": {"id": f"v{index:03d}"} for index in range(119)}
    service = FakeService(videos=catalog)
    requested = [f"v{index:03d}" for index in range(120)]

    items = youtube_api.YouTubeAPI(service).get_videos(requested)

    assert len(items) == 119
    chunks = [call["id"].split(",") for call in service.videos_collection.calls]
    assert [len(chunk) for chunk in chunks] == [50, 50, 20]
    assert [call["maxResults"] for call in service.videos_collection.calls] == [50, 50, 20]
    assert [video_id for chunk in chunks for video_id in chunk] == requested
    assert all(call["part"] == youtube_api.VIDEOS_PART for call in service.videos_collection.calls)


def test_get_videos_deduplicates_ids_and_stops_early_when_empty() -> None:
    service = FakeService(videos={"v1": {"id": "v1"}})
    api = youtube_api.YouTubeAPI(service)

    assert [video["id"] for video in api.get_videos(["v1", "v1", "", "v1"])] == ["v1"]
    assert service.videos_collection.calls[0]["id"] == "v1"

    assert api.get_videos([]) == []
    assert len(service.videos_collection.calls) == 1


def test_create_playlist_inserts_a_private_playlist() -> None:
    created = {"id": "p1", "snippet": {"title": "Mix"}}
    service = FakeService(insert_response=created)

    assert youtube_api.YouTubeAPI(service).create_playlist("Mix") is created
    assert service.playlists_collection.write_calls == [
        (
            "insert",
            {
                "part": youtube_api.PLAYLISTS_PART,
                "body": {
                    "snippet": {"title": "Mix"},
                    "status": {"privacyStatus": "private"},
                },
            },
        )
    ]


def test_delete_playlist_deletes_by_id() -> None:
    service = FakeService()

    assert youtube_api.YouTubeAPI(service).delete_playlist("p1") is None
    assert service.playlists_collection.write_calls == [("delete", {"id": "p1"})]


def test_insert_playlist_item_posts_the_video_resource() -> None:
    created = {"id": "i1", "snippet": {"position": 2}}
    service = FakeService(item_insert_response=created)

    assert youtube_api.YouTubeAPI(service).insert_playlist_item("p1", "v1") is created
    assert service.playlist_items_collection.write_calls == [
        (
            "insert",
            {
                "part": youtube_api.PLAYLIST_ITEM_WRITE_PART,
                "body": {
                    "snippet": {
                        "playlistId": "p1",
                        "resourceId": {"kind": "youtube#video", "videoId": "v1"},
                    }
                },
            },
        )
    ]


def test_delete_playlist_item_resolves_the_playlist_item_id() -> None:
    service = FakeService(
        playlist_items=[
            {
                "items": [
                    {
                        "id": "item-1",
                        "contentDetails": {"videoId": "other"},
                    },
                    {
                        "id": "item-2",
                        "contentDetails": {"videoId": "v1"},
                    },
                ]
            }
        ]
    )

    assert youtube_api.YouTubeAPI(service).delete_playlist_item("p1", "v1") is None
    assert service.playlist_items_collection.write_calls == [("delete", {"id": "item-2"})]


def test_update_playlist_item_resolves_id_and_sends_position() -> None:
    updated = {"id": "item-2", "snippet": {"position": 0}}
    service = FakeService(
        playlist_items=[
            {
                "items": [
                    {
                        "id": "item-2",
                        "snippet": {"resourceId": {"videoId": "v1"}},
                    }
                ]
            }
        ],
        item_update_response=updated,
    )

    result = youtube_api.YouTubeAPI(service).update_playlist_item("p1", "v1", 0)

    assert result is updated
    assert service.playlist_items_collection.write_calls == [
        (
            "update",
            {
                "part": youtube_api.PLAYLIST_ITEM_WRITE_PART,
                "body": {
                    "id": "item-2",
                    "snippet": {
                        "playlistId": "p1",
                        "resourceId": {"kind": "youtube#video", "videoId": "v1"},
                        "position": 0,
                    },
                },
            },
        )
    ]


def test_delete_playlist_item_raises_when_video_is_not_a_member() -> None:
    service = FakeService(playlist_items=[{"items": []}])

    with pytest.raises(youtube_api.PlaylistItemNotFoundError):
        youtube_api.YouTubeAPI(service).delete_playlist_item("p1", "v1")


def test_build_client_wraps_the_service_factory(monkeypatch: pytest.MonkeyPatch) -> None:
    service = object()
    monkeypatch.setattr(youtube_api, "build_youtube_service", lambda: service)

    assert youtube_api.build_client()._service is service
