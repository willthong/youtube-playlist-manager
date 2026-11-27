"""Tests for the generated OpenAPI spec and the Swagger UI mount (no network)."""

from __future__ import annotations

from pathlib import Path

import pytest
from flask import Flask
from flask.testing import FlaskClient

from app import create_app

#: Every endpoint the spec is expected to document, grouped by area.
EXPECTED_PATHS = {
    "playlists": {
        "/api/playlists",
        "/api/playlists/{playlist_id}",
    },
    "memberships": {
        "/api/videos/{video_id}/copy",
        "/api/videos/{video_id}/move",
        "/api/playlists/{playlist_id}/videos/{video_id}",
    },
    "notes": {"/api/videos/{video_id}/note"},
    "search": {"/api/search"},
    "sync": {"/api/sync"},
    "auth": {"/auth/login", "/auth/oauth2callback"},
}

HTTP_METHODS = {"get", "put", "post", "delete", "options", "head", "patch", "trace"}

#: Counters the sync response must document.
SYNC_FIELDS = {
    "playlists_added",
    "playlists_updated",
    "playlists_removed",
    "videos_added",
    "videos_updated",
    "videos_unavailable",
    "memberships_added",
    "memberships_updated",
    "memberships_removed",
    "last_sync_at",
}


@pytest.fixture
def app(db_path: Path) -> Flask:
    return create_app({"TESTING": True, "DATABASE_PATH": str(db_path)})


@pytest.fixture
def client(app: Flask) -> FlaskClient:
    return app.test_client()


@pytest.fixture
def spec(client: FlaskClient) -> dict:
    response = client.get("/api/openapi.json")
    assert response.status_code == 200
    return response.get_json()


def test_swagger_ui_is_served_at_api_docs(client: FlaskClient) -> None:
    response = client.get("/api/docs")

    assert response.status_code == 200
    assert response.content_type.startswith("text/html")
    body = response.get_data(as_text=True)
    assert "swagger" in body.lower()
    assert "/api/openapi.json" in body


def test_spec_is_openapi_31_with_info_and_every_path(client: FlaskClient, spec: dict) -> None:
    response = client.get("/api/openapi.json")

    assert response.content_type.startswith("application/json")
    assert spec["openapi"] == "3.1.0"
    assert spec["info"] == {
        "title": "YouTube Playlist Manager API",
        "version": "0.1.0",
    }
    documented = set(spec["paths"])
    for area, paths in EXPECTED_PATHS.items():
        assert paths <= documented, f"{area} paths missing from the spec"


def _operations(spec: dict) -> list[tuple[str, str, dict]]:
    """Return ``(path, method, operation)`` for every documented operation."""
    return [
        (path, method, operation)
        for path, path_item in spec["paths"].items()
        for method, operation in path_item.items()
        if method in HTTP_METHODS
    ]


def test_every_operation_documents_a_response_schema(spec: dict) -> None:
    for path, method, operation in _operations(spec):
        responses = operation.get("responses")
        assert responses, f"{method.upper()} {path} has no documented responses"
        if path.startswith("/auth/"):
            # Browser redirects have no JSON body by design.
            assert "302" in responses
            continue
        success = {code: response for code, response in responses.items() if code.startswith("2")}
        assert success, f"{method.upper()} {path} has no success response"
        assert all("content" in response for response in success.values()), (
            f"{method.upper()} {path} success response has no schema"
        )


def test_request_bodies_reference_schemas(spec: dict) -> None:
    for path, method, operation in _operations(spec):
        if "requestBody" not in operation:
            continue
        schema = operation["requestBody"]["content"]["application/json"]["schema"]
        assert schema["$ref"].startswith("#/components/schemas/"), (
            f"{method.upper()} {path} has an inline request schema"
        )


def test_sync_documents_its_summary_schema(spec: dict) -> None:
    operation = spec["paths"]["/api/sync"]["post"]
    schema = operation["responses"]["200"]["content"]["application/json"]["schema"]

    assert schema == {"$ref": "#/components/schemas/SyncSummary"}
    summary = spec["components"]["schemas"]["SyncSummary"]
    assert set(summary["required"]) == SYNC_FIELDS
    assert set(summary["properties"]) == SYNC_FIELDS
    counters = {
        name: field for name, field in summary["properties"].items() if name != "last_sync_at"
    }
    assert all(field["type"] == "integer" for field in counters.values())
    assert summary["properties"]["last_sync_at"]["type"] == "string"
