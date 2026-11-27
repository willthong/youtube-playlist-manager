"""Request-scoped dependencies shared by the REST API blueprints."""

from __future__ import annotations

from flask import current_app

from app.api.errors import unauthorized
from app.auth import get_refresh_token
from app.youtube_api import YouTubeAPI, build_client

#: App-config key holding a zero-argument client factory. Tests set it to a
#: ``FakeYouTubeAPI``; production leaves it unset and the real client is built
#: from the stored refresh token.
YOUTUBE_CLIENT_FACTORY = "YOUTUBE_CLIENT_FACTORY"


def get_youtube_client() -> YouTubeAPI:
    """Return the YouTube client for this request."""
    factory = current_app.config.get(YOUTUBE_CLIENT_FACTORY) or build_client
    return factory()


def require_refresh_token() -> None:
    """Reject API requests made before OAuth consent with a structured 401."""
    if get_refresh_token() is None:
        raise unauthorized()
