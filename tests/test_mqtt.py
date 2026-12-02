"""Tests for the kubusd MQTT transport and the status heartbeat (V3, V17)."""

import json
import time
import warnings

import pytest

from kubusd.config import Config
from kubusd.db import DB
from kubusd.mqtt import MqttLink, StatusReporter
from kubusd.output import NullDriver, Output
from shared import crypto, mqttutil

KEY = crypto.new_key()


def config(**env):
    env.setdefault("PAYLOAD_KEY", KEY)
    cfg = Config.from_env(None, environ=env)
    cfg.validate()
    return cfg


class FakeClient:
    """Just enough of paho's client to drive MqttLink."""

    def __init__(self, client_id, clean_session=True):
        self.client_id = client_id
        self.clean_session = clean_session
        self.calls = []
        self.subscriptions = []
        self.published = []
        self.on_connect = self.on_disconnect = self.on_message = None
        self.on_connect_fail = None

    def username_pw_set(self, username, password=None):
        self.calls.append(("auth", username, password))

    def reconnect_delay_set(self, min_delay=1, max_delay=120):
        self.calls.append(("backoff", min_delay, max_delay))

    def connect_async(self, host, port, keepalive=60):
        self.calls.append(("connect_async", host, port, keepalive))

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


class Message:
    def __init__(self, topic, payload, retain=False):
        self.topic, self.payload, self.retain = topic, payload, retain


class ReasonCode:
    """Like paho 2.x's ReasonCode."""

    def __init__(self, value):
        self.value = value
        self.is_failure = value >= 0x80

    def __str__(self):
        return "Success" if not self.is_failure else "Not authorized"


def link_with_fake(cfg=None, handler=None):
    clients = []

    def factory(client_id, clean_session=True):
        clients.append(FakeClient(client_id, clean_session))
        return clients[-1]

    received = []
    link = MqttLink(cfg or config(), handler or (lambda *a: received.append(a)),
                    client_factory=factory)
    link.start()
    return link, clients[0], received


def test_start_connects_in_the_background_with_a_clean_session():
    cfg = config(MQTT_BROKER="broker.example", MQTT_PORT="1884",
                 MQTT_USERNAME="pi", MQTT_PASSWORD="secret")
    link, client, _ = link_with_fake(cfg)
    assert client.client_id == cfg.client_id and client.clean_session is True
    assert ("auth", "pi", "secret") in client.calls
    assert ("connect_async", "broker.example", 1884, 60) in client.calls
    assert client.calls[-1] == ("loop_start",)
    assert not link.connected, "connecting never blocks the lights"


def test_no_credentials_no_auth_call():
    _, client, _ = link_with_fake()
    assert not [c for c in client.calls if c[0] == "auth"]


@pytest.mark.parametrize("connect_args, disconnect_args", [
    (({}, 0), (0,)),                                             # paho 1.x
    ((object(), ReasonCode(0), None), (object(), ReasonCode(0), None)),  # paho 2.x
])
def test_connect_subscribes_and_disconnect_is_noticed(connect_args, disconnect_args):
    cfg = config(MQTT_TOPIC_PREFIX="lf/site")
    link, client, _ = link_with_fake(cfg)
    connected = []
    link.on_connected = lambda: connected.append(True)
    client.on_connect(client, None, *connect_args)
    assert link.connected and connected == [True]
    assert client.subscriptions == [("lf/site/pattern/set", 1), ("lf/site/sign/set", 1),
                                    ("lf/site/sign/schedule", 1)]
    client.on_disconnect(client, None, *disconnect_args)
    assert not link.connected
    # paho reconnects on its own; the subscriptions are made again
    client.on_connect(client, None, *connect_args)
    assert link.connected and len(client.subscriptions) == 6


@pytest.mark.parametrize("connect_args", [({}, 5), (object(), ReasonCode(0x87), None)])
def test_refused_connection_is_not_connected(connect_args):
    link, client, _ = link_with_fake()
    client.on_connect(client, None, *connect_args)
    assert not link.connected and client.subscriptions == []


def test_messages_reach_the_handler_with_the_retained_flag():
    link, client, received = link_with_fake()
    client.on_message(client, None, Message("t/a", bytearray(b"abc"), retain=1))
    client.on_message(client, None, Message("t/b", b"def"))
    assert received == [("t/a", b"abc", True), ("t/b", b"def", False)]
    assert type(received[0][1]) is bytes


def test_callbacks_never_raise_into_pahos_thread():
    def bad_handler(*args):
        raise RuntimeError("bug")

    link, client, _ = link_with_fake(handler=bad_handler)
    link.on_connected = bad_handler
    client.on_message(client, None, Message("t", b"x"))
    client.on_connect(client, None, {}, 0)
    client.on_disconnect(client, None)              # unexpected arguments
    client.on_connect_fail(client, None)


def test_publish_only_while_connected_and_stop_is_clean():
    link, client, _ = link_with_fake()
    assert link.publish("t", b"x") is False and client.published == []
    client.on_connect(client, None, {}, 0)
    assert link.publish("t", b"x", retain=True, qos=1) is True
    assert client.published == [("t", b"x", 1, True)]
    link.stop()
    assert client.calls[-2:] == [("disconnect",), ("loop_stop",)]
    assert not link.connected
    MqttLink(config(), lambda *a: None).stop()      # stopping before starting is fine


def test_real_paho_client_is_built_without_deprecation_warnings():
    with warnings.catch_warnings():
        warnings.simplefilter("error", DeprecationWarning)
        client = mqttutil.new_client("lichtfabriek-test", clean_session=True)
    assert hasattr(client, "connect_async") and hasattr(client, "on_connect_fail")


def test_reason_helpers():
    assert mqttutil.succeeded(0) and not mqttutil.succeeded(5)
    assert mqttutil.succeeded(ReasonCode(0)) and not mqttutil.succeeded(ReasonCode(0x80))
    assert mqttutil.disconnect_reason((7,)) == 7
    reason = ReasonCode(0)
    assert mqttutil.disconnect_reason((object(), reason, None)) is reason


def test_derived_client_ids():
    a = mqttutil.derived_client_id("kubusd", KEY, "site-a")
    assert a == mqttutil.derived_client_id("kubusd", KEY, "site-a")
    assert a != mqttutil.derived_client_id("kubusd", KEY, "site-b")
    assert a != mqttutil.derived_client_id("kubusd", crypto.new_key(), "site-a")
    assert a.startswith("kubusd-") and len(a) == 17


# ---- status heartbeat ----

class StubController:
    def __init__(self, cfg):
        self.cfg = cfg
        self.calls = 0

    def status(self):
        self.calls += 1
        return {"v": "vtest", "pattern": None, "n": self.calls}


def reporter_rig(tmp_path, interval=30, connected=True):
    cfg = config(SQLITE_PATH=str(tmp_path / "k.db"))
    link, client, _ = link_with_fake(cfg)
    if connected:
        client.on_connect(client, None, {}, 0)
    db = DB(cfg.sqlite_path)
    output = Output(NullDriver())
    output.show([[0, 0, 0]] * 3, [False] * 5)
    reporter = StatusReporter(link, StubController(cfg), output, db, interval)
    return reporter, client, cfg, db


def open_status(cfg, payload, last=-1):
    return crypto.open_envelope(cfg.topics.status, payload, cfg.keys, last_counter=last)


def test_status_is_sealed_retained_and_complete(tmp_path):
    reporter, client, cfg, _ = reporter_rig(tmp_path)
    assert reporter.publish() is True
    topic, payload, qos, retain = client.published[0]
    assert topic == cfg.topics.status and retain is True and qos == 0
    assert b"vtest" not in payload, "sealed, not readable on the broker"
    status = open_status(cfg, payload).message
    assert status["v"] == "vtest"
    assert status["output"] == {"driver": "null", "ok": True, "errors": 0, "holds": 0}
    assert status["every"] == 30 and "stopping" not in status
    with pytest.raises(crypto.Reject):               # bound to the status topic
        crypto.open_envelope(cfg.topics.pattern_set, payload, cfg.keys)
    reporter.publish(stopping=True)
    assert open_status(cfg, client.published[1][1]).message["stopping"] is True


def test_status_is_not_published_or_queued_while_disconnected(tmp_path):
    reporter, client, _, _ = reporter_rig(tmp_path, connected=False)
    assert reporter.publish() is False and client.published == []


def test_status_counters_rise_across_restarts_even_with_a_wrong_clock(tmp_path, monkeypatch):
    """The console drops a status that is not newer than the last. A Pi has
    no RTC: after a reboot its clock may be behind until the first sync."""
    reporter, client, cfg, db = reporter_rig(tmp_path)
    for _ in range(3):
        reporter.publish()
    counters = [open_status(cfg, p).counter for _, p, _, _ in client.published]
    assert counters == sorted(set(counters)), "strictly rising"
    assert abs(counters[0] / crypto.TICKS_PER_SECOND - time.time()) < 5, "normally the clock"
    writes = []
    monkeypatch.setattr(db, "kv_set", lambda k, v: writes.append((k, v)))
    for _ in range(20):
        reporter.publish()
    assert writes == [], "no database write per heartbeat (SD card)"
    monkeypatch.undo()
    db.close()

    monkeypatch.setattr(time, "time", lambda: 1_000_000.0)   # reboot, clock in 1970
    reporter, client, cfg, db = reporter_rig(tmp_path)
    reporter.publish()
    reporter.publish()
    after = [open_status(cfg, p).counter for _, p, _, _ in client.published]
    assert after[0] > counters[-1] and after[1] > after[0]


def test_reporter_thread_publishes_on_request_but_not_too_often(tmp_path, monkeypatch):
    monkeypatch.setattr(StatusReporter, "MIN_GAP", 0.15)
    reporter, client, _, _ = reporter_rig(tmp_path, interval=3600)
    reporter.start()
    try:
        started = time.monotonic()
        for _ in range(50):                    # a burst of changes
            reporter.request()
        deadline = time.monotonic() + 2
        while len(client.published) < 2 and time.monotonic() < deadline:
            time.sleep(0.01)
            reporter.request()
        elapsed = time.monotonic() - started
        assert len(client.published) >= 2
        assert elapsed >= 0.15, "two publishes are at least MIN_GAP apart"
    finally:
        reporter.stop()
        reporter.join(2)
    assert not reporter.is_alive()


def test_reporter_with_interval_zero_stays_silent(tmp_path):
    reporter, client, _, _ = reporter_rig(tmp_path, interval=0)
    reporter.start()
    reporter.request()
    reporter.join(2)
    assert not reporter.is_alive() and client.published == []


def test_status_snapshot_reports_output_trouble(tmp_path):
    reporter, _, _, _ = reporter_rig(tmp_path)

    class Dead(NullDriver):
        name = "pigpio"

        def open(self):
            raise ConnectionError("pigpiod is not reachable")

    dead = Output(Dead())
    dead.show([[0, 0, 0]] * 3, [False] * 5)
    reporter._output = dead
    assert reporter.snapshot()["output"] == {
        "driver": "pigpio", "ok": False, "errors": 1, "holds": 0}
    json.dumps(reporter.snapshot())
