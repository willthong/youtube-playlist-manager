"""Tests for environment resolution (SQLite location and Flask secret)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from flask import Flask

from app import create_app
from app.config import (
    DEFAULT_DATABASE_PATH,
    DEFAULT_REDIRECT_URI,
    resolve_database_path,
    resolve_secret_key,
    resolve_settings,
)


def test_database_path_defaults_to_container_volume() -> None:
    assert resolve_database_path({}) == DEFAULT_DATABASE_PATH == "/data/app.db"


def test_data_dir_places_database_below_that_directory() -> None:
    assert resolve_database_path({"DATA_DIR": "./data"}) == "./data/app.db"
    assert resolve_database_path({"DATA_DIR": "/srv/ytpm"}) == "/srv/ytpm/app.db"


def test_explicit_database_path_wins_over_data_dir() -> None:
    path = resolve_database_path({"DATABASE_PATH": "/tmp/explicit.db", "DATA_DIR": "/srv/ytpm"})
    assert path == "/tmp/explicit.db"


def test_blank_values_fall_through_to_the_next_precedence() -> None:
    assert resolve_database_path({"DATABASE_PATH": "  ", "DATA_DIR": "  "}) == (
        DEFAULT_DATABASE_PATH
    )
    assert resolve_database_path({"DATABASE_PATH": "", "DATA_DIR": "/srv/ytpm"}) == (
        "/srv/ytpm/app.db"
    )


def test_configured_secret_key_is_used_verbatim() -> None:
    assert resolve_secret_key({"SECRET_KEY": "  stable-secret  "}) == "stable-secret"


def test_missing_secret_key_generates_a_fresh_ephemeral_key() -> None:
    first = resolve_secret_key({})
    second = resolve_secret_key({})

    assert len(first) == 64
    assert re.fullmatch(r"[0-9a-f]{64}", first)
    assert first != second


def test_settings_defaults_include_redirect_uri_and_empty_oauth_values() -> None:
    settings = resolve_settings(environ={})

    assert settings["SECRET_KEY"]
    assert settings["DATABASE_PATH"] == DEFAULT_DATABASE_PATH
    assert settings["DATA_DIR"] == "/data"
    assert settings["YT_CLIENT_ID"] == ""
    assert settings["YT_CLIENT_SECRET"] == ""
    assert settings["YT_REDIRECT_URI"] == DEFAULT_REDIRECT_URI


@pytest.fixture
def clean_config_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Remove config variables that might leak in from the host shell."""
    for name in (
        "SECRET_KEY",
        "DATABASE_PATH",
        "DATA_DIR",
        "YT_CLIENT_ID",
        "YT_CLIENT_SECRET",
        "YT_REDIRECT_URI",
    ):
        monkeypatch.delenv(name, raising=False)


def test_create_app_uses_environment_values(
    clean_config_env: None,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("SECRET_KEY", "env-secret")
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("YT_CLIENT_ID", "env-client")

    app = create_app({"TESTING": True})

    assert isinstance(app, Flask)
    assert app.secret_key == "env-secret"
    assert app.config["SECRET_KEY"] == "env-secret"
    assert app.config["DATABASE_PATH"] == str(tmp_path / "app.db")
    assert app.config["YT_CLIENT_ID"] == "env-client"


def test_create_app_config_overrides_environment(
    clean_config_env: None,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("SECRET_KEY", "env-secret")
    monkeypatch.setenv("DATABASE_PATH", "/env/app.db")
    override_path = tmp_path / "override.db"

    app = create_app(
        {
            "TESTING": True,
            "SECRET_KEY": "override-secret",
            "DATABASE_PATH": str(override_path),
        }
    )

    assert app.secret_key == "override-secret"
    assert app.config["DATABASE_PATH"] == str(override_path)


def test_create_app_derives_path_from_config_data_dir(
    clean_config_env: None,
    tmp_path: Path,
) -> None:
    app = create_app({"TESTING": True, "DATA_DIR": str(tmp_path)})

    assert app.config["DATABASE_PATH"] == str(tmp_path / "app.db")


def test_create_app_boots_without_a_configured_secret(clean_config_env: None) -> None:
    app = create_app({"TESTING": True})

    assert isinstance(app.secret_key, str)
    assert len(app.secret_key) == 64
