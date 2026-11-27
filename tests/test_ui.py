"""Tests for the server-rendered page shell (no browser, no network)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from flask import Flask, render_template_string
from flask.testing import FlaskClient

from app import auth, create_app, db
from tests.fake_youtube import FakeYouTubeAPI

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SIDEBAR_MARKERS = (
    'id="global-search-form"',
    'id="global-search-input"',
    'name="q"',
    "New playlist",
    'id="sync-button"',
    "Sync now",
    'id="last-sync"',
    'id="new-playlist-dialog"',
    'id="main-content"',
)
PLAYLIST_LINK_RE = re.compile(r'<a\b[^>]*href="/playlists/(?P<id>[^"]+)"[^>]*>', re.DOTALL)


def _make_app(db_path: Path, fake: FakeYouTubeAPI, *, authenticated: bool = True) -> Flask:
    app = create_app(
        {
            "TESTING": True,
            "DATABASE_PATH": str(db_path),
            "YT_CLIENT_ID": "test-client-id",
            "YT_CLIENT_SECRET": "test-client-secret",
            "YOUTUBE_CLIENT_FACTORY": lambda: fake,
        }
    )
    if authenticated:
        with app.app_context():
            auth.save_refresh_token("refresh-token")
    return app


@pytest.fixture
def fake() -> FakeYouTubeAPI:
    return FakeYouTubeAPI()


@pytest.fixture
def app(db_path: Path, fake: FakeYouTubeAPI) -> Flask:
    return _make_app(db_path, fake)


@pytest.fixture
def client(app: Flask) -> FlaskClient:
    return app.test_client()


def _seed_playlists(
    app: Flask,
    playlists: list[tuple[str, str]],
    *,
    published_at: str = "2024-01-01T00:00:00Z",
) -> None:
    with app.app_context():
        conn = db.get_db()
        for playlist_id, title in playlists:
            conn.execute(
                "INSERT INTO playlists (id, title, published_at, etag) VALUES (?, ?, ?, ?)",
                (playlist_id, title, published_at, f"etag-{playlist_id}"),
            )
        conn.commit()


def _assert_sidebar(html: str) -> None:
    for marker in SIDEBAR_MARKERS:
        assert marker in html, f"sidebar marker missing: {marker}"


def test_every_view_renders_the_sidebar_and_main_area(
    app: Flask,
    client: FlaskClient,
    fake: FakeYouTubeAPI,
) -> None:
    _seed_playlists(app, [("p1", "Roadtrip")])

    for path in ("/", "/playlists/p1", "/search?q=beet", "/orphaned"):
        response = client.get(path)

        assert response.status_code == 200, path
        html = response.get_data(as_text=True)
        _assert_sidebar(html)
        assert 'href="/playlists/p1"' in html
        assert 'class="main-content"' in html or 'id="main-content"' in html

    # Rendering a page must never talk to YouTube.
    assert fake.playlist_requests == 0
    assert fake.item_requests == []
    assert fake.created_titles == []


def test_templates_and_local_assets_do_not_reference_an_external_cdn() -> None:
    files = [
        *sorted((PROJECT_ROOT / "app" / "templates").rglob("*.html")),
        *sorted((PROJECT_ROOT / "app" / "static" / "js").rglob("*.js")),
        *sorted((PROJECT_ROOT / "app" / "static" / "css").rglob("*.css")),
    ]

    for path in files:
        text = path.read_text(encoding="utf-8")
        match = re.search(r"https?://", text)
        assert match is None, f"{path.relative_to(PROJECT_ROOT)} references {match.group(0)}"


def test_material_web_is_vendored_and_loaded_from_static(
    client: FlaskClient,
    app: Flask,
) -> None:
    _seed_playlists(app, [("p1", "One")])
    vendor = PROJECT_ROOT / "app" / "static" / "vendor"
    required = (
        "@material/web/dialog/dialog.js",
        "@material/web/button/filled-button.js",
        "@material/web/button/filled-tonal-button.js",
        "@material/web/button/text-button.js",
        "@material/web/textfield/outlined-text-field.js",
        "@material/web/progress/circular-progress.js",
        "lit/index.js",
        "tslib/modules/index.js",
        "VENDOR.md",
    )
    for relative in required:
        assert (vendor / relative).is_file(), f"missing vendored file: {relative}"

    html = client.get("/").get_data(as_text=True)
    assert "/static/vendor/@material/web/" in html
    assert "/static/vendor/lit/index.js" in html
    assert "/static/js/app.js" in html

    served = client.get("/static/vendor/@material/web/dialog/dialog.js")
    assert served.status_code == 200
    assert "javascript" in served.content_type


def test_unauthenticated_html_views_redirect_but_healthz_stays_unguarded(
    db_path: Path,
    fake: FakeYouTubeAPI,
) -> None:
    client = _make_app(db_path, fake, authenticated=False).test_client()

    for path in ("/", "/playlists/p1", "/search?q=x", "/orphaned"):
        response = client.get(path)

        assert response.status_code == 302, path
        assert response.headers["Location"] == "/auth/login"

    health = client.get("/healthz")
    assert health.status_code == 200
    assert health.get_json() == {"status": "ok"}


def test_playlist_links_and_active_state_follow_the_current_view(
    app: Flask,
    client: FlaskClient,
) -> None:
    _seed_playlists(app, [("p1", "One"), ("p2", "Two")])

    html = client.get("/playlists/p2").get_data(as_text=True)
    assert 'href="/playlists/p1"' in html
    assert 'href="/playlists/p2"' in html

    tags = {match["id"]: match.group(0) for match in PLAYLIST_LINK_RE.finditer(html)}
    assert " is-active" not in tags["p1"]
    assert 'aria-current="page"' not in tags["p1"]
    assert " is-active" in tags["p2"]
    assert 'aria-current="page"' in tags["p2"]


def test_empty_state_renders_without_playlists(client: FlaskClient) -> None:
    response = client.get("/")

    assert response.status_code == 200
    html = response.get_data(as_text=True)
    _assert_sidebar(html)
    assert "No playlists yet" in html
    assert "/playlists/" not in html


def test_server_rendered_html_escapes_malicious_playlist_titles_and_notes(
    app: Flask,
    client: FlaskClient,
) -> None:
    title = '<script>alert("playlist")</script>'
    note = "<img src=x onerror=\"alert('note')\">"
    _seed_playlists(app, [("p1", title)])

    html = client.get("/playlists/p1").get_data(as_text=True)

    assert title not in html
    assert "&lt;script&gt;" in html

    with app.test_request_context():
        rendered = render_template_string("{{ note }}", note=note)

    assert note not in rendered
    assert "&lt;img" in rendered
