"""HTTP routes for the YouTube Playlist Manager."""

from __future__ import annotations

from typing import Any

from flask import Blueprint, abort, render_template, request

from app import playlists as playlist_repository
from app import sync
from app.auth import login_required
from app.db import get_db

bp = Blueprint("main", __name__)


@bp.get("/healthz")
def healthz() -> tuple[dict[str, str], int]:
    """Liveness probe used by Docker, Compose and CI."""
    return {"status": "ok"}, 200


@bp.get("/")
@login_required
def index() -> str:
    """Show the first playlist, or the onboarding empty state."""
    conn = get_db()
    playlists = playlist_repository.list_playlists(conn)
    playlist = playlists[0] if playlists else None
    videos = (
        playlist_repository.list_playlist_videos(conn, playlist["id"])
        if playlist is not None
        else []
    )
    return _render(
        "index.html",
        playlists=playlists,
        playlist=playlist,
        videos=videos,
        active_playlist_id=playlist["id"] if playlist is not None else None,
    )


@bp.get("/playlists/<string:playlist_id>")
@login_required
def playlist_view(playlist_id: str) -> str:
    """Render one playlist's management table."""
    conn = get_db()
    playlist = playlist_repository.get_playlist(conn, playlist_id)
    if playlist is None:
        abort(404)
    return _render(
        "playlist.html",
        playlist=playlist,
        videos=playlist_repository.list_playlist_videos(conn, playlist_id),
        active_playlist_id=playlist_id,
    )


@bp.get("/search")
@login_required
def search() -> str:
    """Search page shell; issue #12 renders the results here."""
    return _render(
        "search.html",
        active_view="search",
        q=request.args.get("q", ""),
    )


@bp.get("/orphaned")
@login_required
def orphaned() -> str:
    """Orphaned videos page shell; issue #12 renders the list here."""
    return _render("orphaned.html", active_view="orphaned")


def format_duration(seconds: int | None) -> str:
    """Format a stored duration in seconds as ``M:SS`` or ``H:MM:SS``."""
    if seconds is None:
        return "—"
    try:
        total = max(0, int(seconds))
    except TypeError, ValueError:
        return "—"
    hours, remainder = divmod(total, 3600)
    minutes, seconds_left = divmod(remainder, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{seconds_left:02d}"
    return f"{minutes}:{seconds_left:02d}"


def _render(
    template: str,
    *,
    active_playlist_id: str | None = None,
    active_view: str | None = None,
    playlists: list[dict[str, Any]] | None = None,
    **extra: Any,
) -> str:
    """Render a page with the sidebar context every view needs."""
    conn = get_db()
    context: dict[str, Any] = {
        "playlists": (
            playlists if playlists is not None else playlist_repository.list_playlists(conn)
        ),
        "last_sync_at": sync.get_last_sync_at(conn),
        "active_playlist_id": active_playlist_id,
        "active_view": active_view,
        "q": extra.pop("q", ""),
    }
    context.update(extra)
    return render_template(template, **context)
