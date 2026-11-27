"""HTTP routes for the YouTube Playlist Manager."""

from __future__ import annotations

from flask import Blueprint

bp = Blueprint("main", __name__)


@bp.get("/healthz")
def healthz() -> tuple[dict[str, str], int]:
    """Liveness probe used by Docker, Compose and CI."""
    return {"status": "ok"}, 200


@bp.get("/")
def index() -> str:
    """Placeholder landing page until the UI lands."""
    return "<h1>YouTube Playlist Manager</h1><p>Under construction.</p>"
