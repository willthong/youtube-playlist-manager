"""Local-only playlist visibility endpoints.

Hiding a playlist only changes how this app groups its sidebar. It never calls
YouTube and has no effect on the playlist there, so this blueprint deliberately
skips the OAuth ``before_request`` guard used by the YouTube-backed blueprints.
The playlist still has to be tracked locally, otherwise the endpoint returns a
structured 404.
"""

from __future__ import annotations

from typing import Any

from flask_smorest import Blueprint
from marshmallow import Schema, fields

from app import playlists as repository
from app.api.errors import not_found
from app.db import get_db

bp = Blueprint("visibility", __name__, url_prefix="/playlists")


class PlaylistVisibilitySchema(Schema):
    """A playlist's local visibility flag."""

    id = fields.String(required=True)
    hidden = fields.Boolean(required=True)


class PlaylistVisibilityUpdateSchema(Schema):
    """Request body for ``PUT /api/playlists/{id}/hidden``."""

    hidden = fields.Boolean(required=True)


@bp.route("/<string:playlist_id>/hidden", methods=["PUT"])
@bp.arguments(PlaylistVisibilityUpdateSchema)
@bp.response(200, PlaylistVisibilitySchema)
def set_hidden(payload: dict[str, Any], playlist_id: str) -> dict[str, Any]:
    """Hide or unhide a playlist without touching YouTube or its memberships."""
    conn = get_db()
    try:
        playlist = repository.set_playlist_hidden(conn, playlist_id, payload["hidden"])
        if playlist is None:
            raise not_found(f"Playlist {playlist_id} is not tracked locally")
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    return {"id": playlist["id"], "hidden": bool(playlist["hidden"])}
