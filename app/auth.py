"""Google OAuth2 consent flow and refresh-token storage.

The app manages exactly one Google account. The refresh token is kept in the
``auth`` table as a single row; every request builds fresh credentials from it,
so access tokens are refreshed transparently by ``google-auth``.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime
from functools import wraps
from typing import Any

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
    """Persist ``token`` in the single ``auth`` row, updating it if present."""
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
    connection.commit()


def login_required[View: Callable[..., Any]](view: View) -> View:
    """Redirect to the consent flow when no refresh token is stored."""

    @wraps(view)
    def wrapped(*args: Any, **kwargs: Any) -> Any:
        if get_refresh_token() is None:
            return redirect(url_for("auth.login"))
        return view(*args, **kwargs)

    return wrapped


# Friendly aliases for callers that prefer different naming.
require_auth = login_required
get_stored_refresh_token = get_refresh_token
store_refresh_token = save_refresh_token


@bp.get("/login")
def login() -> Any:
    """Send the browser to Google's consent screen."""
    return redirect(authorization_url())


@bp.get("/oauth2callback")
def oauth2callback() -> Any:
    """Handle Google's redirect: store the refresh token and enter the app."""
    code = request.args.get("code")
    if not code:
        return redirect(url_for("auth.login"))

    token = exchange_code(code)
    if token is None:
        return redirect(url_for("auth.login"))
    save_refresh_token(token)
    return redirect("/")
