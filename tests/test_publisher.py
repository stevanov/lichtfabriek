"""Tests for the console's MQTT publisher (V9, V13, V14, V15)."""

import time

import pytest

from conftest import console_config
from console.db import ConsoleDB
from console.publisher import NotConnected, Publisher, TooLarge, Unconfirmed
from shared import crypto, schema


class Info:
    def __init__(self, published=True, error=None):
        self.published = published
        self.error = error
        self.waited = None

    def wait_for_publish(self, timeout=None):
        self.waited = timeout
        if self.error:
            raise self.error

    def is_published(self):
        return self.published


class FakePaho:
    def __init__(self, client_id, clean_session=True):
        self.client_id, self.clean_session = client_id, clean_session
        self.calls, self.subscriptions, self.published = [], [], []
        self.next_info = Info()
        self.on_connect = self.on_disconnect = self.on_message = None

    def username_pw_set(self, username, password=None):
        self.calls.append(("auth", username, password))

    def reconnect_delay_set(self, min_delay=1, max_delay=120):
        pass

    def connect_async(self, host, port, keepalive=60):
        self.calls.append(("connect_async", host, port))

    def loop_start(self):
        self.calls.append(("loop_start",))

    def loop_stop(self):
        self.calls.append(("loop_stop",))

    def disconnect(self):
        self.calls.append(("disconnect",))

    def subscribe(self, topic, qos=0):
        self.subscriptions.append((topic, qos))

    def publish(self, topic, payload, qos=0, retain=False):
        self.published.append((topic, payload, qos, retain))
        return self.next_info


class Message:
    def __init__(self, topic, payload, retain=False):
        self.topic, self.payload, self.retain = topic, payload, retain


@pytest.fixture()
def rig(tmp_path):
    cfg = console_config(tmp_path, MQTT_BROKER="broker.example", MQTT_USERNAME="console",
                         MQTT_PASSWORD="secret", MQTT_TOPIC_PREFIX="lf/site")
    db = ConsoleDB(cfg.sqlite_path, iterations=1000)
    clients = []

    def factory(client_id, clean_session=True):
        clients.append(FakePaho(client_id, clean_session))
        return clients[-1]

    publisher = Publisher(cfg, db, client_factory=factory)
    publisher.start()

    class Rig:
        pass

    r = Rig()
    r.cfg, r.db, r.publisher, r.clients, r.tmp_path = cfg, db, publisher, clients, tmp_path
    r.connect = lambda: clients[-1].on_connect(clients[-1], None, {}, 0)
    yield r
    db.close()


PATTERN = {"pattern_id": "p1", "pattern_hash": "h1",
           "steps": schema.canonical_steps(
               [{"duration_s": 2, "cubes": {"0": {"primitive": "fire", "params": {}}}}])}


def opened(rig, payload, topic):
    return crypto.open_envelope(topic, payload, rig.cfg.keys)


def test_start_connects_in_the_background(rig):
    client = rig.clients[0]
    assert client.client_id.startswith("lichtfabriek-console-") and client.clean_session
    assert ("auth", "console", "secret") in client.calls
    assert ("connect_async", "broker.example", 1883) in client.calls
    assert client.calls[-1] == ("loop_start",)
    assert not rig.publisher.connected
    rig.connect()
    assert rig.publisher.connected
    assert client.subscriptions == [("lf/site/status", 0)]
    client.on_disconnect(client, None, 1)
    assert not rig.publisher.connected


def test_each_console_process_gets_its_own_client_id(rig):
    """Two consoles with one fixed id on a public broker evict each other."""
    assert rig.cfg.client_id != rig.cfg.client_id
    fixed = console_config(rig.tmp_path, MQTT_CLIENT_ID="my-console")
    assert fixed.client_id == "my-console"


def test_refused_connection(rig):
    client = rig.clients[0]
    client.on_connect(client, None, {}, 5)
    assert not rig.publisher.connected and client.subscriptions == []


def test_publish_seals_and_waits_for_the_broker(rig):
    rig.connect()
    counter = rig.publisher.publish_pattern(PATTERN)
    topic, payload, qos, retain = rig.clients[0].published[0]
    assert (topic, qos, retain) == ("lf/site/pattern/set", 1, True)
    auth = opened(rig, payload, topic)
    assert auth.message == PATTERN and auth.counter == counter
    assert abs(auth.issued_at - time.time()) < 5
    assert rig.clients[0].next_info.waited == rig.cfg.publish_timeout


def test_message_kinds_topics_and_retain(rig):
    rig.connect()
    counters = [rig.publisher.publish_default(),
                rig.publisher.publish_sign_set(True),
                rig.publisher.publish_sign_schedule(
                    {"enabled": True, "start": "18:00", "stop": "23:00"})]
    assert counters == sorted(set(counters)), "one rising counter for all topics"
    sent = [(t, opened(rig, p, t).message, r) for t, p, _, r in rig.clients[0].published]
    assert sent == [
        ("lf/site/pattern/set", {"default": True}, True),
        ("lf/site/sign/set", {"on": True}, False),
        ("lf/site/sign/schedule",
         {"schedule": {"enabled": True, "start": "18:00", "stop": "23:00"}}, True),
    ]
    for _, message, _ in sent[:1]:
        schema.normalize_pattern(message)


def test_no_connection_means_no_publish_and_nothing_queued(rig):
    """paho would queue the message and deliver it on some later reconnect,
    long after the user was told it failed."""
    with pytest.raises(NotConnected):
        rig.publisher.publish_pattern(PATTERN)
    assert rig.clients[0].published == []
    rig.connect()
    first = rig.publisher.publish_pattern(PATTERN)
    client = rig.clients[0]
    client.on_disconnect(client, None, 7)
    with pytest.raises(NotConnected):
        rig.publisher.publish_pattern(PATTERN)
    assert len(client.published) == 1
    rig.connect()
    assert rig.publisher.publish_pattern(PATTERN) > first


@pytest.mark.parametrize("info", [
    Info(published=False),                                  # no PUBACK in time
    Info(error=RuntimeError("Message publish failed: not connected")),
    Info(error=ValueError("Message publish failed: queue full")),
])
def test_unconfirmed_publish_drops_the_client_and_its_queue(rig, info):
    rig.connect()
    old = rig.clients[0]
    old.next_info = info
    with pytest.raises(Unconfirmed):
        rig.publisher.publish_pattern(PATTERN)
    assert old.calls[-2:] == [("disconnect",), ("loop_stop",)], "nothing is resent later"
    assert len(rig.clients) == 2 and rig.clients[1].calls[-1] == ("loop_start",)
    assert not rig.publisher.connected
    # a late callback from the dropped client must not disturb the new one
    rig.connect()
    old.on_disconnect(old, None, 7)
    assert rig.publisher.connected
    assert rig.publisher.publish_pattern(PATTERN)


def test_oversized_message_is_refused_before_anything_happens(rig):
    rig.connect()
    huge = {"pattern_id": "p", "pattern_hash": "h", "steps": [{"x": "y" * 9000}]}
    with pytest.raises(TooLarge):
        rig.publisher.publish_pattern(huge)
    with pytest.raises(TooLarge):
        rig.publisher.check_size(rig.cfg.topics.pattern_set, huge)
    assert rig.clients[0].published == []
    rig.publisher.check_size(rig.cfg.topics.pattern_set, PATTERN)
    assert isinstance(TooLarge(1), ValueError)


def test_close(rig):
    rig.connect()
    rig.publisher.close()
    assert rig.clients[0].calls[-2:] == [("disconnect",), ("loop_stop",)]
    assert not rig.publisher.connected
    Publisher(rig.cfg, rig.db).close()                      # never started: fine


# ---- status from the Pi ----

def status_message(rig, status, counter, retain=False, topic=None, key=None):
    topic = topic or rig.cfg.topics.status
    payload = crypto.seal(topic, status, key or rig.cfg.payload_key, rig.cfg.key_id, counter)
    return Message(rig.cfg.topics.status, payload, retain)


def test_status_is_authenticated_and_kept(rig):
    client = rig.clients[0]
    assert rig.publisher.pi_status() is None
    client.on_message(client, None, status_message(rig, {"v": "1", "n": 1}, 100, retain=True))
    report = rig.publisher.pi_status()
    assert report["status"] == {"v": "1", "n": 1} and report["retained"] is True
    assert abs(report["received"] - time.time()) < 5
    client.on_message(client, None, status_message(rig, {"v": "1", "n": 2}, 101))
    assert rig.publisher.pi_status()["status"]["n"] == 2
    assert rig.publisher.pi_status()["retained"] is False


def test_bad_status_messages_are_ignored_quietly(rig):
    client = rig.clients[0]
    client.on_message(client, None, status_message(rig, {"n": 5}, 100))
    bad = [
        status_message(rig, {"n": 4}, 99),                              # replayed
        status_message(rig, {"n": 6}, 200, key=crypto.new_key()),       # forged
        status_message(rig, {"n": 7}, 201, topic="lf/site/pattern/set"),  # other topic's seal
        Message(rig.cfg.topics.status, b"junk"),
        Message(rig.cfg.topics.status, b"x" * 9000),
        Message("lf/site/elsewhere", b"junk"),
    ]
    for message in bad:
        client.on_message(client, None, message)
    assert rig.publisher.pi_status()["status"] == {"n": 5}


def test_a_status_that_cannot_be_read_leaves_its_reason(rig):
    """A Pi on another release, or with another key, is not the same as no
    Pi: the console keeps why it could not read the last status."""
    client = rig.clients[0]
    topic = rig.cfg.topics.status
    assert rig.publisher.pi_unreadable() is None

    other_release = status_message(rig, {"n": 1}, 100)
    other_release.payload = bytes([3]) + other_release.payload[1:]
    client.on_message(client, None, other_release)
    found = rig.publisher.pi_unreadable()
    assert (found["kind"], found["theirs"], found["ours"]) == ("format", 3, 2)
    assert abs(found["received"] - time.time()) < 5
    assert rig.publisher.pi_status() is None

    client.on_message(client, None, status_message(rig, {"n": 1}, 100, key=crypto.new_key()))
    found = rig.publisher.pi_unreadable()
    assert (found["kind"], found["theirs"], found["ours"]) == ("key", None, "k1")

    other_id = crypto.seal(topic, {"n": 1}, rig.cfg.payload_key, "site-b", 100)
    client.on_message(client, None, Message(topic, other_id))
    found = rig.publisher.pi_unreadable()
    assert (found["kind"], found["theirs"], found["ours"]) == ("key", "site-b", "k1")

    # a key id nobody would configure is not passed on to the page
    hostile = b"<script>alert(1)</script>"
    client.on_message(client, None, Message(
        topic, bytes([2, len(hostile)]) + hostile + bytes(8 + 12 + 16)))
    found = rig.publisher.pi_unreadable()
    assert (found["kind"], found["theirs"]) == ("key", None)

    # plain junk says nothing about the Pi
    for message in (Message(topic, b"junk"), Message(topic, b"hello world " * 10),
                    Message(topic, b"x" * 9000), Message("lf/site/elsewhere", other_id)):
        client.on_message(client, None, message)
    assert rig.publisher.pi_unreadable() == found

    client.on_message(client, None, status_message(rig, {"n": 2}, 101))
    assert rig.publisher.pi_unreadable() is None, "readable again: nothing to explain"
    assert rig.publisher.pi_status()["status"] == {"n": 2}


def test_the_retained_status_coming_round_again_counts_as_readable(rig):
    """After a reconnect the broker sends the retained status once more. It
    is not news, but it does show that the topic holds something readable."""
    client = rig.clients[0]
    client.on_message(client, None, status_message(rig, {"n": 1}, 100, retain=True))
    client.on_message(client, None, status_message(rig, {"n": 9}, 200, key=crypto.new_key()))
    assert rig.publisher.pi_unreadable()["kind"] == "key"
    client.on_message(client, None, status_message(rig, {"n": 1}, 100, retain=True))
    assert rig.publisher.pi_unreadable() is None
    assert rig.publisher.pi_status()["status"] == {"n": 1}
