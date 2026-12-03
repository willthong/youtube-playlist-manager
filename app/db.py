"""SQLite access for the YouTube Playlist Manager (raw ``sqlite3``, no ORM).

Schema
------
The schema is applied by an ordered list of migrations (``MIGRATIONS``); the
applied version is stored in ``PRAGMA user_version``. Each migration runs in a
single transaction and the version bump commits with it, so re-running
``ensure_schema()`` on an up-to-date database is a no-op and a failed migration
leaves the database untouched.

Search
------
``videos_fts`` is a standalone FTS5 table (not external-content or
contentless) kept in sync by triggers. External-content FTS5 requires a single
content table with matching columns, but searchable text lives in two tables
(``videos.title``/``videos.channel`` and ``notes.note``); contentless tables
cannot delete or re-index individual rows without a full rebuild. A plain FTS5
table whose ``rowid`` mirrors ``videos.rowid`` can be deleted/reinserted per row,
which is what the triggers do:

* ``videos_ai``/``videos_au``/``videos_ad`` index one row per video, folding in
  the video's note when one exists.
* ``notes_ai``/``notes_au``/``notes_ad`` rebuild that single FTS row so the note
  column tracks insert/update/delete of ``notes``.

Every connection enables ``PRAGMA foreign_keys = ON`` (SQLite defaults it off).
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from pathlib import Path

from flask import Flask, current_app, g

from app.config import DEFAULT_DATABASE_PATH

_V1_SCHEMA = """
CREATE TABLE IF NOT EXISTS playlists (
    id TEXT PRIMARY KEY,
    title TEXT,
    published_at TEXT,
    etag TEXT
);

CREATE TABLE IF NOT EXISTS videos (
    id TEXT PRIMARY KEY,
    title TEXT,
    channel TEXT,
    channel_id TEXT,
    duration INTEGER,
    published_at TEXT,
    thumbnail_url TEXT,
    status TEXT NOT NULL DEFAULT 'available'
        CHECK (status IN ('available', 'unavailable')),
    etag TEXT
);

CREATE TABLE IF NOT EXISTS playlist_videos (
    playlist_id TEXT NOT NULL REFERENCES playlists (id) ON DELETE CASCADE,
    video_id TEXT NOT NULL REFERENCES videos (id) ON DELETE CASCADE,
    position INTEGER,
    etag TEXT,
    PRIMARY KEY (playlist_id, video_id)
);

CREATE INDEX IF NOT EXISTS ix_playlist_videos_video_id
    ON playlist_videos (video_id);

CREATE TABLE IF NOT EXISTS notes (
    video_id TEXT PRIMARY KEY REFERENCES videos (id) ON DELETE CASCADE,
    note TEXT NOT NULL CHECK (length(note) <= 1000),
    updated_at TEXT
);

CREATE TABLE IF NOT EXISTS auth (
    refresh_token TEXT,
    updated_at TEXT
);

CREATE TABLE IF NOT EXISTS app_state (
    key TEXT PRIMARY KEY,
    value TEXT
);

CREATE VIRTUAL TABLE IF NOT EXISTS videos_fts USING fts5 (
    title,
    channel,
    note,
    tokenize = 'unicode61 remove_diacritics 2'
);

CREATE TRIGGER IF NOT EXISTS videos_ai AFTER INSERT ON videos BEGIN
    INSERT INTO videos_fts (rowid, title, channel, note)
    VALUES (
        new.rowid,
        coalesce(new.title, ''),
        coalesce(new.channel, ''),
        coalesce((SELECT note FROM notes WHERE video_id = new.id), '')
    );
END;

CREATE TRIGGER IF NOT EXISTS videos_au AFTER UPDATE ON videos BEGIN
    DELETE FROM videos_fts WHERE rowid = old.rowid;
    INSERT INTO videos_fts (rowid, title, channel, note)
    VALUES (
        new.rowid,
        coalesce(new.title, ''),
        coalesce(new.channel, ''),
        coalesce((SELECT note FROM notes WHERE video_id = new.id), '')
    );
END;

CREATE TRIGGER IF NOT EXISTS videos_ad AFTER DELETE ON videos BEGIN
    DELETE FROM videos_fts WHERE rowid = old.rowid;
END;

CREATE TRIGGER IF NOT EXISTS notes_ai AFTER INSERT ON notes BEGIN
    DELETE FROM videos_fts
        WHERE rowid = (SELECT rowid FROM videos WHERE id = new.video_id);
    INSERT INTO videos_fts (rowid, title, channel, note)
    SELECT v.rowid, coalesce(v.title, ''), coalesce(v.channel, ''), new.note
    FROM videos AS v
    WHERE v.id = new.video_id;
END;

CREATE TRIGGER IF NOT EXISTS notes_au AFTER UPDATE ON notes BEGIN
    DELETE FROM videos_fts
        WHERE rowid = (SELECT rowid FROM videos WHERE id = old.video_id);
    INSERT INTO videos_fts (rowid, title, channel, note)
    SELECT v.rowid, coalesce(v.title, ''), coalesce(v.channel, ''), new.note
    FROM videos AS v
    WHERE v.id = new.video_id;
END;

CREATE TRIGGER IF NOT EXISTS notes_ad AFTER DELETE ON notes BEGIN
    DELETE FROM videos_fts
        WHERE rowid = (SELECT rowid FROM videos WHERE id = old.video_id);
    INSERT INTO videos_fts (rowid, title, channel, note)
    SELECT v.rowid, coalesce(v.title, ''), coalesce(v.channel, ''), ''
    FROM videos AS v
    WHERE v.id = old.video_id;
END;
"""

_V2_PLAYLIST_HIDDEN = """
ALTER TABLE playlists ADD COLUMN hidden INTEGER NOT NULL DEFAULT 0
    CHECK (hidden IN (0, 1));
"""

#: Ordered ``(version, sql)`` pairs; ``version`` is the resulting user_version.
MIGRATIONS: tuple[tuple[int, str], ...] = (
    (1, _V1_SCHEMA),
    (2, _V2_PLAYLIST_HIDDEN),
)

#: Version a freshly migrated database ends up at.
SCHEMA_VERSION = MIGRATIONS[-1][0]


def connect(database_path: str | Path = DEFAULT_DATABASE_PATH) -> sqlite3.Connection:
    """Open a configured connection, creating the parent directory if needed."""
    path = str(database_path)
    if path != ":memory:":
        Path(path).expanduser().parent.mkdir(parents=True, exist_ok=True)

    conn = sqlite3.connect(path, timeout=5.0)
    conn.row_factory = sqlite3.Row
    # Per-connection: foreign keys are off by default in SQLite.
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 5000")
    conn.execute("PRAGMA journal_mode = WAL")
    return conn


def schema_version(conn: sqlite3.Connection) -> int:
    """Return the applied schema version stored in ``PRAGMA user_version``."""
    return int(conn.execute("PRAGMA user_version").fetchone()[0])


def ensure_schema(conn: sqlite3.Connection) -> int:
    """Apply any pending migrations and return the resulting schema version.

    Safe to call on every startup: migrations already recorded in
    ``user_version`` are skipped.
    """
    version = schema_version(conn)
    for target, sql in MIGRATIONS:
        if target <= version:
            continue
        _apply_migration(conn, target, sql)
        version = target
    return version


def init_db(database_path: str | Path = DEFAULT_DATABASE_PATH) -> None:
    """Create or upgrade the database at ``database_path``."""
    conn = connect(database_path)
    try:
        ensure_schema(conn)
    finally:
        conn.close()


def get_db() -> sqlite3.Connection:
    """Return the request/app-context connection, initializing the schema once."""
    conn = g.get("db")
    if conn is None:
        conn = connect(current_app.config["DATABASE_PATH"])
        ensure_schema(conn)
        g.db = conn
    return conn


def close_db(exception: BaseException | None = None) -> None:
    """Close the app-context connection, if one was opened."""
    conn = g.pop("db", None)
    if conn is not None:
        conn.close()


def init_app(app: Flask) -> None:
    """Register database teardown on a Flask app."""
    app.teardown_appcontext(close_db)


def _apply_migration(conn: sqlite3.Connection, target: int, sql: str) -> None:
    """Run one migration and bump ``user_version`` atomically."""
    if conn.in_transaction:
        raise RuntimeError("ensure_schema() must not run inside a transaction")

    conn.execute("BEGIN IMMEDIATE")
    try:
        for statement in _statements(sql):
            conn.execute(statement)
        # PRAGMA values cannot be parameterized; target comes from MIGRATIONS.
        conn.execute(f"PRAGMA user_version = {int(target)}")
    except BaseException:
        conn.rollback()
        raise
    conn.commit()


def _statements(sql: str) -> Iterator[str]:
    """Split a SQL script into statements, keeping ``BEGIN ... END;`` whole."""
    buffer = ""
    for line in sql.splitlines(keepends=True):
        buffer += line
        if sqlite3.complete_statement(buffer):
            statement = buffer.strip()
            if statement:
                yield statement
            buffer = ""
    if buffer.strip():
        yield buffer.strip()
