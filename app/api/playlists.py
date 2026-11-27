"""Playlist endpoints: list, create and delete.

Every mutation is pushed to YouTube immediately inside the request; there is no
staging table or queue. YouTube is called *before* the local database is
touched, so a failed upstream call leaves local state exactly as it was.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from flask_smorest import Blueprint
from googleapiclient.errors import HttpError
from marshmallow import Schema, fields, validate

from app import playlists as repository
from app.api.deps import get_youtube_client, require_refresh_token
from app.api.errors import invalid_request, not_found, youtube_failure
from app.db import get_db

bp = Blueprint("playlists", __name__, url_prefix="/playlists")

#: YouTube's playlist title limit.
TITLE_MAX_LENGTH = 150

#: Every route in this package talks to (or about) the YouTube account, so the
#: whole blueprint requires OAuth consent. YouTube-backed blueprints should do
#: the same with ``bp.before_request(require_refresh_token)``; local-only ones
#: (notes) must not.
bp.before_request(require_refresh_token)


class PlaylistSchema(Schema):
    """A playlist as stored locally."""

    id = fields.String(required=True)
    title = fields.String(allow_none=True)
    published_at = fields.String(allow_none=True)


class PlaylistListSchema(PlaylistSchema):
    """Playlist entry for the collection endpoint."""

    video_count = fields.Integer(required=True)


class PlaylistCreateSchema(Schema):
    """Request body for ``POST /api/playlists``."""

    title = fields.String(required=True, validate=validate.Length(min=1, max=TITLE_MAX_LENGTH))


class PlaylistDeletionSchema(Schema):
    """Result of ``DELETE /api/playlists/{id}``."""

    id = fields.String(required=True)
    deleted = fields.Boolean(required=True)
    memberships_removed = fields.Integer(required=True)
    orphaned_video_ids = fields.List(fields.String(), required=True)


@bp.route("")
@bp.response(200, PlaylistListSchema(many=True))
def list_playlists() -> list[dict[str, Any]]:
    """List the playlists tracked in the local database."""
    return repository.list_playlists(get_db())


@bp.route("", methods=["POST"])
@bp.arguments(PlaylistCreateSchema)
@bp.response(201, PlaylistSchema)
def create_playlist(payload: dict[str, Any]) -> tuple[dict[str, Any], int]:
    """Create a private playlist on YouTube, then store it locally."""
    title = payload["title"].strip()
    if not title:
        raise invalid_request("title must not be blank")

    resource = _push(lambda: get_youtube_client().create_playlist(title))

    conn = get_db()
    try:
        playlist = repository.insert_playlist(conn, resource)
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    return playlist, 201


@bp.route("/<string:playlist_id>", methods=["DELETE"])
@bp.response(200, PlaylistDeletionSchema)
def delete_playlist(playlist_id: str) -> dict[str, Any]:
    """Delete a playlist on YouTube, then locally; videos and notes survive."""
    conn = get_db()
    if repository.get_playlist(conn, playlist_id) is None:
        raise not_found(f"Playlist {playlist_id} is not tracked locally")

    _push(lambda: get_youtube_client().delete_playlist(playlist_id))

    try:
        result = repository.delete_playlist(conn, playlist_id)
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    if result is None:  # Deleted by a concurrent request between check and write.
        raise not_found(f"Playlist {playlist_id} is not tracked locally")
    return result


def _push(call: Callable[[], Any]) -> Any:
    """Run a YouTube mutation, translating upstream failures into a 502."""
    try:
        return call()
    except (HttpError, OSError) as exc:
        raise youtube_failure(exc) from exc
