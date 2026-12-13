"""Tests for the server-rendered page shell (no browser, no network)."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from flask import Flask, render_template_string
from flask.testing import FlaskClient

from app import auth, create_app, db, sync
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
    'id="app-error-banner"',
)
PLAYLIST_LINK_RE = re.compile(r'<a\b[^>]*href="/playlists/(?P<id>[^"]+)"[^>]*>', re.DOTALL)
PLAYLIST_ITEM_RE = re.compile(r"<li\b[^>]*>", re.DOTALL)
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


def _seed_app_state(app: Flask, key: str, value: object) -> None:
    """Write one app_state row, replacing any previous value for the key."""
    with app.app_context():
        conn = db.get_db()
        conn.execute(
            """
            INSERT INTO app_state (key, value) VALUES (?, ?)
            ON CONFLICT (key) DO UPDATE SET value = excluded.value
            """,
            (key, json.dumps(value)),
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
        "tslib/tslib.es6.js",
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


def test_import_map_maps_tslib_to_its_browser_esm_build(client: FlaskClient) -> None:
    """A CommonJS/UMD tslib build breaks module linking, so no element upgrades."""
    html = client.get("/").get_data(as_text=True)
    match = re.search(r'<script type="importmap">(?P<map>.*?)</script>', html, re.DOTALL)
    assert match is not None
    import_map = json.loads(match.group("map"))

    assert import_map["imports"]["tslib"] == "/static/vendor/tslib/tslib.es6.js"
    assert "tslib/modules/index.js" not in html
    assert "/static/vendor/tslib/tslib.js" not in html

    served = client.get(import_map["imports"]["tslib"])
    assert served.status_code == 200
    assert "javascript" in served.content_type
    assert "export function __decorate" in served.get_data(as_text=True)


def test_unauthenticated_html_views_redirect_but_healthz_stays_unguarded(
    db_path: Path,
    fake: FakeYouTubeAPI,
) -> None:
    client = _make_app(db_path, fake, authenticated=False).test_client()

    expected = {
        "/": "/auth/login?next=%2F",
        "/playlists/p1": "/auth/login?next=%2Fplaylists%2Fp1",
        "/search?q=x": "/auth/login?next=%2Fsearch%3Fq%3Dx",
        "/orphaned": "/auth/login?next=%2Forphaned",
    }
    for path, location in expected.items():
        response = client.get(path)

        assert response.status_code == 302, path
        assert response.headers["Location"] == location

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


def _set_playlist_hidden(app: Flask, playlist_id: str) -> None:
    with app.app_context():
        conn = db.get_db()
        conn.execute("UPDATE playlists SET hidden = 1 WHERE id = ?", (playlist_id,))
        conn.commit()


def _section(html: str, marker: str, closing: str = "</ul>") -> str:
    """Return the fragment from ``marker`` to the next ``closing`` tag."""
    start = html.index(marker)
    return html[start : html.index(closing, start)]


def test_hidden_playlists_move_to_a_collapsible_sidebar_section(
    app: Flask,
    client: FlaskClient,
) -> None:
    _seed_playlists(app, [("p1", "Visible one"), ("p2", "Hidden one")])
    _set_playlist_hidden(app, "p2")

    html = client.get("/playlists/p1").get_data(as_text=True)

    visible = _section(html, 'id="visible-playlist-list"')
    hidden = _section(html, 'id="hidden-playlist-list"')

    assert 'href="/playlists/p1"' in visible
    assert 'href="/playlists/p2"' not in visible
    assert 'href="/playlists/p2"' in hidden
    assert 'href="/playlists/p1"' not in hidden

    assert 'id="hidden-playlists"' in html
    assert 'id="hidden-playlist-count">1<' in html
    assert 'class="playlist-visibility-toggle"' in visible
    assert 'data-hidden="false"' in visible
    assert 'data-hidden="true"' in hidden
    assert 'aria-label="Hide playlist Visible one"' in visible
    assert 'aria-label="Unhide playlist Hidden one"' in hidden

    active_html = client.get("/playlists/p2").get_data(as_text=True)
    active_details = active_html[active_html.index("<details") :]
    active_details = active_details[: active_details.index(">")]
    assert re.search(r"\sopen(?:\s|>)", active_details)


def test_hidden_section_is_hidden_when_no_playlist_is_hidden(
    app: Flask,
    client: FlaskClient,
) -> None:
    _seed_playlists(app, [("p1", "One")])

    html = client.get("/playlists/p1").get_data(as_text=True)
    details = html[html.index("<details") :]
    details = details[: details.index(">")]

    assert 'id="hidden-playlists"' in details
    assert re.search(r"\shidden(?:\s|>)", details)
    assert 'id="hidden-playlist-list"' in html
    assert html.index('href="/playlists/p1"') < html.index('id="hidden-playlists"')


def test_index_prefers_a_visible_playlist(
    app: Flask,
    client: FlaskClient,
) -> None:
    _seed_playlists(app, [("p1", "Hidden one"), ("p2", "Visible one")])
    _seed_playlist_videos(app, "p1", [{"id": "v1", "title": "Hidden row", "position": 0}])
    _seed_playlist_videos(app, "p2", [{"id": "v2", "title": "Visible row", "position": 0}])
    _set_playlist_hidden(app, "p1")

    html = client.get("/").get_data(as_text=True)

    assert _row_ids(html) == ["v2"]
    assert "Visible row" in html
    assert "Hidden row" not in html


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


def test_playlist_page_renders_ordered_rows_with_media_and_controls(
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

    # Status and the visible Actions header are gone. The header still exposes
    # accessible names for the icon-only controls.
    for heading in ("Thumb", "Title", "Channel", "Duration", "Note"):
        assert heading in html
    assert "Status" not in html
    assert '<th scope="col">Actions</th>' not in html
    assert '<span class="visually-hidden">Actions</span>' in html

    # Thumbnails fall back to YouTube's predictable URL when the database has
    # no stored thumbnail, and titles link to the watch page.
    assert 'class="video-thumb"' in html
    assert "https://i.ytimg.com/vi/v1/mqdefault.jpg" in html
    assert 'class="video-title-link"' in html
    assert "https://www.youtube.com/watch?v=v1" in html
    assert 'target="_blank"' in html
    assert 'rel="noopener noreferrer"' in html

    # Unavailable videos are labelled in the title instead of a status column.
    assert '<span class="deleted-prefix">[Deleted]</span>' in html
    assert "status-badge" not in html
    assert "status-unavailable" not in html

    # Delete is an icon-only control, and the reorder handle sits to its right.
    first_row = html[html.index('data-video-id="v1"') : html.index('data-video-id="v2"')]
    assert 'class="icon-action"' in first_row
    assert ">Remove</button>" not in html
    assert first_row.index('data-row-action="remove"') < first_row.index('class="drag-handle"')

    assert "First video" in html
    assert "First Channel" in html
    assert "1:02:03" in html
    assert "4:05" in html
    assert "1:05" in html
    assert "A first note" in html
    assert "A second note" in html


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


def test_sidebar_links_are_move_targets_and_the_hint_says_so(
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
    assert "Drag the ⠿ handle to reorder" in html
    assert "Drag a row to a playlist to move it" in html
    assert "hold Shift to move" not in html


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


def test_bulk_toolbar_is_sticky_within_the_playlist_panel(
    app: Flask,
    client: FlaskClient,
) -> None:
    """Issue #22: ticked rows keep the bulk actions pinned over the playlist."""
    _seed_playlists(app, [("p1", "One"), ("p2", "Two")])
    _seed_playlist_videos(
        app,
        "p1",
        [{"id": f"v{index}", "title": f"Video {index}", "position": index} for index in range(3)],
    )

    html = client.get("/playlists/p1").get_data(as_text=True)

    # The bar starts hidden when nothing is selected and stays inside the panel,
    # ahead of the table so its sticky containing block ends with the panel.
    panel = html[html.index('<section class="playlist-panel"') :]
    panel = panel[: panel.index("</section>")]
    toolbar = re.search(r'<div id="bulk-toolbar"[^>]*>', panel)
    assert toolbar is not None, "the playlist panel has no bulk toolbar"
    assert re.search(r"\bhidden\b", toolbar.group(0)), (
        "the bulk toolbar must stay hidden until a row is ticked"
    )
    assert toolbar.start() < panel.index('class="table-scroll"'), (
        "the bulk toolbar must precede the table so sticky stays scoped to the panel"
    )

    # The count, all three actions and the destination dialog are unchanged.
    assert 'id="bulk-count"' in panel
    for action in ("copy", "move", "remove"):
        assert f'data-bulk-action="{action}"' in panel
    assert 'id="bulk-destination-dialog"' in html
    assert 'data-destination-playlist-id="p2"' in html

    css = client.get("/static/css/app.css").get_data(as_text=True)
    rules = _css_rules(css)

    def toolbar_declaration(name: str) -> str:
        return _css_declaration(rules, ".bulk-toolbar", name)

    position = toolbar_declaration("position")
    assert position == "sticky", (
        f"the bulk toolbar is not sticky ({position!r}), so it scrolls out of view with the rows"
    )
    top = toolbar_declaration("top")
    assert top == "0.5rem", (
        f"the pinned bulk toolbar must leave a 0.5rem gap at the top, got {top!r}"
    )

    # Above the table but below the fixed app error banner. Read the banner's
    # own z-index rather than hardcoding it here, so moving the banner keeps
    # the stacking contract under test.
    banner_z_index = _css_declaration(rules, ".app-error-banner", "z-index")
    assert re.fullmatch(r"-?\d+", banner_z_index), (
        "app.css has no numeric z-index for .app-error-banner, so the bulk "
        f"toolbar stacking order cannot be checked (got {banner_z_index!r})"
    )
    z_index = toolbar_declaration("z-index")
    assert re.fullmatch(r"\d+", z_index), (
        f"the pinned bulk toolbar needs a numeric z-index, got {z_index!r}"
    )
    assert 1 <= int(z_index) < int(banner_z_index), (
        "the pinned bulk toolbar needs a z-index above the table and below "
        f".app-error-banner ({banner_z_index}), got {z_index!r}"
    )

    # A scroll container on either ancestor would trap the sticky bar, so the
    # panel and the main column must stay free of overflow scrolling.
    for selector in (".playlist-panel", ".main-content"):
        for property_name in ("overflow", "overflow-x", "overflow-y"):
            value = _css_declaration(rules, selector, property_name).lower()
            if not value:
                continue
            scrolling = [
                token
                for token in re.split(r"[\s,]+", value)
                if token and token not in {"visible", "clip"}
            ]
            assert not scrolling, (
                f"{selector} sets {property_name}: {value!r}, which creates a scroll "
                "container and breaks position: sticky on #bulk-toolbar"
            )

    # An opaque theme surface plus border and shadow so rows cannot show through.
    background = toolbar_declaration("background-color") or toolbar_declaration("background")
    assert "var(--" in background, (
        f"the pinned bulk toolbar background is not a theme token: {background!r}"
    )
    for theme in ("light", "dark"):
        tokens = _theme_tokens(rules, theme)
        resolved_background = _substitute_tokens(tokens, background)
        color = _parse_css_color_rgba(resolved_background)
        assert color is not None, (
            f"{theme}: the bulk toolbar background is not a solid color: {background!r}"
        )
        assert color[3] == 1.0, (
            f"{theme}: the bulk toolbar background is translucent "
            f"(alpha {color[3]:g}), so table rows show through: {resolved_background!r}"
        )
    border = toolbar_declaration("border") or toolbar_declaration("border-color")
    assert border and "var(--" in border, (
        f"the pinned bulk toolbar needs a themed border, got {border!r}"
    )
    shadow = toolbar_declaration("box-shadow")
    assert shadow and shadow != "none", (
        "the pinned bulk toolbar needs a shadow so rows scrolling under it are hidden"
    )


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


def test_search_and_orphaned_rows_show_thumbnails_links_and_deleted_prefix(
    app: Flask,
    client: FlaskClient,
) -> None:
    _seed_search_library(app)

    search = client.get("/search").get_data(as_text=True)
    assert 'class="video-thumb"' in search
    assert "https://i.ytimg.com/vi/v1/mqdefault.jpg" in search
    assert 'class="video-title-link"' in search
    assert "https://www.youtube.com/watch?v=v1" in search
    assert '<span class="deleted-prefix">[Deleted]</span>' in search
    assert "status-badge" not in search

    orphaned = client.get("/orphaned").get_data(as_text=True)
    assert 'class="video-thumb"' in orphaned
    assert "https://www.youtube.com/watch?v=v3" in orphaned
    assert '<span class="deleted-prefix">[Deleted]</span>' in orphaned
    assert "status-badge" not in orphaned


def test_search_js_builds_thumbnails_links_and_deleted_prefix(client: FlaskClient) -> None:
    source = client.get("/static/js/search.js").get_data(as_text=True)

    for marker in (
        "video-thumb-link",
        "video-title-link",
        "deleted-prefix",
        "video.watch_url",
        "video.thumbnail_url",
    ):
        assert marker in source


def test_playlist_js_supports_pointer_drag_and_move_to_sidebar(client: FlaskClient) -> None:
    source = client.get("/static/js/playlist.js").get_data(as_text=True)

    for marker in (
        "pointerdown",
        "setPointerCapture",
        "touchmove",
        'data-drop-target="playlist"',
        "dropPlaylistId",
        "drag-ghost",
        "/move",
    ):
        assert marker in source
    assert "event.shiftKey" not in source


def test_video_tables_turn_into_cards_at_narrow_widths(client: FlaskClient) -> None:
    css = client.get("/static/css/app.css").get_data(as_text=True)
    media_start = css.index("@media (max-width: 760px)")
    media = css[media_start:]

    for marker in (
        "#playlist-table tbody tr",
        "#search-table tbody tr",
        "#orphaned-table tbody tr",
        "grid-template-columns",
        "#playlist-table .video-actions",
        "#playlist-table .col-drag",
    ):
        assert marker in media

    # The grab handle is the last control, immediately right of delete.
    assert media.index("#playlist-table .video-actions") < media.index("#playlist-table .col-drag")

    rules = _css_rules(css)
    assert _css_declaration(rules, ".video-title", "font-weight") == "400"
    assert _css_declaration(rules, ".drag-handle", "touch-action") == "none"


# -- issue #12: inline notes, the "All videos" view and the orphaned view ----

NOTE_FIELD_RE = re.compile(
    r"<textarea\b(?P<attrs>[^>]*\bdata-note-input\b[^>]*)>(?P<note>[^<]*)</textarea>",
    re.DOTALL,
)
NOTE_VIDEO_ID_RE = re.compile(r'data-video-id="(?P<id>[^"]+)"')


def _seed_library(
    app: Flask,
    videos: list[dict[str, object]],
    *,
    playlist_id: str | None = None,
) -> None:
    """Insert videos with an optional membership and note (FTS via triggers)."""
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
            if playlist_id is not None:
                conn.execute(
                    """
                    INSERT INTO playlist_videos (playlist_id, video_id, position)
                    VALUES (?, ?, ?)
                    """,
                    (playlist_id, video["id"], video.get("position", 0)),
                )
            if video.get("note") is not None:
                conn.execute(
                    "INSERT INTO notes (video_id, note) VALUES (?, ?)",
                    (video["id"], video["note"]),
                )
        conn.commit()


def _note_fields(html: str) -> dict[str, re.Match[str]]:
    """Map video id to its note ``<textarea>`` match."""
    fields = {}
    for match in NOTE_FIELD_RE.finditer(html):
        video_id = NOTE_VIDEO_ID_RE.search(match["attrs"])
        assert video_id is not None, "note input is missing data-video-id"
        fields[video_id["id"]] = match
    return fields


def _add_membership(
    app: Flask,
    playlist_id: str,
    video_id: str,
    position: int = 0,
) -> None:
    with app.app_context():
        conn = db.get_db()
        conn.execute(
            """
            INSERT INTO playlist_videos (playlist_id, video_id, position)
            VALUES (?, ?, ?)
            """,
            (playlist_id, video_id, position),
        )
        conn.commit()


def _seed_search_library(app: Flask) -> None:
    """Two playlists, four videos, three notes: the search fixture from the API."""
    _seed_playlists(app, [("p1", "One"), ("p2", "Two")])
    _seed_library(
        app,
        [
            {
                "id": "v1",
                "title": "Beetle documentary",
                "channel": "Nature Channel",
                "duration": 3600,
                "note": "great macro shots",
                "position": 0,
            },
            {
                "id": "v2",
                "title": "Cooking pasta",
                "channel": "Chef Beetle",
                "duration": 900,
                "position": 1,
            },
        ],
        playlist_id="p1",
    )
    _seed_library(
        app,
        [
            {
                "id": "v3",
                "title": "Old tape",
                "channel": "Archive",
                "duration": 120,
                "status": "unavailable",
                "note": "beetroot harvesting",
            },
            {
                "id": "v4",
                "title": "Gardening basics",
                "channel": "Green Thumb",
                "duration": 600,
                "note": "garden tips",
            },
        ],
    )
    # v1 is shared by both playlists; v3 remains listed in p2.
    _add_membership(app, "p2", "v1", 0)
    _add_membership(app, "p2", "v3", 1)


def test_playlist_rows_render_an_editable_note_field_with_shared_module(
    app: Flask,
    client: FlaskClient,
) -> None:
    _seed_playlists(app, [("p1", "One")])
    _seed_playlist_videos(
        app,
        "p1",
        [
            {"id": "v1", "title": "First", "position": 0, "note": "a first note"},
            {"id": "v2", "title": "Second", "position": 1},
        ],
    )

    for path in ("/", "/playlists/p1"):
        html = client.get(path).get_data(as_text=True)
        fields = _note_fields(html)

        assert set(fields) == {"v1", "v2"}
        for match in fields.values():
            assert 'rows="1"' in match["attrs"]
            assert 'maxlength="1000"' in match["attrs"]
            assert "aria-label=" in match["attrs"]
            assert 'data-video-id="' in match["attrs"]
        assert fields["v1"]["note"] == "a first note"
        assert fields["v2"]["note"] == ""
        assert "/static/js/notes.js" in html

    served = client.get("/static/js/notes.js")
    assert served.status_code == 200
    assert "javascript" in served.content_type
    source = served.get_data(as_text=True)
    assert "data-note-input" in source
    assert "NOTE_DEBOUNCE_MS = 600" in source
    assert "/note`" in source and '"PUT"' in source
    assert "NOTE_MAX_LENGTH = 1000" in source


def test_note_cells_do_not_render_template_whitespace(client: FlaskClient) -> None:
    css = client.get("/static/css/app.css").get_data(as_text=True)
    start = css.index(".video-note {")
    rule = css[start : css.index("}", start)]

    assert "white-space: normal" in rule
    assert "white-space: pre-wrap" not in rule


def _css_rules(css: str) -> list[tuple[str, str]]:
    """Split the top-level selector rules into (selector list, declaration block).

    Rules nested inside at-rule blocks such as ``@media`` are skipped, so a
    conditional override cannot masquerade as an unconditional declaration.
    """
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.DOTALL)
    rules: list[tuple[str, str]] = []
    depth = 0
    start = 0
    selector = ""
    body_start = 0
    for index, char in enumerate(css):
        if char == "{":
            if depth == 0:
                selector = css[start:index].strip()
                body_start = index + 1
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                if selector and not selector.startswith("@"):
                    rules.append((selector, css[body_start:index]))
                start = index + 1
    return rules


def _css_declaration(rules: list[tuple[str, str]], selector: str, name: str) -> str:
    for selectors, body in rules:
        if selector not in [part.strip() for part in selectors.split(",")]:
            continue
        match = re.search(rf"(?:^|;)\s*{re.escape(name)}\s*:\s*(?P<value>[^;]+);", body)
        if match:
            return match["value"].strip()
    return ""


def _resolve_var(
    rules: list[tuple[str, str]],
    value: str,
    depth: int = 0,
    tokens: dict[str, str] | None = None,
) -> str:
    """Substitute var() references from :root or an explicit token mapping."""
    reference = re.search(r"var\(\s*(--[\w-]+)\s*(?:,\s*([^()]*))?\)", value)
    if not reference or depth >= 8:
        return value
    name = reference.group(1)
    replacement = _css_declaration(rules, ":root", name) if tokens is None else tokens.get(name, "")
    if not replacement:
        replacement = reference.group(2) or ""
    return _resolve_var(
        rules,
        value.replace(reference.group(0), replacement),
        depth=depth + 1,
        tokens=tokens,
    )


def _app_font_stack(rules: list[tuple[str, str]]) -> str:
    for selector in ("body", ":root"):
        value = _css_declaration(rules, selector, "font-family")
        if value:
            return " ".join(_resolve_var(rules, value).split())
    return ""


def test_material_components_and_native_controls_use_the_system_font(
    client: FlaskClient,
) -> None:
    """Static CSS check: there is no browser or font metrics harness here.

    Material Web components set their font through --md-ref-typeface-plain and
    --md-ref-typeface-brand, which default to Roboto. Roboto is not shipped, so
    without a sans-serif fallback the shadow DOM renders serif.
    """
    css = client.get("/static/css/app.css").get_data(as_text=True)
    rules = _css_rules(css)

    app_stack = _app_font_stack(rules)
    assert "system-ui" in app_stack, f"body font is not the system UI stack: {app_stack!r}"

    for token in ("--md-ref-typeface-plain", "--md-ref-typeface-brand"):
        stack = " ".join(_resolve_var(rules, _css_declaration(rules, ":root", token)).split())
        assert stack, f"{token} is not defined on :root"
        assert "sans-serif" in stack, f"{token} would fall back to serif: {stack!r}"
        assert stack == app_stack, f"{token} does not match the body stack: {stack!r}"

    inherit_selectors = [
        selector
        for selectors, body in rules
        for selector in (part.strip() for part in selectors.split(","))
        if _css_declaration([(selector, body)], selector, "font-family").lower() == "inherit"
    ]
    for control in ("button", "input", "select", "textarea"):
        assert any(
            re.search(rf"(?:^|[\s,>(]){control}(?![\w-])", selectors)
            for selectors in inherit_selectors
        ), f"no font-family: inherit rule covers {control!r}"

    # The app must stay offline-friendly: no webfont imports or CDN stylesheets.
    lowered_css = css.lower()
    for marker in ("@import", "@font-face", "fonts.googleapis"):
        assert marker not in lowered_css, f"app.css references a network font: {marker}"

    html = client.get("/").get_data(as_text=True)
    assert "fonts.googleapis" not in html.lower()
    external_stylesheets = [
        tag
        for tag in re.findall(r"<link\b[^>]*>", html, re.IGNORECASE | re.DOTALL)
        if "stylesheet" in tag.lower()
        and re.search(r"href\s*=\s*[\"']https?://", tag, re.IGNORECASE)
    ]
    assert not external_stylesheets, f"external font stylesheet link: {external_stylesheets}"


def test_search_view_server_renders_matches_count_and_rows(
    app: Flask,
    client: FlaskClient,
) -> None:
    _seed_search_library(app)

    html = client.get("/search?q=beet").get_data(as_text=True)

    assert _row_ids(html) == ["v1", "v2", "v3"]
    assert 'data-count="3"' in html
    assert "3 videos" in html
    assert 'id="search-table"' in html
    assert 'id="search-count"' in html

    title_only = client.get("/search?q=documentary").get_data(as_text=True)
    assert _row_ids(title_only) == ["v1"]


def test_search_view_quick_filters_combine(
    app: Flask,
    client: FlaskClient,
) -> None:
    _seed_search_library(app)

    combined = client.get(
        "/search",
        query_string={"q": "beet", "playlist_id": "p1", "has_note": "true"},
    ).get_data(as_text=True)
    assert _row_ids(combined) == ["v1"]

    without_note = client.get("/search", query_string={"has_note": "false"}).get_data(as_text=True)
    assert _row_ids(without_note) == ["v2"]

    unavailable = client.get("/search", query_string={"status": "unavailable"}).get_data(
        as_text=True
    )
    assert _row_ids(unavailable) == ["v3"]
    assert '<span class="deleted-prefix">[Deleted]</span>' in unavailable
    assert "status-unavailable" not in unavailable

    # A blank or unknown filter value means "no filter" rather than an error.
    unknown = client.get("/search", query_string={"status": "deleted", "has_note": "maybe"})
    assert unknown.status_code == 200
    assert set(_row_ids(unknown.get_data(as_text=True))) == {"v1", "v2", "v3", "v4"}


def test_search_table_shows_notes_and_membership_links(
    app: Flask,
    client: FlaskClient,
) -> None:
    _seed_search_library(app)

    html = client.get("/search").get_data(as_text=True)
    fields = _note_fields(html)

    assert fields["v1"]["note"] == "great macro shots"
    assert 'data-note-saved="great macro shots"' in fields["v1"]["attrs"]
    assert 'maxlength="1000"' in fields["v1"]["attrs"]
    assert fields["v2"]["note"] == ""

    assert 'href="/playlists/p1"' in html
    assert 'href="/playlists/p2"' in html
    assert ">One</a>" in html
    assert ">Two</a>" in html
    assert "No playlists" in html  # v4 belongs to none

    # Every row carries the duration in the shared M:SS / H:MM:SS shape.
    assert "1:00:00" in html
    assert "15:00" in html


def test_search_empty_state(app: Flask, client: FlaskClient) -> None:
    _seed_search_library(app)

    matched_nothing = client.get("/search?q=zzzzz").get_data(as_text=True)
    assert 'id="search-empty"' in matched_nothing
    assert "No videos match these filters" in matched_nothing
    assert _row_ids(matched_nothing) == []


def test_search_empty_state_on_an_empty_library(client: FlaskClient) -> None:
    html = client.get("/search").get_data(as_text=True)

    assert 'id="search-empty"' in html
    assert "No videos match these filters" in html
    assert _row_ids(html) == []


@pytest.mark.parametrize(
    "q",
    ['"', "*", "-", "OR", 'beet" OR *', "NEAR(", "<script>alert(1)</script>", "'"],
)
def test_search_view_survives_dangerous_q(
    app: Flask,
    client: FlaskClient,
    q: str,
) -> None:
    _seed_search_library(app)

    response = client.get("/search", query_string={"q": q})

    assert response.status_code == 200, response.get_data(as_text=True)


def test_search_view_escapes_malicious_video_fields(
    app: Flask,
    client: FlaskClient,
) -> None:
    title = '<script>alert("search-title")</script>'
    channel = "<img src=x onerror=\"alert('search-channel')\">"
    note = "<img src=x onerror=\"alert('search-note')\">"
    _seed_playlists(app, [("p1", "One")])
    _seed_library(
        app,
        [
            {
                "id": "v1",
                "title": title,
                "channel": channel,
                "duration": 60,
                "note": note,
                "position": 0,
            }
        ],
        playlist_id="p1",
    )

    html = client.get("/search").get_data(as_text=True)

    assert title not in html
    assert channel not in html
    assert note not in html
    assert "&lt;script&gt;" in html
    assert "&lt;img" in html


def test_sidebar_global_search_lands_on_the_search_view_with_q_applied(
    app: Flask,
    client: FlaskClient,
) -> None:
    _seed_search_library(app)

    html = client.get("/search?q=beet").get_data(as_text=True)

    search_input = html[html.index('id="global-search-input"') :]
    search_input = search_input[: search_input.index("></md-outlined-text-field>")]
    assert 'value="beet"' in search_input
    assert "All videos" in html
    assert _row_ids(html) == ["v1", "v2", "v3"]


def test_orphaned_view_lists_unavailable_and_zero_membership_videos(
    app: Flask,
    client: FlaskClient,
) -> None:
    _seed_playlists(app, [("p1", "One")])
    _seed_library(
        app,
        [{"id": "v1", "title": "Healthy", "duration": 60, "note": "keep me", "position": 0}],
        playlist_id="p1",
    )
    _seed_library(
        app,
        [
            {"id": "v2", "title": "Gone video", "status": "unavailable", "note": "gone note"},
            {"id": "v3", "title": "Playlistless", "duration": 120, "note": "orphan note"},
        ],
    )

    html = client.get("/orphaned").get_data(as_text=True)
    fields = _note_fields(html)

    assert set(_row_ids(html)) == {"v2", "v3"}
    assert "Gone video" in html
    assert "Playlistless" in html
    assert "Healthy" not in html
    assert fields["v2"]["note"] == "gone note"
    assert fields["v3"]["note"] == "orphan note"
    assert '<span class="deleted-prefix">[Deleted]</span>' in html
    assert "Gone video" in html
    assert "status-unavailable" not in html
    assert "status-available" not in html
    assert "2 videos" in html
    assert "/static/js/notes.js" in html


def test_orphaned_view_empty_state(app: Flask, client: FlaskClient) -> None:
    _seed_playlists(app, [("p1", "One")])
    _seed_library(app, [{"id": "v1", "title": "Healthy", "position": 0}], playlist_id="p1")

    html = client.get("/orphaned").get_data(as_text=True)

    assert 'id="orphaned-empty"' in html
    assert "Nothing orphaned" in html
    assert _row_ids(html) == []


def test_orphaned_view_escapes_malicious_video_fields(
    app: Flask,
    client: FlaskClient,
) -> None:
    title = '<script>alert("orphan-title")</script>'
    channel = "<img src=x onerror=\"alert('orphan-channel')\">"
    note = "<img src=x onerror=\"alert('orphan-note')\">"
    _seed_library(
        app,
        [{"id": "v1", "title": title, "channel": channel, "status": "unavailable", "note": note}],
    )

    html = client.get("/orphaned").get_data(as_text=True)

    assert title not in html
    assert channel not in html
    assert note not in html
    assert "&lt;script&gt;" in html
    assert "&lt;img" in html


def test_note_put_from_the_ui_path_persists_and_renders(
    app: Flask,
    client: FlaskClient,
) -> None:
    _seed_playlists(app, [("p1", "One")])
    _seed_playlist_videos(app, "p1", [{"id": "v1", "title": "First", "position": 0}])

    assert _note_fields(client.get("/playlists/p1").get_data(as_text=True))["v1"]["note"] == ""

    # The inline field's save target is the note endpoint for the same video.
    saved = client.put("/api/videos/v1/note", json={"note": "written inline"})
    assert saved.status_code == 200
    assert saved.get_json()["note"] == "written inline"

    html = client.get("/playlists/p1").get_data(as_text=True)
    field = _note_fields(html)["v1"]
    assert field["note"] == "written inline"
    assert 'data-note-saved="written inline"' in field["attrs"]
    notes_source = client.get("/static/js/notes.js").get_data(as_text=True)
    assert "/api/videos/" in notes_source
    assert "/note`" in notes_source

    # The same UI path rejects an over-long note and accepts the limit itself.
    too_long = client.put("/api/videos/v1/note", json={"note": "x" * 1001})
    assert too_long.status_code == 422
    assert _note_fields(client.get("/playlists/p1").get_data(as_text=True))["v1"]["note"] == (
        "written inline"
    )

    at_limit = client.put("/api/videos/v1/note", json={"note": "y" * 1000})
    assert at_limit.status_code == 200
    rendered = client.get("/playlists/p1").get_data(as_text=True)
    assert _note_fields(rendered)["v1"]["note"] == "y" * 1000


def test_library_views_reference_their_local_modules(
    app: Flask,
    client: FlaskClient,
) -> None:
    _seed_search_library(app)

    assert "/static/js/search.js" in client.get("/search").get_data(as_text=True)
    assert "/static/js/notes.js" in client.get("/search").get_data(as_text=True)
    assert "/static/js/notes.js" in client.get("/orphaned").get_data(as_text=True)
    for asset in ("search.js", "notes.js"):
        served = client.get(f"/static/js/{asset}")
        assert served.status_code == 200
        assert "javascript" in served.content_type

    search_js = client.get("/static/js/search.js").get_data(as_text=True)
    assert "field.rows = 1" in search_js


# -- issue #13: shared error banner and no retry queue ----------------------


def test_base_template_exposes_a_dismissible_app_error_banner(
    client: FlaskClient,
) -> None:
    html = client.get("/").get_data(as_text=True)

    assert 'id="app-error-banner"' in html
    assert 'role="alert"' in html
    assert 'aria-atomic="true"' in html
    assert 'id="app-error-message"' in html
    assert 'id="app-error-dismiss"' in html
    assert "Dismiss" in html
    assert 'id="sync-error"' not in html

    banner = html[html.index('id="app-error-banner"') :]
    banner = banner[: banner.index("</div>")]
    assert "hidden" in banner


def test_app_js_routes_errors_through_the_shared_banner(
    client: FlaskClient,
) -> None:
    source = client.get("/static/js/app.js").get_data(as_text=True)

    assert "app-error-banner" in source
    assert "app-error-dismiss" in source
    assert "function showAppError" in source
    assert "function clearAppError" in source
    assert "clearAppError();" in source
    # The banner writes text, never markup, so upstream messages stay escaped.
    assert "textContent" in source
    assert "innerHTML" not in source

    sync_body = source[source.index("function initSyncButton") :]
    sync_body = sync_body[: sync_body.index("function initAppErrorBanner")]
    assert "showError(error)" in sync_body
    assert "showBanner" not in sync_body
    assert "sync-error" not in source


def test_table_bulk_note_and_search_errors_use_the_shared_banner(
    client: FlaskClient,
) -> None:
    for asset in ("playlist.js", "notes.js", "search.js"):
        source = client.get(f"/static/js/{asset}").get_data(as_text=True)
        assert "showError(error)" in source, asset
        assert "showError(error.message)" not in source, asset


# -- slice 3: sync diagnostics for skipped playlists ------------------------

SKIPS_STATE_KEY = sync.LAST_SYNC_SKIPS_KEY


def test_sync_panel_renders_stored_skip_diagnostics(
    app: Flask,
    client: FlaskClient,
) -> None:
    malicious_title = '<script>alert("skip-title")</script>'
    _seed_app_state(
        app,
        SKIPS_STATE_KEY,
        [
            {
                "id": "PL-unreadable",
                "title": "Recipes",
                "reason": "unreadable",
                "privacy_status": "private",
            },
            {
                "id": "PL-unlisted",
                "title": malicious_title,
                "reason": "not_private",
                "privacy_status": "unlisted",
            },
        ],
    )

    html = client.get("/").get_data(as_text=True)

    assert "<details" in html
    assert 'class="sync-skips"' in html
    assert 'id="sync-skips"' in html
    assert "2 playlist(s) skipped last sync" in html

    assert 'data-skip-playlist-id="PL-unreadable"' in html
    assert 'data-skip-reason="unreadable"' in html
    assert 'data-skip-playlist-id="PL-unlisted"' in html
    assert 'data-skip-reason="not_private"' in html

    # The stored title renders as text, so a hostile title is escaped.
    assert "Recipes" in html
    assert malicious_title not in html
    assert "&lt;script&gt;" in html

    assert "YouTube would not serve it (404)" in html
    assert "not private (unlisted)" in html


@pytest.mark.parametrize(
    "stored_skips",
    [None, []],
    ids=["key-absent", "empty-list"],
)
def test_sync_skips_block_is_absent_without_stored_skips(
    app: Flask,
    client: FlaskClient,
    stored_skips: list[dict[str, object]] | None,
) -> None:
    if stored_skips is not None:
        _seed_app_state(app, SKIPS_STATE_KEY, stored_skips)

    html = client.get("/").get_data(as_text=True)

    assert 'id="sync-skips"' not in html


def test_app_js_warns_about_skipped_playlists(client: FlaskClient) -> None:
    """Shallow static check: this repo has no browser/JS test harness.

    The sync button's behaviour is only covered indirectly, by asserting that
    the source handles the new summary field and warns in the console. There
    is no test that executes this code in a browser or DOM.
    """
    source = (PROJECT_ROOT / "app" / "static" / "js" / "app.js").read_text(encoding="utf-8")

    assert "skipped_playlists" in source
    assert "console.warn" in source


def _sidebar(html: str) -> str:
    """Return the markup of the sidebar, or an empty string."""
    start = html.find('<aside class="sidebar"')
    if start == -1:
        return ""
    end = html.find("</aside>", start)
    return html[start : end if end != -1 else len(html)]


def _theme_switch(html: str) -> re.Match[str] | None:
    """The native checkbox wrapped in a label inside the sidebar."""
    return re.search(
        r"<label\b(?P<label>[^>]*)>(?P<content>.*?)"
        r"<input\b(?P<input>[^>]*)>"
        r"(?P<tail>.*?)</label>",
        _sidebar(html),
        re.DOTALL,
    )


def _head(html: str) -> str:
    start = html.lower().find("<head")
    end = html.lower().find("</head>")
    assert start != -1 and end != -1, "page has no <head>"
    return html[start:end]


def _theme_declaration(
    rules: list[tuple[str, str]],
    theme: str,
    name: str,
) -> str:
    """Read a declaration from any selector targeting ``[data-theme="<theme>"]``."""
    for selectors, body in rules:
        parts = [part.strip() for part in selectors.split(",")]
        if not any(f'[data-theme="{theme}"]' in part for part in parts):
            continue
        match = re.search(rf"(?:^|;)\s*{re.escape(name)}\s*:\s*(?P<value>[^;]+);", body)
        if match and match["value"].strip():
            return match["value"].strip()
    return ""


def _served_js_sources(client: FlaskClient) -> dict[str, str]:
    """Fetch every app JS asset through the test client, keyed by static path."""
    sources: dict[str, str] = {}
    js_dir = PROJECT_ROOT / "app" / "static" / "js"
    for path in sorted(js_dir.rglob("*.js")):
        relative = path.relative_to(PROJECT_ROOT / "app" / "static").as_posix()
        response = client.get(f"/static/{relative}")
        assert response.status_code == 200, relative
        assert "javascript" in response.content_type, relative
        sources[relative] = response.get_data(as_text=True)
    return sources


def test_dark_mode_switch_head_script_tokens_and_toggle_module(
    app: Flask,
    client: FlaskClient,
) -> None:
    """Slice A of the theme work: control, no-flash script, tokens and toggle."""
    _seed_playlists(app, [("p1", "Roadtrip")])
    pages: dict[str, str] = {}
    for path in ("/", "/playlists/p1", "/search?q=beet", "/orphaned"):
        response = client.get(path)
        assert response.status_code == 200, path
        pages[path] = response.get_data(as_text=True)

    # A labelled native checkbox at the literal bottom of the sidebar, after the
    # secondary nav, so the switch is reachable from every view.
    switch = _theme_switch(pages["/"])
    assert switch is not None, "no <label> wrapping a native <input> inside the sidebar"
    input_attrs = switch["input"]
    assert re.search(r"type\s*=\s*['\"]checkbox['\"]", input_attrs), (
        f"theme control is not a native checkbox: <input{input_attrs}>"
    )
    assert re.search(r"role\s*=\s*['\"]switch['\"]", input_attrs), (
        "the theme checkbox needs role=switch for assistive technology"
    )
    label_text = " ".join(re.sub(r"<[^>]+>", " ", switch["content"] + switch["tail"]).split())
    assert "Dark mode" in label_text or "Dark mode" in input_attrs, (
        'the theme switch has no accessible name "Dark mode"'
    )
    sidebar = _sidebar(pages["/"])
    secondary_nav_at = sidebar.find('<nav class="secondary-nav"')
    secondary_nav_end = sidebar.find("</nav>", secondary_nav_at)
    new_playlist_at = sidebar.find('id="new-playlist-button"')
    last_sync_at = sidebar.find('id="last-sync"')
    assert secondary_nav_at != -1 and secondary_nav_end != -1, (
        "sidebar is missing the secondary nav"
    )
    assert new_playlist_at != -1 and last_sync_at != -1, (
        "sidebar is missing the New playlist button or sync panel"
    )
    assert switch.start() > secondary_nav_end, "theme switch should sit after the secondary nav"
    assert switch.start() > new_playlist_at and switch.start() > last_sync_at, (
        "theme switch should sit at the bottom of the sidebar"
    )
    trailing = sidebar[switch.end() :]
    assert not re.search(r"<(?:a|button|input)\b", trailing, re.IGNORECASE), (
        "theme switch should be the last control in the sidebar"
    )
    sync_script = re.search(r"<script\b[^>]*>(?P<body>.*?)</script>", trailing, re.DOTALL)
    assert sync_script is not None, "the theme checkbox has no adjacent sync script"
    for needle in ("theme-toggle", "checked", "data-theme"):
        assert needle in sync_script["body"], (
            f"the adjacent theme sync script is missing {needle!r}"
        )
    for path, html in pages.items():
        assert _theme_switch(html) is not None, f"theme switch missing from {path}"

    # The no-flash inline script reads the stored choice (or the OS preference)
    # and sets data-theme before the stylesheet is parsed.
    head = _head(pages["/"])
    stylesheet = re.search(r"<link\b[^>]*rel=['\"]stylesheet['\"][^>]*>", head, re.DOTALL)
    assert stylesheet is not None, "no stylesheet link in <head>"
    inline_scripts = [
        match
        for match in re.finditer(r"<script(?P<attrs>[^>]*)>(?P<body>.*?)</script>", head, re.DOTALL)
        if "src=" not in match["attrs"] and "importmap" not in match["attrs"]
    ]
    theme_scripts = [match for match in inline_scripts if "data-theme" in match["body"]]
    assert theme_scripts, "no inline <head> script sets data-theme before paint"
    theme_script = theme_scripts[0]
    assert theme_script.start() < stylesheet.start(), (
        "the theme script must run before the stylesheet to avoid a flash"
    )
    script = theme_script["body"]
    for needle in (
        "localStorage",
        "getItem",
        "ytpm-theme",
        "matchMedia",
        "prefers-color-scheme",
        "documentElement",
        "data-theme",
    ):
        assert needle in script, f"no-flash head script is missing {needle!r}"

    # Core tokens get a real dark override, plus a matching color-scheme per theme.
    css = client.get("/static/css/app.css").get_data(as_text=True)
    rules = _css_rules(css)
    assert _theme_declaration(rules, "dark", "color-scheme") == "dark", (
        "the dark theme does not set color-scheme: dark"
    )
    assert _theme_declaration(rules, "light", "color-scheme") == "light", (
        "the light theme does not set color-scheme: light"
    )
    core_tokens = (
        "--md-sys-color-surface",
        "--md-sys-color-on-surface",
        "--md-sys-color-surface-container",
        "--md-sys-color-primary",
        "--md-sys-color-on-primary",
        "--md-sys-color-on-surface-variant",
    )
    for token in core_tokens:
        light = _css_declaration(rules, ":root", token)
        dark = _theme_declaration(rules, "dark", token)
        assert light, f"{token} is not defined on :root"
        assert dark, f'{token} has no [data-theme="dark"] override'
    for token in core_tokens[:4]:
        dark = _theme_declaration(rules, "dark", token)
        assert dark != _css_declaration(rules, ":root", token), (
            f"{token} is identical in the light and dark themes"
        )

    toggle_selectors = [selectors for selectors, _ in rules if "data-theme-toggle" in selectors]
    assert toggle_selectors, "app.css does not style the [data-theme-toggle] switch"
    assert ".theme-switch-knob" in css, "app.css does not render the switch knob with a span"
    assert not re.search(r"input\[data-theme-toggle\][^{]*::(?:before|after)", css), (
        "the switch knob must not be drawn by a pseudo-element on the input"
    )

    # A served module wires the checkbox to localStorage and the html attribute.
    sources = _served_js_sources(client)
    wired = {name: source for name, source in sources.items() if "data-theme-toggle" in source}
    assert wired, "no served /static/js module queries [data-theme-toggle]"
    for name, source in wired.items():
        assert "addEventListener" in source, f"{name} never listens for the switch"
        assert "ytpm-theme" in source, f"{name} does not use the ytpm-theme storage key"
        assert "localStorage" in source and "setItem" in source, (
            f"{name} does not persist the explicit choice"
        )
        assert "documentElement" in source, f"{name} does not set data-theme on the <html> element"


def _root_tokens(rules: list[tuple[str, str]]) -> dict[str, str]:
    tokens: dict[str, str] = {}
    for selectors, body in rules:
        if ":root" not in [part.strip() for part in selectors.split(",")]:
            continue
        for name, value in re.findall(r"(--[\w-]+)\s*:\s*([^;]+);", body):
            tokens.setdefault(name, value.strip())
    return tokens


def _theme_tokens(rules: list[tuple[str, str]], theme: str) -> dict[str, str]:
    """Resolve one theme's token environment, falling back to the :root values."""
    tokens = _root_tokens(rules)
    for selectors, body in rules:
        parts = [part.strip() for part in selectors.split(",")]
        if not any(f'[data-theme="{theme}"]' in part for part in parts):
            continue
        for name, value in re.findall(r"(--[\w-]+)\s*:\s*([^;]+);", body):
            tokens[name] = value.strip()
    return tokens


def _substitute_tokens(tokens: dict[str, str], value: str, depth: int = 0) -> str:
    return _resolve_var([], value, depth=depth, tokens=tokens)


def _parse_css_color_rgba(value: str) -> tuple[float, float, float, float] | None:
    """Parse a hex or rgb/rgba colour, keeping its alpha so it cannot be lost."""
    value = value.strip().lower()
    hex_match = re.fullmatch(r"#([0-9a-f]{3,8})", value)
    if hex_match:
        digits = hex_match.group(1)
        if len(digits) in {3, 4}:
            digits = "".join(char * 2 for char in digits)
        if len(digits) not in {6, 8}:
            return None
        channels = [int(digits[index : index + 2], 16) / 255 for index in range(0, len(digits), 2)]
        if len(channels) == 3:
            channels.append(1.0)
        return channels[0], channels[1], channels[2], channels[3]
    rgb_match = re.fullmatch(
        r"rgba?\(\s*([\d.]+%?)[\s,]+([\d.]+%?)[\s,]+([\d.]+%?)"
        r"(?:[\s,/]+([\d.]+%?))?\s*\)",
        value,
    )
    if not rgb_match:
        return None
    channels: list[float] = []
    for channel in rgb_match.groups()[:3]:
        if channel.endswith("%"):
            channels.append(float(channel[:-1]) / 100)
        else:
            channels.append(float(channel) / 255)
    alpha = rgb_match.group(4)
    if alpha is None:
        channels.append(1.0)
    elif alpha.endswith("%"):
        channels.append(float(alpha[:-1]) / 100)
    else:
        channels.append(float(alpha))
    return channels[0], channels[1], channels[2], channels[3]


def _parse_css_color(value: str) -> tuple[float, float, float] | None:
    """Parse an opaque colour; translucent colours are not solid and return None."""
    color = _parse_css_color_rgba(value)
    if color is None or color[3] != 1.0:
        return None
    return color[:3]


def _relative_luminance(color: tuple[float, float, float]) -> float:
    def linearize(channel: float) -> float:
        if channel <= 0.04045:
            return channel / 12.92
        return ((channel + 0.055) / 1.055) ** 2.4

    red, green, blue = (linearize(channel) for channel in color)
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def _contrast_ratio(
    foreground: tuple[float, float, float],
    background: tuple[float, float, float],
) -> float:
    lighter, darker = sorted(
        (_relative_luminance(foreground), _relative_luminance(background)),
        reverse=True,
    )
    return (lighter + 0.05) / (darker + 0.05)


def _rule_color(
    rules: list[tuple[str, str]],
    selector: str,
    properties: tuple[str, ...],
) -> str:
    for property_name in properties:
        value = _css_declaration(rules, selector, property_name)
        if value:
            return value
    return ""


def test_dark_palette_is_complete_and_state_colors_use_theme_tokens(
    client: FlaskClient,
) -> None:
    """Slice B: every light token gets a dark value and state colors use tokens."""
    css = client.get("/static/css/app.css").get_data(as_text=True)
    rules = _css_rules(css)

    # A dark value must be declared for each color token, rather than silently
    # inheriting the light value through the :root cascade.
    root_tokens = _root_tokens(rules)
    color_tokens = sorted(token for token in root_tokens if token.startswith("--md-sys-color-"))
    assert color_tokens, "app.css declares no --md-sys-color-* tokens on :root"
    missing_dark = [token for token in color_tokens if not _theme_declaration(rules, "dark", token)]
    assert not missing_dark, 'the [data-theme="dark"] palette does not override: ' + ", ".join(
        missing_dark
    )

    # The state colors that used to be literals must reference theme tokens so
    # each theme can pick its own legible value.
    state_rules = {
        '.note-status[data-state="saved"]': ("color",),
        ".snackbar": ("color", "background"),
        ".status-available": ("color", "background"),
    }
    for selector, properties in state_rules.items():
        for property_name in properties:
            properties_to_read = (
                ("color",) if property_name == "color" else ("background", "background-color")
            )
            value = _rule_color(rules, selector, properties_to_read)
            assert value, f"app.css declares no {property_name} for {selector}"
            literals = re.findall(
                r"#[0-9a-fA-F]{3,8}\b|\b(?:rgb|rgba|hsl|hsla)\s*\([^)]*\)",
                value,
                re.IGNORECASE,
            )
            assert not literals, f"{selector} {property_name} still hardcodes a color: {value!r}"
            assert "var(--" in value, f"{selector} {property_name} is not a theme token: {value!r}"

    # The paper claims both themes stay legible, so check the WCAG contrast of
    # each state color against the surface it is painted on.
    minimum_contrast = 4.5
    for theme in ("light", "dark"):
        tokens = _theme_tokens(rules, theme)
        surface = _substitute_tokens(tokens, "var(--md-sys-color-surface)")
        checks = [
            (
                '.note-status[data-state="saved"]',
                _rule_color(rules, '.note-status[data-state="saved"]', ("color",)),
                surface,
            )
        ]
        for selector in (".snackbar", ".status-available"):
            checks.append(
                (
                    selector,
                    _rule_color(rules, selector, ("color",)),
                    _rule_color(rules, selector, ("background", "background-color")),
                )
            )
        for label, foreground, background in checks:
            foreground_color = _parse_css_color(_substitute_tokens(tokens, foreground))
            background_color = _parse_css_color(_substitute_tokens(tokens, background))
            assert foreground_color is not None, (
                f"{theme}: {label} color is not a solid color: {foreground!r}"
            )
            assert background_color is not None, (
                f"{theme}: {label} background is not a solid color: {background!r}"
            )
            ratio = _contrast_ratio(foreground_color, background_color)
            assert ratio >= minimum_contrast, (
                f"{theme}: {label} contrast is {ratio:.2f}:1, below {minimum_contrast}:1 "
                f"({foreground} on {background})"
            )


def test_theme_text_and_switch_contrast(client: FlaskClient) -> None:
    """The Material text token and the off-state switch clear WCAG contrast."""
    css = client.get("/static/css/app.css").get_data(as_text=True)
    rules = _css_rules(css)

    for theme in ("light", "dark"):
        tokens = _theme_tokens(rules, theme)
        text = _parse_css_color(
            _substitute_tokens(tokens, "var(--md-sys-color-on-surface-variant)")
        )
        assert text is not None, f"{theme}: on-surface-variant is not a solid color"
        text_backgrounds = {
            "global search label": "--md-sys-color-surface-container",
            "New playlist dialog text": "--md-sys-color-surface-container-high",
        }
        for label, token in text_backgrounds.items():
            background = _parse_css_color(_substitute_tokens(tokens, f"var({token})"))
            assert background is not None, f"{theme}: {label} background is not solid"
            ratio = _contrast_ratio(text, background)
            assert ratio >= 4.5, f"{theme}: {label} contrast is {ratio:.2f}:1, below 4.5:1"

        sidebar = _parse_css_color(
            _substitute_tokens(tokens, "var(--md-sys-color-surface-container)")
        )
        assert sidebar is not None, f"{theme}: sidebar surface is not a solid color"
        for selector in (
            f'html[data-theme="{theme}"] .theme-switch-track',
            f'html[data-theme="{theme}"] .theme-switch-knob',
        ):
            value = _rule_color(rules, selector, ("background", "background-color"))
            assert value, f"app.css declares no background for {selector}"
            color = _parse_css_color(_substitute_tokens(tokens, value))
            assert color is not None, f"{theme}: {selector} background is not solid"
            ratio = _contrast_ratio(color, sidebar)
            assert ratio >= 3.0, (
                f"{theme}: {selector} contrast is {ratio:.2f}:1 against the sidebar, below 3:1"
            )


def _playlist_anchor(html: str, playlist_id: str) -> str:
    """Return the opening <a> tag of one sidebar playlist link."""
    for match in PLAYLIST_LINK_RE.finditer(html):
        if match["id"] == playlist_id:
            return match.group(0)
    raise AssertionError(f"no sidebar playlist link for {playlist_id}")


def _playlist_nav_item(html: str, playlist_id: str) -> str:
    """Return the <li> fragment of one sidebar playlist entry."""
    marker = f'data-playlist-id="{playlist_id}"'
    for match in PLAYLIST_ITEM_RE.finditer(html):
        if marker not in match.group(0):
            continue
        return html[match.start() : html.index("</li>", match.start())]
    raise AssertionError(f"no sidebar <li> for {playlist_id}")


def test_long_playlist_names_truncate_and_fade_without_sidebar_scroll(
    app: Flask,
    client: FlaskClient,
) -> None:
    """Ticket #19: a ~300 character name must not widen or scroll the sidebar."""
    long_visible = "Ambient synth soundscapes for deep focus " + "and then some more " * 15
    long_hidden = "Another very long hidden playlist name " + "that keeps going " * 16
    _seed_playlists(app, [("p1", long_visible), ("p2", long_hidden), ("p3", "Short")])
    _set_playlist_hidden(app, "p2")

    html = client.get("/").get_data(as_text=True)

    visible = _section(html, 'id="visible-playlist-list"')
    hidden = _section(html, 'id="hidden-playlist-list"')
    assert 'href="/playlists/p1"' in visible
    assert 'href="/playlists/p2"' in hidden

    # The full name survives truncation: native tooltip, untouched DOM text,
    # and no aria-label override on the link (the text is the accessible name).
    for playlist_id, name in (("p1", long_visible), ("p2", long_hidden)):
        anchor = _playlist_anchor(html, playlist_id)
        assert f'title="{name}"' in anchor, (
            f"{playlist_id}: the link does not expose the full name as a title tooltip: {anchor}"
        )
        assert not re.search(r'aria-label="[^"]*"', anchor), (
            f"{playlist_id}: an aria-label would override the full DOM text as the "
            f"accessible name: {anchor}"
        )

        # The title truncates on its own; the count and the toggle stay outside it.
        item = _playlist_nav_item(html, playlist_id)
        title = re.search(
            r'<span class="playlist-title"><span class="playlist-title-text">'
            r"(?P<text>.*?)</span></span>",
            item,
            re.DOTALL,
        )
        assert title is not None, f"{playlist_id}: the title has no inner text span: {item}"
        assert title["text"] == name, (
            f"{playlist_id}: truncation must not replace the DOM text, got {title['text']!r}"
        )
        count = re.search(r'<span class="playlist-count">(?P<count>\d+)</span>', item)
        assert count is not None, f"{playlist_id}: the video count is not a separate span"
        assert title.end() < count.start(), f"{playlist_id}: the count sits inside the title"
        link_end = item.index("</a>")
        assert count.end() < link_end, f"{playlist_id}: the count is not the link's sibling"
        assert link_end < item.index('class="playlist-visibility-toggle"'), (
            f"{playlist_id}: the hide/unhide button is inside the truncated link"
        )

    css = client.get("/static/css/app.css").get_data(as_text=True)
    rules = _css_rules(css)

    # No horizontal scrolling, ever: clip is required, hidden is not enough.
    assert _css_declaration(rules, ".sidebar", "overflow-x") == "clip", (
        "the sidebar must set overflow-x: clip so a long name cannot scroll it sideways"
    )
    assert _css_declaration(rules, ".sidebar", "overflow-y") in {"auto", "scroll"}, (
        "the sidebar must keep scrolling vertically"
    )

    # The wrapper is a shrinkable flex child; the inner span does the clipping.
    assert _css_declaration(rules, ".playlist-title", "min-width") == "0", (
        "the title wrapper must shrink with min-width: 0"
    )
    assert _css_declaration(rules, ".playlist-title-text", "text-overflow") == "ellipsis"
    assert _css_declaration(rules, ".playlist-title-text", "white-space") == "nowrap"
    assert _css_declaration(rules, ".playlist-title-text", "overflow") in {"hidden", "clip"}
    assert _css_declaration(rules, ".playlist-title-text", "display") == "block"
    assert _css_declaration(rules, ".playlist-count", "flex") == "none", (
        "the video count must not shrink away"
    )

    # The fade is conditional: short titles keep no mask and no extra ellipsis.
    for selector in (".playlist-title", ".playlist-title-text", ".playlist-title::after"):
        for name in ("mask-image", "-webkit-mask-image", "background-image"):
            value = _css_declaration(rules, selector, name)
            assert "linear-gradient" not in value, (
                f"{selector} fades unconditionally, so short titles would wash out: {value!r}"
            )
    for name in ("mask-image", "-webkit-mask-image"):
        fade = _css_declaration(rules, ".playlist-title.is-truncated .playlist-title-text", name)
        assert "linear-gradient" in fade and "transparent" in fade, (
            f"the truncated title needs a right-edge fade via {name}, got {fade!r}"
        )

    # The ellipsis is painted by the wrapper, outside the masked inner span.
    base_content = _css_declaration(rules, ".playlist-title::after", "content")
    assert "…" not in base_content, (
        f"every title would show an ellipsis, not just truncated ones: {base_content!r}"
    )
    assert _css_declaration(rules, ".playlist-title::after", "display") == "none"
    ellipsis = _css_declaration(rules, ".playlist-title.is-truncated::after", "content")
    assert "…" in ellipsis, (
        f"truncated titles need a wrapper ::after ellipsis outside the mask, got {ellipsis!r}"
    )
    assert _css_declaration(rules, ".playlist-title.is-truncated::after", "display") == "block"

    # The fade must not reach the count or the hide/unhide button.
    for selector in (".playlist-count", ".playlist-visibility-toggle"):
        for name in ("mask-image", "-webkit-mask-image", "background-image"):
            value = _css_declaration(rules, selector, name)
            assert "linear-gradient" not in value, (
                f"{selector} carries the title fade and would wash out the row controls: {value!r}"
            )

    # Unbroken skip reasons and the remaining sidebar children cannot widen it.
    assert _css_declaration(rules, ".sync-skip-reason", "overflow-wrap") == "anywhere"
    for selector in (".brand", ".global-search", ".hidden-playlists summary"):
        assert _css_declaration(rules, selector, "min-width") == "0", (
            f"{selector} can still force the sidebar wider than its column"
        )


def test_app_js_measures_title_overflow_and_refreshes_the_fade(
    client: FlaskClient,
) -> None:
    """Static check: there is no browser harness, so assert the measurement hooks."""
    source = client.get("/static/js/app.js").get_data(as_text=True)

    assert ".playlist-title-text" in source, "app.js does not measure the inner text span"
    assert re.search(
        r"title\.classList\.toggle\(\s*TRUNCATED_TITLE_CLASS\s*,\s*"
        r"text\.scrollWidth\s*>\s*text\.clientWidth\s*\)",
        source,
    ), "app.js must compare the inner span's scrollWidth with its clientWidth"
    assert 'const TRUNCATED_TITLE_CLASS = "is-truncated";' in source
    assert 'window.addEventListener("resize", scheduleTitleTruncationRefresh);' in source
    assert "requestAnimationFrame" in source
    assert "initPlaylistTitleTruncation();" in source, "the initial measurement is not wired"

    # Measuring must never replace or truncate the DOM text itself.
    refresh = source[source.index("export function refreshPlaylistTitleTruncation") :]
    refresh = refresh[: refresh.index("\n}\n")]
    assert "textContent" not in refresh
    assert "innerHTML" not in refresh

    # Hide/unhide moves the item between lists, so it must remeasure as well.
    visibility = source[source.index("function initPlaylistVisibility") :]
    visibility = visibility[: visibility.index("const TRUNCATED_TITLE_CLASS")]
    assert "(hidden ? hiddenList : visibleList).append(item)" in visibility
    assert "scheduleTitleTruncationRefresh();" in visibility


def test_app_js_navigates_to_login_when_a_401_asks_for_reauth(
    client: FlaskClient,
) -> None:
    """Static check: no browser harness, so assert the reauth wiring in source.

    A 401 carrying details.auth_url must send the browser to a same-origin
    login URL with the current page and query as next, and the thrown error
    must be marked so showError returns before flashing the banner while the
    page unloads.
    """
    source = client.get("/static/js/app.js").get_data(as_text=True)

    # Isolate the shared fetch helper so the rules cannot be satisfied by
    # unrelated redirects elsewhere in the module (e.g. the new-playlist form).
    start = source.index("export async function apiFetch")
    end = source.index("\nexport ", start + 1)
    api_fetch = source[start:end]

    assert "auth_url" in api_fetch, "apiFetch must read details.auth_url from a 401 response"
    assert re.search(r"\bstatus\b\s*===?\s*401", api_fetch), (
        "the reauth branch must trigger on a 401 response"
    )

    # Resolve the login URL against the page origin and refuse cross-origin URLs.
    assert re.search(r"new URL\(\s*[^,]+,\s*window\.location\.origin\s*\)", api_fetch), (
        "apiFetch must resolve auth_url against window.location.origin"
    )
    assert re.search(
        r"\.origin\s*[!=]==?\s*window\.location\.origin"
        r"|window\.location\.origin\s*[!=]==?\s*[\w.]+\.origin",
        api_fetch,
    ), "apiFetch must refuse auth_url values that leave the origin"

    # Preserve the current page through consent.
    assert "window.location.pathname" in api_fetch
    assert "window.location.search" in api_fetch
    assert re.search(r"searchParams\.(?:set|append)\(\s*[\"']next[\"']", api_fetch), (
        "apiFetch must append the current page as the next query parameter"
    )

    assert re.search(r"window\.location\.assign\(\s*\w", api_fetch), (
        "apiFetch must navigate to the login URL with window.location.assign"
    )
    assert re.search(r"\bredirecting\b\s*=\s*true", api_fetch), (
        "the thrown ApiError must be marked as redirecting"
    )

    # showError must bail out for that marked error instead of flashing a banner.
    start = source.index("export function showError")
    end = source.index("\nexport ", start + 1)
    show_error = source[start:end]
    assert re.search(r"if\s*\([^)]*redirecting[^)]*\)\s*\{?\s*return", show_error), (
        "showError must return early for a redirecting error"
    )
