# youtube-playlist-manager

> [!WARNING]
> **This is a single-user, local-network-only app. There is no app-level auth
> (authentication).**
>
> Anyone who can reach the published port can read your playlists and notes and
> change your YouTube playlists through the stored OAuth token. Run it on a
> trusted machine or local network, keep the port closed to the public internet, and never
> port-forward or deploy it as a public service. Protect `.env` (it holds the
> OAuth client secret and Flask secret) and the `ytpm-data` volume (it holds the
> refresh token and your notes).

A shadow interface for managing **private** YouTube playlists. Create and delete
playlists, copy/move/remove/reorder videos between them, and keep a one-sentence
note per video that lives only in this app.

Only playlists with `privacyStatus == "private"` are imported; public and
unlisted playlists are ignored. Playlist and membership edits are pushed to
YouTube immediately. Notes are stored in the local SQLite database and are never
sent to YouTube. The app manages one Google account at a time.

Playlists can also be hidden from the sidebar. Hiding is a local UI preference:
it never changes the playlist or its contents on YouTube, and hidden playlists
are collected in a collapsible section. Use the icon on a playlist row to hide
or unhide it.

## What you need

- Docker Engine with Docker Compose v2 (`docker compose version`)
- A Google account and a Google Cloud project (one-time setup below)
- For local development without Docker: Python 3.15 and [`uv`](https://docs.astral.sh/uv/)

## One-time Google Cloud setup

Do this once, then copy the resulting client ID and secret into `.env`.

1. **Create a Google Cloud project** at
   <https://console.cloud.google.com/projectcreate> (or select an existing one).
2. **Enable the YouTube Data API v3**: APIs & Services -> Library -> search for
   "YouTube Data API v3" -> Enable.
3. **Configure the OAuth consent screen**: APIs & Services -> OAuth consent
   screen -> User type **External** -> create. Keep the publishing status in
   **Testing**, and add your own Google account under **Test users**. (Testing
   mode is fine for personal use; tokens for test users may expire and need
   re-consent.)
4. **Create an OAuth client**: APIs & Services -> Credentials -> Create
   credentials -> OAuth client ID -> application type **Web application**.
5. **Set the authorized redirect URI** on that client to **exactly** your
   `YT_REDIRECT_URI` value. With the defaults that is:

   ```
   http://localhost:8000/auth/oauth2callback
   ```

   It must match scheme, host, port and path exactly, or Google returns
   `redirect_uri_mismatch`. If you change `PORT`, change both `.env` and the
   Google client.

Copy the client ID and client secret into `.env` in the next step.

## Quick start

```bash
git clone <this-repository-url> youtube-playlist-manager
cd youtube-playlist-manager
cp .env.example .env
# Fill in YT_CLIENT_ID and YT_CLIENT_SECRET from the OAuth client, and set a
# unique SECRET_KEY (see the comment in .env.example for a generator command).
$EDITOR .env
# Pulls the published image. Use `docker compose up --build` to build from this
# checkout instead.
docker compose up
```

Open <http://localhost:8000> (or your configured `PORT`). The first visit sends
you through Google's consent screen; approve access once. The refresh token is
stored in the SQLite database on the `ytpm-data` volume, so later restarts do not
require consent again.

Stop the stack with `docker compose down` (data is kept). To delete the database
and refresh token as well, use `docker compose down -v`.

## Prebuilt images (GHCR)

CI publishes multi-arch (`linux/amd64`, `linux/arm64`) images to the GitHub
Container Registry on every push to `main` and on `v*` tags:

- `ghcr.io/willthong/youtube-playlist-manager:latest` — latest `main`
- `ghcr.io/willthong/youtube-playlist-manager:sha-<full-commit>` — exact commit
- `ghcr.io/willthong/youtube-playlist-manager:<version>` — `v*` tags

`docker compose up` pulls `YTPM_IMAGE` (default `:latest`) and builds from the
cloned source only if the image cannot be pulled. `docker compose up --build`
always builds from source. The package is public, so pulling needs no login; if
you mirror it privately, run `docker login ghcr.io` first (a
`read:packages` token is enough).

## Configuration

All settings come from environment variables, normally via `.env`:

| Variable | Default | Purpose |
| --- | --- | --- |
| `YT_CLIENT_ID` | none | Google OAuth client ID (Web application). |
| `YT_CLIENT_SECRET` | none | Matching Google OAuth client secret. |
| `YT_REDIRECT_URI` | `http://localhost:8000/auth/oauth2callback` | Must exactly match an authorized redirect URI on the OAuth client. |
| `SECRET_KEY` | ephemeral generated key | Signs Flask session cookies. Set a stable random value; the ephemeral fallback logs a warning and invalidates sessions on restart. |
| `DATA_DIR` | `/data` (`./data` in `.env.example`) | Directory holding `app.db` when `DATABASE_PATH` is unset. |
| `DATABASE_PATH` | none | Explicit SQLite file path. Takes precedence over `DATA_DIR`. Compose uses `/data/app.db`. |
| `PORT` | `8000` | Host and container port. |
| `HOST` | `0.0.0.0` | Bind interface. Use `127.0.0.1` to stay on this machine. |
| `YTPM_IMAGE` | `ghcr.io/willthong/youtube-playlist-manager:latest` | Compose image to pull. Pin a tag or SHA for reproducible deployments. |

SQLite location precedence: `DATABASE_PATH` -> `$DATA_DIR/app.db` ->
`/data/app.db`.

Docker Compose always writes to `/data/app.db` on the named `ytpm-data` volume;
`DATA_DIR` in `.env` is for host-side local development only. `.env.example`
includes safe local placeholders, not real secrets.

## Local development without Docker

```bash
uv sync
cp .env.example .env
# .env.example already sets DATA_DIR=./data, which is writable locally.
# Load .env into your shell; this project does not bundle python-dotenv.
set -a; . ./.env; set +a
uv run python -m app
```

Open <http://localhost:8000>. `python -m app` (the same entry point the
container uses) binds `HOST`/`PORT`, which default to `0.0.0.0:8000`, so
changing `PORT` in `.env` is enough. The SQLite file is created at
`./data/app.db` (or at `DATABASE_PATH` if you set it).

`uv run flask --app app run` also works, but Flask's own dev CLI defaults to
`127.0.0.1:5000`; pass `--host "$HOST" --port "$PORT"` if you use it.

Tests and linting:

```bash
uv run pytest -q
uv run ruff check .
uv run ruff format --check .
```

## API and health

- Interactive API docs (Swagger UI): <http://localhost:8000/api/docs>
- OpenAPI document: <http://localhost:8000/api/openapi.json>
- Health/liveness probe: <http://localhost:8000/healthz> (returns
  `{"status": "ok"}`; no auth, no database work)

## Data, backup and security notes

- The Google **refresh token** is stored in the SQLite `auth` table. Treat the
  database file like a password.
- **Notes never leave this machine.** They are not sent to YouTube, not synced
  from it, and not attached to any video on YouTube.
- There is **no retry queue** in v1. A failed YouTube mutation is not saved
  locally; the next successful sync reconciles the UI back to YouTube truth.
- The named volume `ytpm-data` is mounted at `/data`. It is a volume rather than
  a host bind mount so the container's non-root `appuser` can create the SQLite
  file and its WAL/SHM files.
- Back up a consistent database by stopping writes first:

  ```bash
  docker compose stop web
  docker compose cp web:/data/app.db ./app-backup.db
  docker compose start web
  ```

  Restore by copying the file back to `/data/app.db` on the volume with the
  stack stopped.
- Reset everything (database, refresh token, notes): `docker compose down -v`.
  The next start creates a fresh database and asks for consent again.

## Troubleshooting

**`redirect_uri_mismatch` from Google.** `YT_REDIRECT_URI` and the Authorized
redirect URI on the OAuth client must match character for character, including
scheme, `localhost` vs `127.0.0.1`, port and path. Fix both, then restart with
`docker compose up -d --force-recreate`.

**Quota exceeded / `quotaExceeded` errors.** The YouTube Data API gives each
project a small daily quota; large playlists and repeated syncs can exhaust it.
Wait for the Pacific-time reset, or request a quota increase in Google Cloud.
Mutations already applied on YouTube are unaffected.

**Consent is rejected or the token is expired/revoked.** While the OAuth app is
in Testing, refresh tokens can expire (for example after seven days), or you may
revoke access in your Google account. The app self-heals: when Google rejects
the stored refresh token with `invalid_grant`, the dead token is deleted from
SQLite and the browser is sent back through Google's consent screen
automatically. After consent you return to the page you were on. The action that
failed is not replayed — repeat it once you are reconnected.

If you would rather reset everything (database, refresh token, notes), use
`docker compose down -v`.

**`502 youtube_error` right after consent (configuration error).** If Google
rejects a token that was just issued, the app keeps it and returns
`502 youtube_error` instead of looping back through consent. That points at the
OAuth configuration, not a stale token. Check that `YT_CLIENT_ID` and
`YT_CLIENT_SECRET` match the same OAuth client in Google Cloud, that the OAuth
client still exists, and that the OAuth consent screen publishing status is
what you expect (Testing with your account under **Test users**, or Published).
Fix the configuration, then open <http://localhost:8000/auth/login> to reconnect.

**Compose refuses to start and mentions `SECRET_KEY`.** There is no `.env`, or
`SECRET_KEY` is blank. Run `cp .env.example .env` and set a value.

**Port 8000 is already in use.** Set `PORT` in `.env` (for example `PORT=9000`),
update the authorized redirect URI in Google Cloud to match, then restart.

**Need to start over but keep the container image.** `docker compose down -v`
removes the named volume; `docker compose up --build` recreates the database.

## Error handling

YouTube failures return a structured JSON error (`502 youtube_error`); the UI
shows a dismissible, non-blocking app banner. For an upstream YouTube failure,
`details` carries YouTube's own message and reason. The one exception is the
configuration error described in Troubleshooting: a token Google rejects
immediately after consent returns `502 youtube_error` with only a `message` and
no `details`. There is no retry queue in v1: a failed mutation is not saved
locally, the failed action is not replayed, and the next successful sync
reconciles the UI back to YouTube truth.

401 responses use two codes:

- `reauth_required` — the stored refresh token was revoked or expired. The app
  already deleted it and will not retry it. Its `details` carries
  `reason: "invalid_grant"` as well as `auth_url`.
- `unauthorized` — no refresh token is stored, for example because another tab
  cleared it. Its `details` carries only `auth_url`; there is no `reason`.

Both carry `details.auth_url` (`/auth/login`). The UI navigates there
automatically, passing the current page as `next` so consent returns you to it.
The failed action is not replayed; retry it after reconnecting. A token Google
rejects immediately after consent is a configuration error, so the app keeps it
and returns `502 youtube_error` with no redirect (see Troubleshooting).
