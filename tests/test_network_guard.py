"""The autouse network guard must make real network I/O impossible."""

from __future__ import annotations

import socket

import pytest

MESSAGE = "network access is disabled in tests"


def test_dns_lookup_is_blocked() -> None:
    with pytest.raises(AssertionError, match=MESSAGE):
        socket.getaddrinfo("example.com", 443)

    with pytest.raises(AssertionError, match=MESSAGE):
        socket.gethostbyname("example.com")


def test_creating_a_connection_is_blocked() -> None:
    with pytest.raises(AssertionError, match=MESSAGE):
        socket.create_connection(("127.0.0.1", 8000))


def test_connecting_an_existing_socket_is_blocked() -> None:
    with socket.socket() as sock:
        with pytest.raises(AssertionError, match=MESSAGE):
            sock.connect(("127.0.0.1", 8000))

        with pytest.raises(AssertionError, match=MESSAGE):
            sock.connect_ex(("127.0.0.1", 8000))
