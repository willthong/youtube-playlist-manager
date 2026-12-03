"""REST API package: flask-smorest mounted under ``/api``.

Each resource lives in its own blueprint module registered in :func:`init_app`;
the spec configuration and the shared error handling live in one place. Notes,
search and playlist visibility are local-only, so their blueprints skip the
OAuth ``before_request`` guard that the YouTube-backed blueprints install.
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
    # apispec 6.10 accepts 3.1.0 (it validates 3.0.0 <= version < 4.0) and emits
    # 3.1 type arrays instead of the removed ``nullable`` keyword, so no 3.0
    # fallback is needed here.
    app.config.setdefault("OPENAPI_VERSION", "3.1.0")
    app.config.setdefault("OPENAPI_URL_PREFIX", API_URL_PREFIX)
    app.config.setdefault("OPENAPI_BLUEPRINT_NAME", "docs")
    # flask-smorest joins these onto OPENAPI_URL_PREFIX, giving /api/docs and
    # /api/openapi.json. Swagger UI assets are served from the usual CDN.
    app.config.setdefault("OPENAPI_SWAGGER_UI_PATH", "/docs")
    app.config.setdefault("OPENAPI_SWAGGER_UI_URL", "https://cdn.jsdelivr.net/npm/swagger-ui-dist/")

    api.init_app(app)
    # Registered after ``api.init_app`` so our handler wins over Flask's HTML one.
    register_error_handlers(app)

    from app.api.memberships import bp as memberships_bp
    from app.api.notes import bp as notes_bp
    from app.api.playlists import bp as playlists_bp
    from app.api.search import bp as search_bp
    from app.api.sync import bp as sync_bp
    from app.api.visibility import bp as visibility_bp

    register_blueprint(memberships_bp)
    register_blueprint(notes_bp)
    register_blueprint(playlists_bp)
    register_blueprint(search_bp)
    register_blueprint(sync_bp)
    register_blueprint(visibility_bp)


def document_auth_routes(app: Flask) -> None:
    """Add the browser OAuth redirect routes to the published spec.

    ``/auth/login`` and ``/auth/oauth2callback`` are plain Flask views that
    redirect rather than return JSON, so flask-smorest cannot discover them.
    Call this once the auth blueprint is registered, so Flask can resolve the
    rules; the spec then stays a complete index of the app's HTTP surface
    without pulling the OAuth blueprint into the JSON API.
    """
    operations = {
        "auth.login": {
            "tags": ["auth"],
            "summary": "Start Google OAuth consent",
            "description": "Redirects the browser to Google's consent screen.",
        },
        "auth.oauth2callback": {
            "tags": ["auth"],
            "summary": "Handle the Google OAuth callback",
            "description": (
                "Stores the returned refresh token and redirects back into the app; "
                "redirects to /auth/login when Google supplied no code."
            ),
        },
    }
    redirect_response = {
        "302": {
            "description": "Redirect to Google or back into the app",
            "headers": {
                "Location": {"description": "Redirect target", "schema": {"type": "string"}}
            },
        }
    }
    for rule in app.url_map.iter_rules():
        operation = operations.get(rule.endpoint)
        if operation is not None:
            api.spec.path(
                rule=rule,
                operations={"get": {**operation, "responses": redirect_response}},
                parameters=[],
            )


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
