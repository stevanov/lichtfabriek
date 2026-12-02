"""kubusd MQTT transport.

`MqttLink` keeps a connection to the broker alive on paho's network thread
and hands every message on the Pi's topics to the controller. Best effort
(V3): when the broker is unreachable the show simply goes on, and paho keeps
retrying with a growing delay.

The session is clean: what the Pi needs after a reconnect is the retained
message per topic, which the broker sends on subscribe, not a backlog.

`StatusReporter` publishes a sealed, retained heartbeat on `<prefix>/status`
so the console can show what the Pi is really doing.
"""

from __future__ import annotations

import logging
import threading
import time

from shared import crypto
from shared.mqttutil import disconnect_reason, new_client, succeeded

log = logging.getLogger("kubusd.mqtt")


class MqttLink:
    def __init__(self, cfg, on_message, client_factory=new_client):
        self.cfg = cfg
        self.connected = False
        self.on_connected = None  # called after each successful (re)connect
        self._on_message = on_message
        self._client_factory = client_factory
        self._client = None
        self._last_fail_log = float("-inf")

    def start(self) -> None:
        client = self._client_factory(self.cfg.client_id, clean_session=True)
        if self.cfg.mqtt_username:
            client.username_pw_set(self.cfg.mqtt_username, self.cfg.mqtt_password)
        client.on_connect = self._handle_connect
        client.on_disconnect = self._handle_disconnect
        client.on_connect_fail = self._handle_connect_fail
        client.on_message = self._handle_message
        client.reconnect_delay_set(min_delay=1, max_delay=60)
        self._client = client
        client.connect_async(self.cfg.mqtt_broker, self.cfg.mqtt_port, keepalive=60)
        client.loop_start()
        log.info("connecting to %s:%s as %s", self.cfg.mqtt_broker,
                 self.cfg.mqtt_port, self.cfg.client_id)

    # paho callbacks: an exception here would end paho's network thread

    def _handle_connect(self, client, userdata, flags, reason, *_):
        try:
            if not succeeded(reason):
                log.warning("broker refused the connection: %s", reason)
                return
            for topic in self.cfg.topics.inbound:
                client.subscribe(topic, qos=1)
            self.connected = True
            log.info("connected; subscribed to %s/#", self.cfg.mqtt_topic_prefix)
            if self.on_connected is not None:
                self.on_connected()
        except Exception:  # noqa: BLE001
            log.exception("error in the connect handler")

    def _handle_disconnect(self, client, userdata, *args):
        self.connected = False
        try:
            reason = disconnect_reason(args)
            if not succeeded(reason):
                log.warning("connection to the broker lost: %s", reason)
        except Exception:  # noqa: BLE001
            log.exception("error in the disconnect handler")

    def _handle_connect_fail(self, client, userdata, *_):
        now = time.monotonic()
        if now - self._last_fail_log >= 300:
            self._last_fail_log = now
            log.warning("broker %s:%s is not reachable; still trying",
                        self.cfg.mqtt_broker, self.cfg.mqtt_port)

    def _handle_message(self, client, userdata, message):
        try:
            self._on_message(message.topic, bytes(message.payload),
                             bool(message.retain))
        except Exception:  # noqa: BLE001
            log.exception("error in the message handler")

    def publish(self, topic: str, payload: bytes, retain: bool = False,
                qos: int = 0) -> bool:
        """Send if connected. Nothing is queued for later."""
        if self._client is None or not self.connected:
            return False
        try:
            self._client.publish(topic, payload, qos=qos, retain=retain)
            return True
        except Exception as e:  # noqa: BLE001
            log.warning("publish to %s failed: %s", topic, e)
            return False

    def stop(self) -> None:
        if self._client is None:
            return
        for step in (self._client.disconnect, self._client.loop_stop):
            try:
                step()
            except Exception:  # noqa: BLE001
                pass
        self.connected = False


class StatusReporter(threading.Thread):
    """Publishes the status every `interval` seconds, and shortly after
    `request()` (a pattern was applied, a message was refused, the broker
    reconnected), but never more often than MIN_GAP."""

    MIN_GAP = 2.0
    # The counter must keep rising across reboots, also while the clock is
    # wrong. Rather than a database write per heartbeat, a block of counters
    # (six hours of clock) is reserved ahead and the reservation is all that
    # is stored.
    RESERVE = 6 * 3600 * crypto.TICKS_PER_SECOND

    def __init__(self, link: MqttLink, controller, output, db, interval: int):
        super().__init__(name="status", daemon=True)
        self._link = link
        self._controller = controller
        self._output = output
        self._db = db
        self._interval = interval
        self._wake = threading.Event()
        self._stopping = threading.Event()
        try:
            self._last = int(db.kv_get("status_counter") or -1)
        except Exception:  # noqa: BLE001
            self._last = -1
        self._reserved = self._last

    def request(self) -> None:
        self._wake.set()

    def stop(self) -> None:
        self._stopping.set()
        self._wake.set()

    def run(self) -> None:
        if self._interval <= 0:
            return
        last = float("-inf")
        while not self._stopping.is_set():
            self._wake.wait(self._interval)
            # a request right after a publish waits out the gap; one that
            # comes later (the usual case) goes out at once
            gap = self.MIN_GAP - (time.monotonic() - last)
            if gap > 0 and self._stopping.wait(gap):
                break
            if self._stopping.is_set():
                break
            self._wake.clear()
            try:
                self.publish()
            except Exception:  # noqa: BLE001
                log.exception("status publish failed")
            last = time.monotonic()

    def snapshot(self) -> dict:
        status = self._controller.status()
        output = self._output
        status["every"] = self._interval  # lets the console tell late from offline
        status["output"] = {
            "driver": output.driver.name,
            "ok": bool(output.ok),
            "errors": output.errors,
            "holds": output.guard.holds if output.guard is not None else 0,
        }
        return status

    def _next_counter(self) -> int:
        counter = crypto.next_counter(self._last)
        if counter >= self._reserved:
            self._reserved = counter + self.RESERVE
            try:
                self._db.kv_set("status_counter", str(self._reserved))
            except Exception as e:  # noqa: BLE001
                log.debug("cannot store the status counter: %s", e)
        self._last = counter
        return counter

    def publish(self, stopping: bool = False) -> bool:
        """Publish the status now. `stopping` marks the last one of a clean
        shutdown, so the console need not wait to call the Pi offline."""
        if not self._link.connected:
            return False
        cfg = self._controller.cfg
        topic = cfg.topics.status
        status = self.snapshot()
        if stopping:
            status["stopping"] = True
        envelope = crypto.seal(topic, status, cfg.payload_key, cfg.key_id,
                               self._next_counter())
        return self._link.publish(topic, envelope, retain=True, qos=0)
