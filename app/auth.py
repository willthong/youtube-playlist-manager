"""Google OAuth2 consent flow and refresh-token storage.

The app manages exactly one Google account. The refresh token is kept in the
``auth`` table as a single row; every request builds fresh credentials from it,
so access tokens are refreshed transparently by ``google-auth``.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from functools import wraps
from typing import Any
from urllib.parse import quote, urlsplit

from flask import Blueprint, current_app, redirect, request, session, url_for
from google_auth_oauthlib.flow import Flow

from app.db import get_db

bp = Blueprint("auth", __name__, url_prefix="/auth")

#: The only Google API scope this app needs.
SCOPES: tuple[str, ...] = ("https://www.googleapis.com/auth/youtube",)

GOOGLE_AUTH_URI = "https://accounts.google.com/o/oauth2/auth"
GOOGLE_TOKEN_URI = "https://oauth2.googleapis.com/token"

DEFAULT_REDIRECT_URI = "http://localhost:8000/auth/oauth2callback"

#: Session key holding the PKCE verifier between login and callback.
CODE_VERIFIER_SESSION_KEY = "code_verifier"

#: Session key holding the validated page to return to after consent.
NEXT_PATH_SESSION_KEY = "next_path"

#: ``app_state`` key holding the UTC ISO-8601 timestamp of the last consent.
AUTH_CONNECTED_AT_KEY = "auth_connected_at"

#: A token rejected this soon after consent points at configuration, not revocation.
CONSENT_GRACE_PERIOD = timedelta(seconds=120)


def build_flow() -> Flow:
    """Build an OAuth2 flow from the app configuration."""
    redirect_uri = current_app.config.get("YT_REDIRECT_URI") or DEFAULT_REDIRECT_URI
    client_config = {
        "web": {
            "client_id": current_app.config.get("YT_CLIENT_ID", ""),
            "client_secret": current_app.config.get("YT_CLIENT_SECRET", ""),
            "auth_uri": GOOGLE_AUTH_URI,
            "token_uri": GOOGLE_TOKEN_URI,
            "redirect_uris": [redirect_uri],
        }
    }
    flow = Flow.from_client_config(client_config, scopes=list(SCOPES))
    flow.redirect_uri = redirect_uri
    return flow


def authorization_url() -> str:
    """Return the Google consent URL, keeping its PKCE verifier in the session."""
    flow = build_flow()
    url, _state = flow.authorization_url(access_type="offline", prompt="consent")
    session[CODE_VERIFIER_SESSION_KEY] = flow.code_verifier
    return url


def exchange_code(code: str) -> str | None:
    """Exchange an authorization code and return its refresh token.

    Returns ``None`` without contacting Google when no consent is pending, so
    the caller can send the browser back through the login flow.
    """
    code_verifier = session.get(CODE_VERIFIER_SESSION_KEY)
    if code_verifier is None:
        return None

    flow = build_flow()
    flow.fetch_token(code=code, code_verifier=code_verifier)
    # Only consume the verifier once Google accepts it: a transient failure
    # must leave the pending consent intact for a retry.
    session.pop(CODE_VERIFIER_SESSION_KEY, None)
    return flow.credentials.refresh_token


def get_refresh_token(conn: sqlite3.Connection | None = None) -> str | None:
    """Return the stored refresh token, or ``None`` before first consent."""
    connection = conn or get_db()
    row = connection.execute("SELECT refresh_token FROM auth ORDER BY rowid LIMIT 1").fetchone()
    return row[0] if row is not None else None


def save_refresh_token(token: str, conn: sqlite3.Connection | None = None) -> None:
    """Persist ``token`` and its consent timestamp in the same transaction.

    The ``auth_connected_at`` marker is what lets recovery tell a revoked old
    token apart from a freshly issued token Google rejected immediately.
    """
    connection = conn or get_db()
    updated_at = datetime.now(UTC).isoformat()
    row = connection.execute("SELECT rowid FROM auth ORDER BY rowid LIMIT 1").fetchone()
    if row is None:
        connection.execute(
            "INSERT INTO auth (refresh_token, updated_at) VALUES (?, ?)",
            (token, updated_at),
        )
    else:
        connection.execute(
            "UPDATE auth SET refresh_token = ?, updated_at = ? WHERE rowid = ?",
            (token, updated_at, row[0]),
        )
    connection.execute(
        """
        INSERT INTO app_state (key, value) VALUES (?, ?)
        ON CONFLICT (key) DO UPDATE SET value = excluded.value
        """,
        (AUTH_CONNECTED_AT_KEY, updated_at),
    )
    connection.commit()


def clear_refresh_token(conn: sqlite3.Connection | None = None) -> None:
    """Delete every stored refresh token, e.g. after Google revoked the grant."""
    connection = conn or get_db()
    connection.execute("DELETE FROM auth")
    connection.execute("DELETE FROM app_state WHERE key = ?", (AUTH_CONNECTED_AT_KEY,))
    connection.commit()


def refresh_token_updated_at(conn: sqlite3.Connection | None = None) -> str | None:
    """Return the stored token's ``updated_at`` as a log-safe fingerprint."""
    connection = conn or get_db()
    row = connection.execute("SELECT updated_at FROM auth ORDER BY rowid LIMIT 1").fetchone()
    return row[0] if row is not None else None


def consent_is_recent(conn: sqlite3.Connection | None = None) -> bool:
    """Return True when a token was issued within the consent grace period.

    A missing or unparseable marker belongs to a legacy install and counts as
    an old token, so recovery self-heals instead of tripping the loop guard.
    """
    connection = conn or get_db()
    row = connection.execute(
        "SELECT value FROM app_state WHERE key = ?", (AUTH_CONNECTED_AT_KEY,)
    ).fetchone()
    if row is None or not row[0]:
        return False
    try:
        connected_at = datetime.fromisoformat(row[0])
    except TypeError, ValueError:
        return False
    if connected_at.tzinfo is None:
        connected_at = connected_at.replace(tzinfo=UTC)
    return datetime.now(UTC) - connected_at < CONSENT_GRACE_PERIOD


def safe_next_path(value: object) -> str:
    """Return ``value`` when it is a safe same-origin path, else ``/``."""
    if not isinstance(value, str) or not value.startswith("/") or value.startswith("//"):
        return "/"
    if "\\" in value or "%5c" in value.lower():
        return "/"
    if any(ord(char) < 0x20 or ord(char) == 0x7F for char in value):
        return "/"
    parsed = urlsplit(value)
    if parsed.scheme or parsed.netloc:
        return "/"
    return value


def login_required[View: Callable[..., Any]](view: View) -> View:
    """Redirect to the consent flow when no refresh token is stored."""

    @wraps(view)
    def wrapped(*args: Any, **kwargs: Any) -> Any:
        if get_refresh_token() is None:
            next_path = request.path
            if request.query_string:
                next_path = f"{next_path}?{request.query_string.decode()}"
            encoded_next = quote(safe_next_path(next_path), safe="")
            return redirect(f"{url_for('auth.login')}?next={encoded_next}")
        return view(*args, **kwargs)

    return wrapped


# Friendly aliases for callers that prefer different naming.
require_auth = login_required
get_stored_refresh_token = get_refresh_token
store_refresh_token = save_refresh_token


@bp.get("/login")
def login() -> Any:
    """Send the browser to Google's consent screen."""
    session[NEXT_PATH_SESSION_KEY] = safe_next_path(request.args.get("next"))
    return redirect(authorization_url())


@bp.get("/oauth2callback")
def oauth2callback() -> Any:
    """Handle Google's redirect and return to the pending page.

    Stores the refresh token, then redirects to the validated ``next`` path
    saved by :func:`login` (default ``/``), consuming the session value.
    """
    code = request.args.get("code")
    if not code:
        return redirect(url_for("auth.login"))

    token = exchange_code(code)
    if token is None:
        return redirect(url_for("auth.login"))
    save_refresh_token(token)
    next_path = safe_next_path(session.pop(NEXT_PATH_SESSION_KEY, "/"))
    return redirect(next_path)
