"""Startup behaviour when a port is already taken.

782 has a daemon (daemon/mail_bridge) on 8765; the bridge used to bind inside a
daemon thread, so that failure vanished while the HTTP API kept answering.
"""
import socket

import pytest

import bridge_server as bs


def _occupier():
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    sock.listen(1)
    return sock


def test_open_ws_listener_reports_a_taken_port_and_points_at_the_env_var(monkeypatch):
    sock = _occupier()
    try:
        taken = sock.getsockname()[1]
        monkeypatch.setattr(bs, "WS_PORT", taken)
        monkeypatch.setattr(bs, "WS_HOST", "127.0.0.1")
        with pytest.raises(OSError) as err:
            bs.open_ws_listener()
        message = str(err.value)
        assert "AICB_WS_PORT" in message and str(taken) in message
    finally:
        sock.close()


def test_open_ws_listener_returns_a_listening_socket_on_a_free_port(monkeypatch):
    probe = _occupier()
    free = probe.getsockname()[1]
    probe.close()
    monkeypatch.setattr(bs, "WS_PORT", free)
    monkeypatch.setattr(bs, "WS_HOST", "127.0.0.1")
    srv = bs.open_ws_listener()
    try:
        assert srv.fileno() != -1
    finally:
        srv.close()


def test_main_exits_nonzero_without_starting_http_when_the_ws_port_is_taken(monkeypatch, capsys):
    sock = _occupier()
    try:
        taken = sock.getsockname()[1]
        monkeypatch.setattr(bs, "WS_PORT", taken)
        monkeypatch.setattr(bs, "WS_HOST", "127.0.0.1")
        monkeypatch.setattr(bs, "HTTP_PORT", 0)  # would succeed if it got that far
        assert bs.main() == 2
        out = capsys.readouterr().out
        assert "AICB_WS_PORT" in out and "HTTP API listening" not in out
    finally:
        sock.close()
