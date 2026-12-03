"""Sync endpoint: trigger a reconcile and report what changed.

The heavy lifting lives in :mod:`app.sync`; this blueprint only supplies the
request-scoped YouTube client and maps upstream failures to the shared
structured 502. The engine applies everything in one transaction, so a failure
mid-sync leaves the local database untouched (it rolls back before re-raising).
"""

from __future__ import annotations

from typing import Any

from flask_smorest import Blueprint
from marshmallow import Schema, fields

from app.api.deps import get_youtube_client, require_refresh_token
from app.api.errors import youtube_call
from app.sync import sync_all

bp = Blueprint("sync", __name__, url_prefix="/sync")

#: Sync reads the authenticated account, so it needs a stored refresh token.
bp.before_request(require_refresh_token)


class SkippedPlaylistSchema(Schema):
    """One playlist the sync left out, and why."""

    id = fields.String(required=True)
    title = fields.String(allow_none=True)
    reason = fields.String(required=True)
    privacy_status = fields.String(allow_none=True)


class SyncSummarySchema(Schema):
    """Counts of what one reconcile changed, plus when it ran."""

    playlists_added = fields.Integer(required=True)
    playlists_updated = fields.Integer(required=True)
    playlists_removed = fields.Integer(required=True)
    videos_added = fields.Integer(required=True)
    videos_updated = fields.Integer(required=True)
    videos_unavailable = fields.Integer(required=True)
    memberships_added = fields.Integer(required=True)
    memberships_updated = fields.Integer(required=True)
    memberships_removed = fields.Integer(required=True)
    skipped_playlists = fields.List(fields.Nested(SkippedPlaylistSchema), required=True)
    last_sync_at = fields.String(required=True)


@bp.route("", methods=["POST"])
@bp.response(200, SyncSummarySchema)
def trigger_sync() -> dict[str, Any]:
    """Reconcile the local database with YouTube and return the change summary.

    The summary counters match ``app.sync.SUMMARY_COUNTERS``; ``skipped_playlists``
    lists the playlists the sync left out, with the reason for each. A failed
    upstream call is reported as a structured 502 and the engine's transaction is
    rolled back, so no partial sync is ever committed.
    """
    return youtube_call(lambda: sync_all(get_youtube_client()))
