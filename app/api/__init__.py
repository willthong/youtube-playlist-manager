"""REST API package: flask-smorest mounted under ``/api``.

Future issues add their own blueprint modules here (sync, search) and register
them in :func:`init_app`; the spec configuration and the shared error handling
live in one place. Notes are local-only, so their blueprint skips the OAuth
``before_request`` guard that the YouTube-backed blueprints install.
"""

from __future__ import annotations

from flask import Flask
from flask_smorest import Api, Blueprint

from app.api.errors import register_error_handlers

#: Every API blueprint lives below this prefix.
API_URL_PREFIX = "/api"

api = Api()


def init_app(app: Flask) -> None:
    """Configure the OpenAPI spec, error handling and API blueprints."""
    app.config.setdefault("API_TITLE", "YouTube Playlist Manager API")
    app.config.setdefault("API_VERSION", "0.1.0")
    app.config.setdefault("OPENAPI_VERSION", "3.0.3")
    app.config.setdefault("OPENAPI_URL_PREFIX", API_URL_PREFIX)
    app.config.setdefault("OPENAPI_BLUEPRINT_NAME", "docs")

    api.init_app(app)
    # Registered after ``api.init_app`` so our handler wins over Flask's HTML one.
    register_error_handlers(app)

    from app.api.memberships import bp as memberships_bp
    from app.api.notes import bp as notes_bp
    from app.api.playlists import bp as playlists_bp
    from app.api.search import bp as search_bp

    register_blueprint(memberships_bp)
    register_blueprint(notes_bp)
    register_blueprint(playlists_bp)
    register_blueprint(search_bp)


def register_blueprint(blueprint: Blueprint) -> None:
    """Mount an API blueprint below :data:`API_URL_PREFIX`.

    Blueprints keep a prefix relative to the API root (``/playlists``); the
    ``/api`` mount point is applied here so it only lives in one place.
    """
    api.register_blueprint(
        blueprint,
        url_prefix=f"{API_URL_PREFIX}{blueprint.url_prefix or ''}",
    )


__all__ = ["api", "init_app"]
