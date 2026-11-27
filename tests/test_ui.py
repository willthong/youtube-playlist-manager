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
ROW_RE = re.compile(r'<tr\b[^>]*data-video-id="(?P<id>[^"]+)"[^>]*>', re.DOTALL)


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


def _seed_playlist_videos(
    app: Flask,
    playlist_id: str,
    videos: list[dict[str, object]],
) -> None:
    """Insert videos, memberships and notes without going through sync."""
    with app.app_context():
        conn = db.get_db()
        for video in videos:
            conn.execute(
                """
                INSERT INTO videos (id, title, channel, duration, status)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    video["id"],
                    video.get("title"),
                    video.get("channel"),
                    video.get("duration"),
                    video.get("status", "available"),
                ),
            )
            conn.execute(
                """
                INSERT INTO playlist_videos (playlist_id, video_id, position)
                VALUES (?, ?, ?)
                """,
                (playlist_id, video["id"], video["position"]),
            )
            if video.get("note") is not None:
                conn.execute(
                    """
                    INSERT INTO notes (video_id, note, updated_at)
                    VALUES (?, ?, ?)
                    """,
                    (video["id"], video["note"], "2024-05-05T00:00:00+00:00"),
                )
        conn.commit()


def _row_ids(html: str) -> list[str]:
    return [match["id"] for match in ROW_RE.finditer(html)]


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


def test_playlist_page_renders_ordered_rows_with_all_columns(
    app: Flask,
    client: FlaskClient,
) -> None:
    _seed_playlists(app, [("p1", "Roadtrip")])
    _seed_playlist_videos(
        app,
        "p1",
        [
            {
                "id": "v2",
                "title": "Second video",
                "channel": "Second Channel",
                "duration": 245,
                "position": 1,
                "note": "A second note",
            },
            {
                "id": "v1",
                "title": "First video",
                "channel": "First Channel",
                "duration": 3723,
                "position": 0,
                "note": "A first note",
            },
            {
                "id": "v3",
                "title": "Gone video",
                "channel": "Gone Channel",
                "duration": 65,
                "position": 2,
                "status": "unavailable",
            },
        ],
    )

    html = client.get("/playlists/p1").get_data(as_text=True)

    assert _row_ids(html) == ["v1", "v2", "v3"]
    tags = {match["id"]: match.group(0) for match in ROW_RE.finditer(html)}
    assert 'data-position="0"' in tags["v1"]
    assert 'data-position="1"' in tags["v2"]
    assert 'data-position="2"' in tags["v3"]
    for tag in tags.values():
        assert 'data-playlist-id="p1"' in tag
        assert 'draggable="true"' in tag

    for heading in ("Title", "Channel", "Duration", "Status", "Note", "Actions"):
        assert heading in html
    assert "First video" in html
    assert "First Channel" in html
    assert "1:02:03" in html
    assert "4:05" in html
    assert "1:05" in html
    assert "A first note" in html
    assert "A second note" in html
    assert "status-available" in html
    assert "status-unavailable" in html
    assert ">available<" in html
    assert ">unavailable<" in html


def test_index_renders_the_first_playlists_rows(app: Flask, client: FlaskClient) -> None:
    _seed_playlists(app, [("p1", "One"), ("p2", "Two")])
    _seed_playlist_videos(
        app,
        "p1",
        [{"id": "v1", "title": "First", "position": 0}],
    )
    _seed_playlist_videos(
        app,
        "p2",
        [{"id": "v2", "title": "Second", "position": 0}],
    )

    html = client.get("/").get_data(as_text=True)

    assert _row_ids(html) == ["v1"]
    assert "First" in html
    assert "Second" not in html


def test_sidebar_links_are_drop_targets_and_copy_move_hint_is_visible(
    app: Flask,
    client: FlaskClient,
) -> None:
    _seed_playlists(app, [("p1", "One"), ("p2", "Two")])

    html = client.get("/playlists/p1").get_data(as_text=True)

    tags = {match["id"]: match.group(0) for match in PLAYLIST_LINK_RE.finditer(html)}
    for playlist_id in ("p1", "p2"):
        assert 'data-drop-target="playlist"' in tags[playlist_id]
        assert f'data-playlist-id="{playlist_id}"' in tags[playlist_id]
    assert 'data-playlist-id="p1"' in html
    assert "Drag to a playlist to copy" in html
    assert "hold Shift to move" in html


def test_bulk_toolbar_select_all_and_destination_dialog_markup(
    app: Flask,
    client: FlaskClient,
) -> None:
    _seed_playlists(app, [("p1", "One"), ("p2", "Two")])
    _seed_playlist_videos(
        app,
        "p1",
        [{"id": "v1", "title": "First", "position": 0}],
    )

    html = client.get("/playlists/p1").get_data(as_text=True)

    assert 'id="bulk-toolbar"' in html
    assert 'data-bulk-action="copy"' in html
    assert 'data-bulk-action="move"' in html
    assert 'data-bulk-action="remove"' in html
    assert "Copy to…" in html
    assert "Move to…" in html
    assert "Remove from playlist" in html
    assert 'id="select-all"' in html
    assert "data-select-all" in html
    assert 'id="bulk-destination-dialog"' in html

    dialog = html[html.index('id="bulk-destination-dialog"') :]
    dialog = dialog[: dialog.index("</md-dialog>")]
    assert 'data-destination-playlist-id="p2"' in dialog
    assert 'data-destination-playlist-id="p1"' not in dialog


def test_empty_playlist_renders_an_empty_state(app: Flask, client: FlaskClient) -> None:
    _seed_playlists(app, [("p1", "Empty")])

    for path in ("/", "/playlists/p1"):
        html = client.get(path).get_data(as_text=True)
        assert _row_ids(html) == []
        assert 'id="playlist-empty-row"' in html
        assert "This playlist is empty" in html
        assert "No videos in this playlist" in html


def test_malicious_video_fields_are_escaped(app: Flask, client: FlaskClient) -> None:
    title = '<script>alert("video")</script>'
    channel = "<img src=x onerror=\"alert('channel')\">"
    note = "<img src=x onerror=\"alert('note')\">"
    _seed_playlists(app, [("p1", "One")])
    _seed_playlist_videos(
        app,
        "p1",
        [
            {
                "id": "v1",
                "title": title,
                "channel": channel,
                "duration": 60,
                "position": 0,
                "note": note,
            }
        ],
    )

    html = client.get("/playlists/p1").get_data(as_text=True)

    assert title not in html
    assert channel not in html
    assert note not in html
    assert "&lt;script&gt;" in html
    assert "&lt;img" in html


def test_playlist_js_module_is_referenced_and_served(app: Flask, client: FlaskClient) -> None:
    _seed_playlists(app, [("p1", "One")])

    for path in ("/", "/playlists/p1"):
        html = client.get(path).get_data(as_text=True)
        assert "/static/js/playlist.js" in html

    script = PROJECT_ROOT / "app" / "static" / "js" / "playlist.js"
    assert script.is_file()
    served = client.get("/static/js/playlist.js")
    assert served.status_code == 200
    assert "javascript" in served.content_type
