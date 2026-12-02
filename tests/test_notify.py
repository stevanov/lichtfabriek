"""Tests for the sd_notify client (V17)."""

import socket
import sys

import pytest

from kubusd.notify import Notifier


@pytest.fixture()
def systemd(tmp_path):
    """A stand-in for systemd's notification socket."""
    path = str(tmp_path / "notify.sock")
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    sock.bind(path)
    sock.settimeout(2)
    yield path, sock
    sock.close()


def test_outside_systemd_everything_is_a_noop():
    notifier = Notifier({})
    assert not notifier.supervised and notifier.watchdog_interval is None
    assert notifier.ready() is False
    assert notifier.watchdog() is False
    assert notifier.stopping() is False


def test_ready_watchdog_stopping(systemd):
    path, sock = systemd
    notifier = Notifier({"NOTIFY_SOCKET": path, "WATCHDOG_USEC": "60000000"})
    assert notifier.supervised
    assert notifier.ready("rendering") is True
    assert sock.recv(256) == b"READY=1\nSTATUS=rendering"
    assert notifier.watchdog() is True
    assert sock.recv(256) == b"WATCHDOG=1"
    assert notifier.status("ok") and sock.recv(256) == b"STATUS=ok"
    assert notifier.stopping() and sock.recv(256) == b"STOPPING=1"


def test_watchdog_interval_is_a_third_of_the_timeout(systemd):
    path, _ = systemd
    assert Notifier({"NOTIFY_SOCKET": path,
                     "WATCHDOG_USEC": "60000000"}).watchdog_interval == 20.0
    # no watchdog configured in the unit: nothing to feed
    assert Notifier({"NOTIFY_SOCKET": path}).watchdog_interval is None
    assert Notifier({"NOTIFY_SOCKET": path,
                     "WATCHDOG_USEC": "junk"}).watchdog_interval is None
    # WATCHDOG_USEC without a socket (inherited environment) is ignored
    assert Notifier({"WATCHDOG_USEC": "60000000"}).watchdog_interval is None


@pytest.mark.skipif(not sys.platform.startswith("linux"),
                    reason="abstract sockets are a Linux thing")
def test_abstract_socket_address():
    name = "lichtfabriek-test-notify"
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    sock.bind("\0" + name)
    sock.settimeout(2)
    try:
        assert Notifier({"NOTIFY_SOCKET": "@" + name}).ready() is True
        assert sock.recv(64) == b"READY=1"
    finally:
        sock.close()


def test_a_vanished_socket_is_survived_and_picked_up_again(tmp_path):
    path = str(tmp_path / "notify.sock")
    notifier = Notifier({"NOTIFY_SOCKET": path})
    assert notifier.watchdog() is False            # nothing listening yet
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    sock.bind(path)
    sock.settimeout(2)
    try:
        assert notifier.watchdog() is True
        assert sock.recv(64) == b"WATCHDOG=1"
    finally:
        sock.close()
