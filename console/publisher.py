"""console MQTT publisher.

Seals messages for the Pi (V9, V13) and publishes them QoS 1; pattern and
schedule are retained, so a Pi that comes back later still gets the current
one (V15). A publish either reaches the broker now or fails now:

- no connection: `NotConnected`, nothing is queued. A queued message would be
  delivered by paho on some later reconnect, long after the user was told it
  failed, and could overwrite a newer retained pattern.
- no acknowledgement in time: the client is replaced, which drops whatever
  is still in flight, and `Unconfirmed` is raised.

It also listens on the Pi's status topic, so the console can show what the
cubes are really doing, and when a status cannot be read, why: a Pi on
another release, or one with another key.
"""

from __future__ import annotations

import logging
import threading
import time

from shared import crypto, schema
from shared.mqttutil import disconnect_reason, new_client, succeeded

log = logging.getLogger("console.publisher")


class PublishError(Exception):
    """The message did not (verifiably) reach the broker."""


class NotConnected(PublishError):
    pass


class Unconfirmed(PublishError):
    pass


class TooLarge(ValueError):
    """The sealed message exceeds what the Pi accepts (V14)."""


class Publisher:
    def __init__(self, cfg, db, client_factory=new_client):
        self.cfg = cfg
        self.db = db
        self.topics = cfg.topics
        self.connected = False
        self._client_factory = client_factory
        self._client = None
        self._lock = threading.Lock()          # one publish at a time, in order
        self._status: dict | None = None
        self._status_counter = -1
        self._unreadable: dict | None = None

    # ---- connection ----

    def start(self) -> None:
        """Connect in the background; paho keeps retrying if the broker is
        down, so the console starts either way."""
        client = self._client_factory(self.cfg.client_id, clean_session=True)
        if self.cfg.mqtt_username:
            client.username_pw_set(self.cfg.mqtt_username, self.cfg.mqtt_password)
        client.on_connect = self._handle_connect
        client.on_disconnect = self._handle_disconnect
        client.on_message = self._handle_message
        client.reconnect_delay_set(min_delay=1, max_delay=30)
        self._client = client
        client.connect_async(self.cfg.mqtt_broker, self.cfg.mqtt_port, keepalive=60)
        client.loop_start()

    def _handle_connect(self, client, userdata, flags, reason, *_):
        try:
            if not succeeded(reason):
                log.warning("broker refused the connection: %s", reason)
                return
            client.subscribe(self.topics.status, qos=0)
            self.connected = True
            log.info("connected to %s:%s", self.cfg.mqtt_broker, self.cfg.mqtt_port)
        except Exception:  # noqa: BLE001 - never raise into paho's thread
            log.exception("error in the connect handler")

    def _handle_disconnect(self, client, userdata, *args):
        if client is not self._client:
            return  # a client we replaced
        self.connected = False
        try:
            if not succeeded(disconnect_reason(args)):
                log.warning("connection to the broker lost")
        except Exception:  # noqa: BLE001
            pass

    def _handle_message(self, client, userdata, message):
        try:
            if message.topic != self.topics.status:
                return
            payload = bytes(message.payload)
            if len(payload) > schema.MAX_MESSAGE_BYTES:
                return
            auth = crypto.open_envelope(message.topic, payload, self.cfg.keys,
                                        last_counter=self._status_counter)
            self._status_counter = auth.counter
            self._status = {"status": auth.message, "received": time.time(),
                            "retained": bool(message.retain)}
            self._unreadable = None
        except crypto.Replay as e:
            # authentic, only not new (the retained status coming round
            # again): what is on the topic can be read after all
            self._unreadable = None
            log.debug("status message ignored: %s", e)
        except crypto.Reject as e:
            self._note_unreadable(e)
            log.debug("status message ignored: %s", e)
        except Exception:  # noqa: BLE001
            log.exception("error in the status handler")

    def _note_unreadable(self, reason: crypto.Reject) -> None:
        """Keep why a status message could not be read, when the reason is
        one a Pi that does not match this console would give."""
        if isinstance(reason, crypto.OtherFormat):
            found = {"kind": "format", "theirs": reason.version,
                     "ours": crypto.ENVELOPE_VERSION}
        elif isinstance(reason, crypto.UnknownKey):
            theirs = reason.key_id
            try:
                crypto.check_key_id(theirs)
            except ValueError:
                theirs = None  # not a key id anyone configured: do not show it
            found = {"kind": "key", "theirs": theirs, "ours": self.cfg.key_id}
        elif isinstance(reason, crypto.NotAuthentic):
            found = {"kind": "key", "theirs": None, "ours": self.cfg.key_id}
        else:
            return  # not an envelope at all: says nothing about the Pi
        found["received"] = time.time()
        self._unreadable = found

    def _replace_client(self) -> None:
        old = self._client
        self.connected = False
        for step in (old.disconnect, old.loop_stop):
            try:
                step()
            except Exception:  # noqa: BLE001
                pass
        self.start()

    def close(self) -> None:
        if self._client is None:
            return
        for step in (self._client.disconnect, self._client.loop_stop):
            try:
                step()
            except Exception:  # noqa: BLE001
                pass
        self.connected = False

    # ---- publishing ----

    def check_size(self, topic: str, message: dict) -> None:
        """Raise TooLarge if the sealed message would be dropped by the Pi."""
        size = len(crypto.seal(topic, message, self.cfg.payload_key,
                               self.cfg.key_id, 0))
        if size > schema.MAX_MESSAGE_BYTES:
            raise TooLarge(size)

    def publish(self, topic: str, message: dict, retain: bool) -> int:
        """Seal and publish; returns the counter used. Raises TooLarge or a
        PublishError."""
        self.check_size(topic, message)
        with self._lock:
            if self._client is None or not self.connected:
                raise NotConnected("no connection to the MQTT broker")
            counter = self.db.next_counter()
            envelope = crypto.seal(topic, message, self.cfg.payload_key,
                                   self.cfg.key_id, counter)
            try:
                info = self._client.publish(topic, envelope, qos=1, retain=retain)
                info.wait_for_publish(timeout=self.cfg.publish_timeout)
                confirmed = info.is_published()
            except (RuntimeError, ValueError, OSError) as e:
                self._replace_client()
                raise Unconfirmed(str(e)) from None
            if not confirmed:
                self._replace_client()
                raise Unconfirmed("the broker did not confirm in time")
            return counter

    def publish_pattern(self, pattern: dict) -> int:
        return self.publish(self.topics.pattern_set, pattern, retain=True)

    def publish_default(self) -> int:
        """Revoke: back to the Pi's built-in default show (V15)."""
        return self.publish(self.topics.pattern_set, {"default": True}, retain=True)

    def publish_sign_set(self, on: bool) -> int:
        # a momentary command, not state: an override that reached the Pi
        # hours late would be wrong, so it is not retained
        return self.publish(self.topics.sign_set, {"on": on}, retain=False)

    def publish_sign_schedule(self, schedule: dict) -> int:
        return self.publish(self.topics.sign_schedule, {"schedule": schedule},
                            retain=True)

    # ---- Pi status ----

    def pi_status(self) -> dict | None:
        """The latest authentic status from the Pi:
        `{"status": {...}, "received": <time>, "retained": <bool>}`."""
        return self._status

    def pi_unreadable(self) -> dict | None:
        """Why the last message on the status topic could not be read, when
        nothing readable has come since:
        `{"kind": "format" | "key", "theirs": ..., "ours": ..., "received": <time>}`.
        A hint only: it rests on bytes anyone on the broker could have sent."""
        return self._unreadable
