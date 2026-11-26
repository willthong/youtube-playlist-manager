# youtube-playlist-manager

A shadow interface for managing private YouTube playlists. Create/delete playlists,
copy/move/remove/reorder videos between them (synced immediately to YouTube via the
Data API), and keep a one-sentence note per video that lives only in this app.

## Stack

- Python 3.15, Flask, `uv`, `ruff`
- SQLite (raw `sqlite3`, no ORM), FTS5 full-text search
- Material Web components, server-rendered (Jinja) UI
- Docker + Docker Compose

> Under construction — see the issue tracker for the build plan.