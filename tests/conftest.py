"""Shared pytest fixtures."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

from app import db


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
