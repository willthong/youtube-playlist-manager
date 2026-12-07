"""Full-text search endpoint.

Search reads only the local database, so this blueprint deliberately has
**no** ``before_request(require_refresh_token)``: it must work before OAuth
consent and never triggers a YouTube call.
"""

from __future__ import annotations

from typing import Any

from flask_smorest import Blueprint
from marshmallow import Schema, fields, validate

from app import search as repository
from app.db import get_db

bp = Blueprint("search", __name__, url_prefix="/search")


class SearchQuerySchema(Schema):
    """Query parameters accepted by ``GET /api/search``."""

    q = fields.String(load_default="")
    playlist_id = fields.String(load_default=None, allow_none=True)
    has_note = fields.Boolean(load_default=None, allow_none=True)
    status = fields.String(
        load_default=None,
        allow_none=True,
        validate=validate.OneOf(repository.STATUSES),
    )
    limit = fields.Integer(
        load_default=None,
        allow_none=True,
        validate=validate.Range(min=1, max=repository.MAX_LIMIT),
    )
    offset = fields.Integer(load_default=0, validate=validate.Range(min=0))


class SearchVideoSchema(Schema):
    """One matching video with its note and playlist memberships."""

    id = fields.String(required=True)
    title = fields.String(allow_none=True)
    channel = fields.String(allow_none=True)
    duration = fields.Integer(allow_none=True)
    status = fields.String(required=True)
    thumbnail_url = fields.String(allow_none=True)
    watch_url = fields.String(required=True)
    note = fields.String(allow_none=True)
    note_updated_at = fields.String(allow_none=True)
    playlist_ids = fields.List(fields.String(), required=True)


class SearchResultSchema(Schema):
    """A page of matches plus the total number of matching videos."""

    count = fields.Integer(required=True)
    videos = fields.List(fields.Nested(SearchVideoSchema), required=True)


@bp.route("")
@bp.arguments(SearchQuerySchema, location="query")
@bp.response(200, SearchResultSchema)
def search(payload: dict[str, Any]) -> dict[str, Any]:
    """Search videos by title, channel and note, filtered by the query params."""
    return repository.search_videos(get_db(), **payload)
