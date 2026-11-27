"""Per-video note endpoints: read and upsert.

Notes live only in this app, so this blueprint deliberately has **no**
``before_request(require_refresh_token)``: reading or writing a note must work
before OAuth consent and never triggers a YouTube call. The video still has to
be tracked locally, otherwise the endpoint returns a structured 404.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from flask_smorest import Blueprint
from marshmallow import Schema, fields, validate

from app import notes as repository
from app import playlists as playlists_repository
from app.api.errors import not_found
from app.db import get_db

bp = Blueprint("notes", __name__)


class NoteSchema(Schema):
    """A video's local note; ``note`` is null when none was written yet."""

    video_id = fields.String(required=True)
    note = fields.String(allow_none=True)
    updated_at = fields.String(allow_none=True)


class NoteUpdateSchema(Schema):
    """Request body for ``PUT /api/videos/{id}/note``."""

    note = fields.String(required=True, validate=validate.Length(max=repository.NOTE_MAX_LENGTH))


@bp.route("/videos/<string:video_id>/note")
@bp.response(200, NoteSchema)
def get_note(video_id: str) -> dict[str, Any]:
    """Return the video's note, or an empty payload when it has none."""
    conn = get_db()
    _require_video(conn, video_id)
    saved = repository.get_note(conn, video_id)
    if saved is None:
        return {"video_id": video_id, "note": None, "updated_at": None}
    return saved


@bp.route("/videos/<string:video_id>/note", methods=["PUT"])
@bp.arguments(NoteUpdateSchema)
@bp.response(200, NoteSchema)
def put_note(payload: dict[str, Any], video_id: str) -> dict[str, Any]:
    """Validate and upsert the video's note, refreshing ``updated_at``."""
    conn = get_db()
    _require_video(conn, video_id)
    try:
        saved = repository.upsert_note(conn, video_id, payload["note"])
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    return saved


def _require_video(conn: sqlite3.Connection, video_id: str) -> dict[str, Any]:
    video = playlists_repository.get_video(conn, video_id)
    if video is None:
        raise not_found(f"Video {video_id} is not tracked locally")
    return video
