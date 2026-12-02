"""Minimal sd_notify client, no python3-systemd dependency.

The unit is `Type=notify` with `WatchdogSec` (V17). systemd passes a socket
in $NOTIFY_SOCKET and expects:

- `READY=1` once, when the daemon is up. Until then the start job is not
  finished, and systemd kills a service that never says it.
- `WATCHDOG=1` at least every $WATCHDOG_USEC microseconds. kubusd sends it
  from the render loop, so a wedged loop is restarted and a healthy one is
  left alone.

Outside systemd there is no socket and every call is a cheap no-op.
"""

from __future__ import annotations

import os
import socket


class Notifier:
    def __init__(self, environ=None):
        environ = os.environ if environ is None else environ
        self._address = environ.get("NOTIFY_SOCKET") or None
        self._sock: socket.socket | None = None
        self.watchdog_interval: float | None = None
        try:
            usec = int(environ.get("WATCHDOG_USEC") or 0)
        except ValueError:
            usec = 0
        if self._address and usec > 0:
            # ping at a third of the timeout: two pings may be lost
            self.watchdog_interval = usec / 1_000_000 / 3

    @property
    def supervised(self) -> bool:
        return self._address is not None

    def _send(self, message: str) -> bool:
        if self._address is None:
            return False
        try:
            if self._sock is None:
                address = self._address
                if address.startswith("@"):  # abstract namespace socket
                    address = "\0" + address[1:]
                sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
                sock.connect(address)
                self._sock = sock
            self._sock.sendall(message.encode())
            return True
        except OSError:
            # systemd restarted under us: reconnect on the next call
            if self._sock is not None:
                try:
                    self._sock.close()
                except OSError:
                    pass
            self._sock = None
            return False

    def ready(self, status: str = "") -> bool:
        return self._send("READY=1" + (f"\nSTATUS={status}" if status else ""))

    def watchdog(self) -> bool:
        return self._send("WATCHDOG=1")

    def status(self, text: str) -> bool:
        return self._send(f"STATUS={text}")

    def stopping(self) -> bool:
        return self._send("STOPPING=1")
