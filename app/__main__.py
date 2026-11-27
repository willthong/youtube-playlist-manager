"""Run the app with ``python -m app`` (used by the container image)."""

from __future__ import annotations

import os

from app import DEFAULT_HOST, DEFAULT_PORT, create_app


def main() -> None:
    host = os.environ.get("HOST", DEFAULT_HOST)
    port = int(os.environ.get("PORT", DEFAULT_PORT))
    create_app().run(host=host, port=port)


if __name__ == "__main__":
    main()
