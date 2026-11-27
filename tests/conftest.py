"""Shared pytest fixtures."""

from __future__ import annotations

import json
import socket
import sqlite3
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace

import pytest
from googleapiclient.errors import HttpError

from app import db


@pytest.fixture(autouse=True)
def block_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail any test that attempts real network I/O.

    The suite is offline by design: YouTube is always an in-memory fake and
    OAuth refreshes are stubbed. Patching the socket primitives rather than one
    HTTP client catches accidental calls from any library, including DNS.
    """

    def guard(*args: object, **kwargs: object) -> None:
        raise AssertionError(
            "network access is disabled in tests; use the fake YouTube client "
            "or monkeypatch the transport instead"
        )

    monkeypatch.setattr(socket.socket, "connect", guard)
    monkeypatch.setattr(socket.socket, "connect_ex", guard)
    monkeypatch.setattr(socket, "create_connection", guard)
    monkeypatch.setattr(socket, "getaddrinfo", guard)
    monkeypatch.setattr(socket, "gethostbyname", guard)


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    """Path to a throwaway database file for a single test."""
    return tmp_path / "app.db"


@pytest.fixture
def conn(db_path: Path) -> Iterator[sqlite3.Connection]:
    """Connection to a freshly migrated database."""
    connection = db.connect(db_path)
    db.ensure_schema(connection)
    try:
        yield connection
    finally:
        connection.close()


@pytest.fixture
def youtube_http_error() -> Callable[..., HttpError]:
    """Factory for an ``HttpError`` shaped like a YouTube Data API failure."""

    def make(
        status: int = 503,
        message: str = "backend down",
        reason: str = "Service Unavailable",
        *,
        youtube_reason: str = "backendError",
        youtube_status: str | None = None,
    ) -> HttpError:
        error = {
            "code": status,
            "message": message,
            "errors": [{"reason": youtube_reason, "message": message}],
        }
        if youtube_status is not None:
            error["status"] = youtube_status
        content = {"error": error}
        response = SimpleNamespace(status=status, reason=reason)
        return HttpError(response, json.dumps(content).encode())

    return make
