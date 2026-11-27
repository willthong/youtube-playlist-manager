"""Tests that the clone-and-run files stay complete and consistent.

PyYAML is not a project dependency, so Compose is checked with text assertions
instead of adding a runtime dependency just for tests.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ENV_EXAMPLE = ROOT / ".env.example"
COMPOSE = ROOT / "docker-compose.yml"
README = ROOT / "README.md"

REQUIRED_ENV_KEYS = (
    "YT_CLIENT_ID",
    "YT_CLIENT_SECRET",
    "YT_REDIRECT_URI",
    "SECRET_KEY",
    "DATA_DIR",
    "PORT",
)


def _text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def test_env_example_documents_every_required_key() -> None:
    text = _text(ENV_EXAMPLE)

    for key in REQUIRED_ENV_KEYS:
        assert re.search(rf"^{key}=\S+$", text, re.MULTILINE), f"missing active {key}"


def test_env_example_documents_optional_overrides() -> None:
    text = _text(ENV_EXAMPLE)

    assert re.search(r"^HOST=\S+$", text, re.MULTILINE)
    assert re.search(r"^#\s*DATABASE_PATH=", text, re.MULTILINE)
    assert re.search(r"^YTPM_IMAGE=\S+$", text, re.MULTILINE)


def test_env_example_uses_placeholders_not_real_secrets() -> None:
    text = _text(ENV_EXAMPLE)

    assert "your-google-oauth-client-id" in text
    assert "your-google-oauth-client-secret" in text
    secret = re.search(r"^SECRET_KEY=(.+)$", text, re.MULTILINE)
    assert secret is not None
    assert "change" in secret.group(1).lower()


def test_compose_passes_oauth_secret_and_port_through() -> None:
    text = _text(COMPOSE)

    for key in ("YT_CLIENT_ID", "YT_CLIENT_SECRET", "YT_REDIRECT_URI", "SECRET_KEY", "PORT"):
        assert re.search(rf'^\s+{key}:\s*"\$\{{{key}', text, re.MULTILINE), key


def test_compose_puts_the_database_on_a_named_volume_at_data() -> None:
    text = _text(COMPOSE)

    assert "DATA_DIR: /data" in text
    assert "DATABASE_PATH: /data/app.db" in text
    assert re.search(r"^\s*-\s*ytpm-data:/data\s*$", text, re.MULTILINE)
    assert not re.search(r"^\s*-\s*\./data:/data", text, re.MULTILINE)
    assert re.search(r"^volumes:\s*$", text, re.MULTILINE)
    assert re.search(r"^  ytpm-data:\s*$", text, re.MULTILINE)


def test_compose_keeps_healthcheck_and_restart_policy() -> None:
    text = _text(COMPOSE)

    assert "healthcheck:" in text
    assert "/healthz" in text
    assert "restart: unless-stopped" in text


def test_readme_has_a_prominent_local_only_warning() -> None:
    head = _text(README)[:2000].lower()

    assert "single-user" in head
    assert "local-network-only" in head
    assert "no app-level" in head
    assert "authentication" in head
    assert "public internet" in head


def test_readme_documents_google_cloud_prerequisites() -> None:
    text = _text(README).lower()

    for phrase in (
        "google cloud",
        "youtube data api v3",
        "oauth consent screen",
        "external",
        "testing",
        "test user",
        "web application",
        "authorized redirect uri",
        "yt_redirect_uri",
    ):
        assert phrase in text, phrase


def test_readme_documents_clone_to_running_steps() -> None:
    text = _text(README).lower()

    for phrase in (
        "git clone",
        "cp .env.example .env",
        "secret_key",
        "docker compose up",
        "http://localhost:8000",
        "/api/docs",
        "/healthz",
    ):
        assert phrase in text, phrase


def test_readme_documents_local_development_commands() -> None:
    text = _text(README)

    for phrase in (
        "uv sync",
        "uv run flask --app app run",
        "uv run pytest",
        "uv run ruff check",
        "uv run ruff format --check",
    ):
        assert phrase in text, phrase


def test_readme_documents_operations_and_troubleshooting() -> None:
    text = _text(README).lower()

    for phrase in (
        "redirect_uri_mismatch",
        "quota",
        "refresh token",
        "docker compose down -v",
        "backup",
        "private",
        "notes",
        "no retry queue",
    ):
        assert phrase in text, phrase


def test_readme_keeps_the_error_handling_section() -> None:
    text = _text(README)

    assert "## Error handling" in text
    assert "502 youtube_error" in text
    assert "non-blocking app banner" in text


def test_compose_pulls_the_published_ghcr_image_with_build_fallback() -> None:
    text = _text(COMPOSE)

    assert "ghcr.io/willthong/youtube-playlist-manager" in text
    assert "YTPM_IMAGE" in text
    assert re.search(r"^\s+build:\s*\.\s*$", text, re.MULTILINE)


def test_ci_publishes_multi_arch_images_to_ghcr() -> None:
    text = _text(ROOT / ".github" / "workflows" / "ci.yml")

    assert "packages: write" in text
    assert "docker/build-push-action@v6" in text
    assert "docker/login-action@v3" in text
    assert "platforms: linux/amd64,linux/arm64" in text
    assert "ghcr.io" in text


def test_readme_documents_prebuilt_images() -> None:
    text = _text(README).lower()

    assert "ghcr.io/willthong/youtube-playlist-manager" in text
    assert "docker compose up --build" in text
