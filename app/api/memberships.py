"""Video membership endpoints: copy, move, remove and reorder.

YouTube is mutated first and the local database only afterwards, all in one
transaction per request. A move is deliberately insert-then-delete: the source
is touched only after the destination insert succeeded, so a failed insert
leaves both playlists and the local database unchanged.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from http import HTTPStatus
from typing import Any

from flask_smorest import Blueprint
from marshmallow import Schema, fields, validate

from app import playlists as repository
from app.api.deps import get_youtube_client, require_refresh_token
from app.api.errors import (
    YOUTUBE_ERROR,
    APIError,
    invalid_request,
    not_found,
    youtube_call,
)
from app.db import get_db
from app.youtube_api import PlaylistItemNotFoundError, PlaylistNotFoundError, YouTubeAPI

bp = Blueprint("memberships", __name__)

#: Every route talks to (or about) the YouTube account.
bp.before_request(require_refresh_token)


class CopyRequestSchema(Schema):
    """Request body for ``POST /api/videos/{id}/copy``."""

    to_playlist_id = fields.String(required=True, validate=validate.Length(min=1))


class MoveRequestSchema(Schema):
    """Request body for ``POST /api/videos/{id}/move``."""

    from_playlist_id = fields.String(required=True, validate=validate.Length(min=1))
    to_playlist_id = fields.String(required=True, validate=validate.Length(min=1))


class ReorderRequestSchema(Schema):
    """Request body for ``PATCH /api/playlists/{pid}/videos/{vid}``."""

    position = fields.Integer(required=True, validate=validate.Range(min=0))


class MembershipSchema(Schema):
    """Result of copying a video into another playlist."""

    video_id = fields.String(required=True)
    playlist_ids = fields.List(fields.String(), required=True)
    playlist_id = fields.String(required=True)
    position = fields.Integer(required=True)


class MoveResultSchema(MembershipSchema):
    """Result of moving a video between playlists."""

    from_playlist_id = fields.String(required=True)
    to_playlist_id = fields.String(required=True)


class RemovalSchema(Schema):
    """Result of removing one membership."""

    video_id = fields.String(required=True)
    playlist_id = fields.String(required=True)
    playlist_ids = fields.List(fields.String(), required=True)
    removed = fields.Boolean(required=True)


class ReorderResultSchema(Schema):
    """Result of reordering one membership."""

    video_id = fields.String(required=True)
    playlist_id = fields.String(required=True)
    playlist_ids = fields.List(fields.String(), required=True)
    position = fields.Integer(required=True)


@bp.route("/videos/<string:video_id>/copy", methods=["POST"])
@bp.arguments(CopyRequestSchema)
@bp.response(200, MembershipSchema)
def copy_video(payload: dict[str, Any], video_id: str) -> dict[str, Any]:
    """Add a video to another playlist, leaving its existing memberships alone."""
    to_playlist_id = payload["to_playlist_id"]
    conn = get_db()
    _require_video(conn, video_id)
    _require_playlist(conn, to_playlist_id)

    existing = repository.get_membership(conn, to_playlist_id, video_id)
    if existing is not None:
        return _membership_payload(conn, video_id, to_playlist_id, existing["position"])

    resource = _push(lambda: get_youtube_client().insert_playlist_item(to_playlist_id, video_id))
    position = _resource_position(resource)
    try:
        if position is None:
            position = repository.next_position(conn, to_playlist_id)
        repository.insert_membership(
            conn,
            to_playlist_id,
            video_id,
            position,
            resource.get("etag"),
        )
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    return _membership_payload(conn, video_id, to_playlist_id, position)


@bp.route("/videos/<string:video_id>/move", methods=["POST"])
@bp.arguments(MoveRequestSchema)
@bp.response(200, MoveResultSchema)
def move_video(payload: dict[str, Any], video_id: str) -> dict[str, Any]:
    """Move a video between playlists using insert-then-delete ordering."""
    from_playlist_id = payload["from_playlist_id"]
    to_playlist_id = payload["to_playlist_id"]
    if from_playlist_id == to_playlist_id:
        raise invalid_request("from_playlist_id and to_playlist_id must differ")

    conn = get_db()
    _require_video(conn, video_id)
    _require_playlist(conn, from_playlist_id)
    _require_playlist(conn, to_playlist_id)
    if repository.get_membership(conn, from_playlist_id, video_id) is None:
        raise not_found(f"Video {video_id} is not in playlist {from_playlist_id}")

    client = _push(get_youtube_client)
    existing_destination = repository.get_membership(conn, to_playlist_id, video_id)
    inserted = existing_destination is None
    position = existing_destination["position"] if existing_destination is not None else None
    etag = existing_destination["etag"] if existing_destination is not None else None

    if inserted:
        resource = _push(lambda: client.insert_playlist_item(to_playlist_id, video_id))
        position = _resource_position(resource)
        etag = resource.get("etag")

    try:
        _push(lambda: client.delete_playlist_item(from_playlist_id, video_id))
    except APIError as exc:
        _rollback_destination(client, to_playlist_id, video_id, inserted, exc)
        raise

    try:
        repository.remove_membership(conn, from_playlist_id, video_id)
        repository.compact_positions(conn, from_playlist_id)
        if inserted:
            repository.insert_membership(
                conn,
                to_playlist_id,
                video_id,
                position
                if position is not None
                else repository.next_position(conn, to_playlist_id),
                etag,
            )
        conn.commit()
    except BaseException:
        conn.rollback()
        raise

    membership = repository.get_membership(conn, to_playlist_id, video_id)
    return {
        **_membership_payload(
            conn,
            video_id,
            to_playlist_id,
            membership["position"] if membership is not None else 0,
        ),
        "from_playlist_id": from_playlist_id,
        "to_playlist_id": to_playlist_id,
    }


@bp.route("/playlists/<string:playlist_id>/videos/<string:video_id>", methods=["DELETE"])
@bp.response(200, RemovalSchema)
def remove_video(playlist_id: str, video_id: str) -> dict[str, Any]:
    """Remove one membership; the video row and its note survive."""
    conn = get_db()
    _require_video(conn, video_id)
    _require_playlist(conn, playlist_id)
    if repository.get_membership(conn, playlist_id, video_id) is None:
        raise not_found(f"Video {video_id} is not in playlist {playlist_id}")

    client = _push(get_youtube_client)
    _push(lambda: client.delete_playlist_item(playlist_id, video_id))

    try:
        repository.remove_membership(conn, playlist_id, video_id)
        repository.compact_positions(conn, playlist_id)
        conn.commit()
    except BaseException:
        conn.rollback()
        raise

    return {
        "video_id": video_id,
        "playlist_id": playlist_id,
        "playlist_ids": repository.video_playlist_ids(conn, video_id),
        "removed": True,
    }


@bp.route("/playlists/<string:playlist_id>/videos/<string:video_id>", methods=["PATCH"])
@bp.arguments(ReorderRequestSchema)
@bp.response(200, ReorderResultSchema)
def reorder_video(
    payload: dict[str, Any],
    playlist_id: str,
    video_id: str,
) -> dict[str, Any]:
    """Move a membership to another zero-based position within its playlist."""
    conn = get_db()
    _require_video(conn, video_id)
    _require_playlist(conn, playlist_id)
    if repository.get_membership(conn, playlist_id, video_id) is None:
        raise not_found(f"Video {video_id} is not in playlist {playlist_id}")

    position = payload["position"]
    client = _push(get_youtube_client)
    _push(lambda: client.update_playlist_item(playlist_id, video_id, position))

    try:
        position = repository.reorder_membership(conn, playlist_id, video_id, position)
        conn.commit()
    except BaseException:
        conn.rollback()
        raise

    return {
        "video_id": video_id,
        "playlist_id": playlist_id,
        "playlist_ids": repository.video_playlist_ids(conn, video_id),
        "position": position,
    }


def _require_video(conn: sqlite3.Connection, video_id: str) -> dict[str, Any]:
    video = repository.get_video(conn, video_id)
    if video is None:
        raise not_found(f"Video {video_id} is not tracked locally")
    return video


def _require_playlist(conn: sqlite3.Connection, playlist_id: str) -> dict[str, Any]:
    playlist = repository.get_playlist(conn, playlist_id)
    if playlist is None:
        raise not_found(f"Playlist {playlist_id} is not tracked locally")
    return playlist


def _membership_payload(
    conn: sqlite3.Connection,
    video_id: str,
    playlist_id: str,
    position: int,
) -> dict[str, Any]:
    return {
        "video_id": video_id,
        "playlist_ids": repository.video_playlist_ids(conn, video_id),
        "playlist_id": playlist_id,
        "position": position,
    }


def _resource_position(resource: dict[str, Any]) -> int | None:
    snippet = resource.get("snippet") or {}
    position = snippet.get("position")
    return position if isinstance(position, int) else None


def _rollback_destination(
    client: YouTubeAPI,
    playlist_id: str,
    video_id: str,
    inserted: bool,
    original: APIError,
) -> None:
    """Undo a destination insert after the source delete failed."""
    if not inserted:
        return
    try:
        youtube_call(lambda: client.delete_playlist_item(playlist_id, video_id))
    except PlaylistItemNotFoundError:
        # The item is already gone, so there is nothing left to compensate.
        return
    except APIError as exc:
        details = dict(original.details or {})
        details["rollback"] = {
            "error": "destination_delete_failed",
            "details": exc.details,
        }
        raise APIError(
            HTTPStatus.BAD_GATEWAY,
            YOUTUBE_ERROR,
            f"{original.message}; removing the destination copy also failed",
            details,
        ) from exc


def _push(call: Callable[[], Any]) -> Any:
    """Run a YouTube call, translating upstream failures into structured errors."""
    try:
        return youtube_call(call)
    except PlaylistItemNotFoundError as exc:
        raise not_found(str(exc)) from exc
    except PlaylistNotFoundError as exc:
        raise not_found(f"Playlist {exc} is no longer available on YouTube") from exc
