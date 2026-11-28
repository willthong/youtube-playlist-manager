"""Tests for the Google OAuth2 flow, token storage and route guard."""

from __future__ import annotations

import base64
import hashlib
import json
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import pytest
import requests
from flask import Flask
from flask.testing import FlaskClient

from app import auth, create_app, db, youtube_client


@pytest.fixture
def app(db_path: Path) -> Flask:
    return create_app(
        {
            "TESTING": True,
            "DATABASE_PATH": str(db_path),
            "YT_CLIENT_ID": "test-client-id",
            "YT_CLIENT_SECRET": "test-client-secret",
            "YT_REDIRECT_URI": "http://localhost:8000/auth/oauth2callback",
        }
    )


@pytest.fixture
def client(app: Flask) -> FlaskClient:
    return app.test_client()


def _stored_tokens(db_path: Path) -> list[str]:
    with closing(db.connect(db_path)) as conn:
        return [
            row["refresh_token"]
            for row in conn.execute("SELECT refresh_token FROM auth ORDER BY rowid")
        ]


def test_login_redirects_to_google_consent_with_required_params(
    client: FlaskClient,
) -> None:
    response = client.get("/auth/login")

    assert response.status_code == 302
    location = response.headers["Location"]
    parsed = urlparse(location)
    params = parse_qs(parsed.query)

    assert parsed.scheme == "https"
    assert parsed.netloc == "accounts.google.com"
    assert params["response_type"] == ["code"]
    assert params["client_id"] == ["test-client-id"]
    assert params["redirect_uri"] == ["http://localhost:8000/auth/oauth2callback"]
    assert params["scope"] == [auth.SCOPES[0]]
    assert params["access_type"] == ["offline"]
    assert params["prompt"] == ["consent"]


def test_callback_persists_refresh_token_and_redirects(
    client: FlaskClient,
    db_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(auth, "exchange_code", lambda code: "refresh-token-1")

    response = client.get("/auth/oauth2callback?code=authorization-code")

    assert response.status_code == 302
    assert response.headers["Location"] == "/"
    assert _stored_tokens(db_path) == ["refresh-token-1"]


def test_second_callback_updates_the_single_auth_row(
    client: FlaskClient,
    db_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(auth, "exchange_code", lambda code: "refresh-token-1")
    client.get("/auth/oauth2callback?code=first")

    monkeypatch.setattr(auth, "exchange_code", lambda code: "refresh-token-2")
    client.get("/auth/oauth2callback?code=second")

    assert _stored_tokens(db_path) == ["refresh-token-2"]


def _s256_challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")


def test_callback_sends_code_verifier_matching_the_login_challenge(
    client: FlaskClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    consent = client.get("/auth/login")
    assert consent.status_code == 302
    challenge = parse_qs(urlparse(consent.headers["Location"]).query)["code_challenge"][0]

    token_requests: list[requests.PreparedRequest] = []

    def stub_send(
        session: requests.Session,
        request: requests.PreparedRequest,
        **kwargs: object,
    ) -> requests.Response:
        token_requests.append(request)
        response = requests.Response()
        response.status_code = 200
        response.request = request
        response.url = request.url
        response.headers["Content-Type"] = "application/json"
        response._content = json.dumps(
            {
                "access_token": "access-token",
                "refresh_token": "refresh-token",
                "expires_in": 3600,
                "token_type": "Bearer",
                "scope": " ".join(auth.SCOPES),
            }
        ).encode()
        return response

    monkeypatch.setattr(requests.Session, "send", stub_send)

    callback = client.get("/auth/oauth2callback?code=authorization-code")

    assert callback.status_code == 302
    assert len(token_requests) == 1
    token_request = token_requests[0]
    assert token_request.url == auth.GOOGLE_TOKEN_URI
    body = parse_qs(token_request.body or "")
    assert "code_verifier" in body, f"token request omitted code_verifier: {body}"
    assert _s256_challenge(body["code_verifier"][0]) == challenge


def test_callback_without_pending_consent_redirects_to_login_without_token_request(
    app: Flask,
    client: FlaskClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    token_requests: list[requests.PreparedRequest] = []

    def stub_send(
        session: requests.Session,
        request: requests.PreparedRequest,
        **kwargs: object,
    ) -> requests.Response:
        token_requests.append(request)
        raise AssertionError("token endpoint must not be called without pending consent")

    monkeypatch.setattr(requests.Session, "send", stub_send)

    response = client.get("/auth/oauth2callback?code=authorization-code")

    assert response.status_code == 302
    assert response.headers["Location"] == "/auth/login"
    assert token_requests == []
    with app.app_context():
        assert auth.get_refresh_token() is None


def test_callback_without_code_redirects_to_login(client: FlaskClient) -> None:
    response = client.get("/auth/oauth2callback")

    assert response.status_code == 302
    assert response.headers["Location"] == "/auth/login"


def test_guard_redirects_to_login_when_no_token(client: FlaskClient) -> None:
    response = client.get("/")

    assert response.status_code == 302
    assert response.headers["Location"] == "/auth/login"


def test_guard_allows_request_after_token_is_stored(app: Flask, client: FlaskClient) -> None:
    with app.app_context():
        auth.save_refresh_token("refresh-token")

    response = client.get("/")

    assert response.status_code == 200


def test_healthz_stays_unguarded(client: FlaskClient) -> None:
    response = client.get("/healthz")

    assert response.status_code == 200
    assert response.get_json() == {"status": "ok"}


def test_credentials_factory_uses_stored_refresh_token(app: Flask) -> None:
    with app.app_context():
        auth.save_refresh_token("stored-token")

        credentials = youtube_client.get_credentials()

        assert credentials is not None
        assert credentials.refresh_token == "stored-token"
        assert credentials.client_id == "test-client-id"
        assert credentials.client_secret == "test-client-secret"
        assert credentials.token is None
        assert credentials.scopes == list(auth.SCOPES)


def test_service_factory_builds_with_stored_credentials(
    app: Flask,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: dict[str, object] = {}
    service = object()

    def fake_build(
        service_name: str,
        version: str,
        *,
        credentials: object,
        **kwargs: object,
    ) -> object:
        calls.update(
            service_name=service_name,
            version=version,
            credentials=credentials,
            kwargs=kwargs,
        )
        return service

    monkeypatch.setattr(youtube_client, "build", fake_build)

    with app.app_context():
        auth.save_refresh_token("stored-token")

        assert youtube_client.build_youtube_service() is service

    assert calls["service_name"] == "youtube"
    assert calls["version"] == "v3"
    credentials = calls["credentials"]
    assert getattr(credentials, "refresh_token", None) == "stored-token"
    assert calls["kwargs"] == {"cache_discovery": False}


def test_service_factory_without_token_raises(app: Flask) -> None:
    with app.app_context(), pytest.raises(youtube_client.MissingCredentialsError):
        youtube_client.build_youtube_service()


def test_missing_token_yields_no_credentials(app: Flask) -> None:
    with app.app_context():
        assert auth.get_refresh_token() is None
        assert youtube_client.get_credentials() is None


def test_stored_refresh_token_survives_an_app_restart(db_path: Path) -> None:
    config = {
        "TESTING": True,
        "DATABASE_PATH": str(db_path),
        "YT_CLIENT_ID": "test-client-id",
        "YT_CLIENT_SECRET": "test-client-secret",
    }
    first = create_app(config)
    with first.app_context():
        auth.save_refresh_token("survives-restart")

    # A new app (and therefore a new database connection) stands in for a
    # process restart: the token must come from the file, not in-memory state.
    restarted = create_app(config)
    with restarted.app_context():
        assert auth.get_refresh_token() == "survives-restart"
        credentials = youtube_client.get_credentials()
        assert credentials is not None
        assert credentials.refresh_token == "survives-restart"

    assert restarted.test_client().get("/").status_code == 200


class StubTokenTransport:
    """Stand-in for ``google.auth.transport.Request`` that never opens a socket."""

    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []

    def __call__(self, **kwargs: object) -> SimpleNamespace:
        self.calls.append(kwargs)
        return SimpleNamespace(
            status=200,
            data=json.dumps(
                {
                    "access_token": "fresh-access-token",
                    "expires_in": 3600,
                    "token_type": "Bearer",
                    "scope": " ".join(auth.SCOPES),
                }
            ).encode(),
        )


def test_expired_access_token_is_refreshed_through_the_token_endpoint(
    app: Flask,
) -> None:
    with app.app_context():
        auth.save_refresh_token("stored-refresh-token")
        credentials = youtube_client.get_credentials()
        assert credentials is not None
        credentials.token = "stale-access-token"
        # google-auth stores naive UTC datetimes in ``expiry``.
        credentials.expiry = datetime.now(UTC).replace(tzinfo=None) - timedelta(minutes=5)
        assert credentials.expired

        transport = StubTokenTransport()
        headers: dict[str, str] = {}
        credentials.before_request(
            transport,
            "GET",
            "https://youtube.googleapis.com/youtube/v3/playlists",
            headers,
        )

    assert credentials.token == "fresh-access-token"
    assert credentials.refresh_token == "stored-refresh-token"
    assert not credentials.expired
    assert headers["authorization"] == "Bearer fresh-access-token"

    assert len(transport.calls) == 1
    call = transport.calls[0]
    assert call["method"] == "POST"
    assert call["url"] == auth.GOOGLE_TOKEN_URI
    body_bytes = call["body"]
    assert isinstance(body_bytes, bytes)
    body = parse_qs(body_bytes.decode())
    assert body["grant_type"] == ["refresh_token"]
    assert body["refresh_token"] == ["stored-refresh-token"]
    assert body["client_id"] == ["test-client-id"]
    assert body["client_secret"] == ["test-client-secret"]
