"""HTTP routes for the YouTube Playlist Manager."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from flask import Blueprint, abort, render_template, request

from app import notes as notes_repository
from app import playlists as playlist_repository
from app import search as search_repository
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
    # Hidden playlists stay reachable directly; the landing page prefers one
    # from the visible list, falling back to a hidden one when that is all there is.
    playlist = next(
        (candidate for candidate in playlists if not candidate["hidden"]),
        playlists[0] if playlists else None,
    )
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
    """Render the "All videos" view from the local search index.

    The first result table is server-rendered with :func:`app.search.search_videos`
    so the page works without JavaScript; the filter form then refreshes the same
    table from ``GET /api/search``. No network call is made here.
    """
    conn = get_db()
    filters = _search_filters(request.args)
    playlists = playlist_repository.list_playlists(conn)
    return _render(
        "search.html",
        active_view="search",
        q=filters["q"],
        filters=filters,
        results=search_repository.search_videos(conn, **filters),
        playlists=playlists,
        playlist_titles={playlist["id"]: playlist["title"] for playlist in playlists},
    )


@bp.get("/orphaned")
@login_required
def orphaned() -> str:
    """Render videos YouTube no longer serves, and videos with no playlist."""
    return _render(
        "orphaned.html",
        active_view="orphaned",
        videos=playlist_repository.list_orphaned_videos(get_db()),
    )


def _search_filters(args: Mapping[str, str]) -> dict[str, Any]:
    """Parse the quick filters; unknown or blank values mean "no filter"."""
    has_note = (args.get("has_note") or "").strip().lower()
    status = (args.get("status") or "").strip().lower()
    return {
        "q": args.get("q", ""),
        "playlist_id": args.get("playlist_id") or None,
        "has_note": {"true": True, "false": False}.get(has_note),
        "status": status if status in search_repository.STATUSES else None,
    }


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
    playlist_items = (
        playlists if playlists is not None else playlist_repository.list_playlists(conn)
    )
    context: dict[str, Any] = {
        "playlists": playlist_items,
        "visible_playlists": [item for item in playlist_items if not item["hidden"]],
        "hidden_playlists": [item for item in playlist_items if item["hidden"]],
        "last_sync_at": sync.get_last_sync_at(conn),
        "last_sync_skips": sync.get_last_sync_skips(conn),
        "active_playlist_id": active_playlist_id,
        "active_view": active_view,
        "q": extra.pop("q", ""),
        "note_max_length": notes_repository.NOTE_MAX_LENGTH,
    }
    context.update(extra)
    return render_template(template, **context)
