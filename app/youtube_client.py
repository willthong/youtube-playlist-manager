"""Reusable YouTube Data API client built from the stored refresh token.

Later issues use :func:`get_youtube_service` to obtain an authorized
``googleapiclient`` service. Credentials are built per request from the single
refresh token persisted by the OAuth flow; ``google-auth`` refreshes the access
token automatically before the first API call when needed.
"""

from __future__ import annotations

from typing import Any

from flask import current_app
from google.oauth2.credentials import Credentials
from googleapiclient import discovery

from app.auth import GOOGLE_TOKEN_URI, SCOPES, get_refresh_token

YOUTUBE_SERVICE_NAME = "youtube"
YOUTUBE_API_VERSION = "v3"


class MissingCredentialsError(RuntimeError):
    """Raised when a YouTube client is requested before OAuth consent."""


def credentials_from_refresh_token(
    refresh_token: str,
    *,
    client_id: str | None = None,
    client_secret: str | None = None,
) -> Credentials:
    """Build refreshable credentials from a stored refresh token."""
    return Credentials(
        token=None,
        refresh_token=refresh_token,
        token_uri=GOOGLE_TOKEN_URI,
        client_id=client_id or current_app.config.get("YT_CLIENT_ID", ""),
        client_secret=client_secret or current_app.config.get("YT_CLIENT_SECRET", ""),
        scopes=list(SCOPES),
    )


def get_credentials(refresh_token: str | None = None) -> Credentials | None:
    """Return credentials for ``refresh_token`` (or the stored one), if any."""
    token = refresh_token or get_refresh_token()
    if not token:
        return None
    return credentials_from_refresh_token(token)


def build(
    service_name: str,
    version: str,
    *,
    credentials: Credentials,
    **kwargs: Any,
) -> Any:
    """Thin wrapper around ``discovery.build`` so tests can patch one seam."""
    return discovery.build(service_name, version, credentials=credentials, **kwargs)


def build_youtube_service(credentials: Credentials | None = None) -> Any:
    """Build an authorized YouTube Data API v3 service for the stored account."""
    creds = credentials or get_credentials()
    if creds is None:
        raise MissingCredentialsError("No YouTube refresh token stored; visit /auth/login")
    return build(
        YOUTUBE_SERVICE_NAME,
        YOUTUBE_API_VERSION,
        credentials=creds,
        cache_discovery=False,
    )


# Friendly aliases for callers that prefer different naming.
get_youtube_service = build_youtube_service
get_youtube_client = build_youtube_service
build_credentials = credentials_from_refresh_token
