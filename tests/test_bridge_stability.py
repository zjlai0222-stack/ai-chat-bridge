"""Regression tests for stale extension socket cleanup (ACB-STALE-1)."""
import threading

import bridge_server as bs


def test_old_socket_close_does_not_fail_the_new_connection():
    hub = bs.ExtensionHub()
    old = object()
    new = object()
    hub.set_connection(old)
    hub.set_connection(new)
    entry = {"event": threading.Event(), "response": None}
    with hub._lock:
        hub._pending["job"] = entry

    hub.clear_connection(old)

    assert hub.is_connected()
    assert entry["response"] is None
    assert not entry["event"].is_set()


def test_current_socket_close_fails_only_its_pending():
    hub = bs.ExtensionHub()
    conn = object()
    hub.set_connection(conn)
    entry = {"event": threading.Event(), "response": None}
    with hub._lock:
        hub._pending["job"] = entry

    hub.clear_connection(conn)

    assert not hub.is_connected()
    assert entry["response"]["ok"] is False
    assert entry["event"].is_set()
