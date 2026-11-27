"""Environment-driven configuration with documented precedence.

The SQLite location is resolved in this order:

1. ``DATABASE_PATH`` (explicit file path)
2. ``DATA_DIR``/``app.db`` (a writable directory)
3. ``/data/app.db`` (the container volume default)

``SECRET_KEY`` is taken from the environment when present. When it is missing
the app generates an ephemeral key so local development and the container smoke
test can still boot; sessions are invalidated on every restart in that mode, so
real deployments should always set a stable value.
"""

from __future__ import annotations

import os
import secrets
from collections.abc import Mapping

DEFAULT_DATA_DIR = "/data"
DEFAULT_DATABASE_PATH = "/data/app.db"
DATABASE_FILENAME = "app.db"
DEFAULT_REDIRECT_URI = "http://localhost:8000/auth/oauth2callback"


def _clean(value: str | None) -> str:
    """Strip surrounding whitespace; treat blank environment values as absent."""
    return (value or "").strip()


def resolve_database_path(environ: Mapping[str, str] | None = None) -> str:
    """Return the SQLite path for ``environ`` (defaults to ``os.environ``)."""
    env = os.environ if environ is None else environ
    explicit = _clean(env.get("DATABASE_PATH"))
    if explicit:
        return explicit
    data_dir = _clean(env.get("DATA_DIR")) or DEFAULT_DATA_DIR
    return os.path.join(data_dir, DATABASE_FILENAME)


def resolve_secret_key(environ: Mapping[str, str] | None = None) -> str:
    """Return the configured Flask secret, or a fresh ephemeral one."""
    env = os.environ if environ is None else environ
    explicit = _clean(env.get("SECRET_KEY"))
    if explicit:
        return explicit
    return secrets.token_hex(32)


def resolve_settings(
    overrides: Mapping[str, object] | None = None,
    environ: Mapping[str, str] | None = None,
) -> dict[str, object]:
    """Build app settings from the environment plus explicit overrides.

    ``overrides`` win over ``environ``. If an override supplies ``DATA_DIR``
    without ``DATABASE_PATH``, the database path is derived from that directory,
    which keeps ``create_app({"DATA_DIR": ...})`` working in tests and tools.
    """
    env = dict(os.environ if environ is None else environ)
    if overrides:
        env.update((key, str(value)) for key, value in overrides.items() if value is not None)

    settings: dict[str, object] = {
        "SECRET_KEY": resolve_secret_key(env),
        "DATABASE_PATH": resolve_database_path(env),
        "DATA_DIR": _clean(env.get("DATA_DIR")) or DEFAULT_DATA_DIR,
        "YT_CLIENT_ID": _clean(env.get("YT_CLIENT_ID")),
        "YT_CLIENT_SECRET": _clean(env.get("YT_CLIENT_SECRET")),
        "YT_REDIRECT_URI": _clean(env.get("YT_REDIRECT_URI")) or DEFAULT_REDIRECT_URI,
    }
    if overrides:
        settings.update({key: value for key, value in overrides.items() if value is not None})
    return settings
