"""Flask application factory for the YouTube Playlist Manager."""

from __future__ import annotations

import os

from flask import Flask

from app.config import resolve_settings

DEFAULT_HOST = "0.0.0.0"
DEFAULT_PORT = 8000


def create_app(config: dict[str, object] | None = None) -> Flask:
    """Build and configure the Flask application."""
    app = Flask(__name__)
    # Environment first, then explicit config overrides (which also win for
    # the derived database path). See app.config for the documented precedence.
    app.config.update(resolve_settings(config))
    if not (os.environ.get("SECRET_KEY") or "").strip() and not (
        config and config.get("SECRET_KEY")
    ):
        app.logger.warning(
            "SECRET_KEY is not set; using an ephemeral key. Set SECRET_KEY in .env "
            "so browser sessions survive restarts."
        )

    from app import db
    from app.api import document_auth_routes
    from app.api import init_app as init_api
    from app.auth import bp as auth_bp
    from app.routes import bp, format_duration

    db.init_app(app)
    init_api(app)
    app.add_template_filter(format_duration, "duration")
    app.add_template_filter(format_duration, "format_duration")
    app.register_blueprint(auth_bp)
    app.register_blueprint(bp)
    # The auth routes are plain Flask redirects, so they are documented after
    # registration has put their rules on the URL map.
    document_auth_routes(app)
    return app


def _configure_flask_cli() -> None:
    """Make ``flask --app app run`` bind 0.0.0.0 on $PORT (default 8000)."""
    os.environ.setdefault("FLASK_RUN_HOST", os.environ.get("HOST", DEFAULT_HOST))
    os.environ.setdefault("FLASK_RUN_PORT", os.environ.get("PORT", str(DEFAULT_PORT)))


_configure_flask_cli()
