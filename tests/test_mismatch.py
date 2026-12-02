"""The console and the Pi, each the real thing, joined by a pretend broker:
what does each side say when the two do not match? (V30)"""

import contextlib
import logging
import re
from types import SimpleNamespace

import pytest

from conftest import console_config
from console.app import create_app, pi_summary, pi_view
from console.db import ConsoleDB
from console.publisher import Publisher
from kubusd.config import Config
from kubusd.controller import Controller
from kubusd.db import DB
from kubusd.engine import Engine
from kubusd.mqtt import MqttLink, StatusReporter
from kubusd.output import NullDriver, Output
from kubusd.scheduler import SignControl
from shared import crypto

KEY = crypto.new_key()
RELEASE = "v26.11_0.0-beta1"


@contextlib.contextmanager
def speaking(version):
    """Run as a release whose envelopes carry this format version."""
    before = crypto.ENVELOPE_VERSION
    crypto.ENVELOPE_VERSION = version
    try:
        yield
    finally:
        crypto.ENVELOPE_VERSION = before


def notes(strip):
    """The notes of a status strip, without the part that follows the clock."""
    return [re.sub(r"\(\d+ s ago\)", "(just now)", note) for note in strip["notes"]]


class Sent:
    def wait_for_publish(self, timeout=None):
        pass

    def is_published(self):
        return True


class Client:
    """paho's client, as far as both services use it."""

    def __init__(self, broker, speaks):
        self.broker, self.speaks, self.topics = broker, speaks, set()
        self.on_connect = self.on_disconnect = self.on_message = None
        self.on_connect_fail = None

    def username_pw_set(self, *args, **kwargs):
        pass

    reconnect_delay_set = connect_async = username_pw_set

    def loop_start(self):
        pass

    loop_stop = disconnect = loop_start

    def subscribe(self, topic, qos=0):
        self.topics.add(topic)
        if topic in self.broker.retained:
            self.deliver(topic, self.broker.retained[topic], True)

    def publish(self, topic, payload, qos=0, retain=False):
        if retain:
            self.broker.retained[topic] = payload
        for other in self.broker.clients:
            if other is not self and topic in other.topics:
                other.deliver(topic, payload, False)
        return Sent()

    def deliver(self, topic, payload, retained):
        with speaking(self.speaks):
            self.on_message(self, None, SimpleNamespace(
                topic=topic, payload=payload, retain=retained))


class Broker:
    def __init__(self):
        self.clients, self.retained = [], {}

    def factory(self, speaks):
        def new_client(client_id, clean_session=True):
            self.clients.append(Client(self, speaks))
            return self.clients[-1]
        return new_client


@pytest.fixture()
def pair(tmp_path):
    """build(...) -> a console and a Pi on one broker, both connected."""
    opened = []

    def build(pi_speaks=2, pi_release=RELEASE, **pi_env):
        broker = Broker()
        prefix = {"MQTT_TOPIC_PREFIX": "lf/test"}

        cfg = console_config(tmp_path, PAYLOAD_KEY=KEY, **prefix)
        console_db = ConsoleDB(cfg.sqlite_path, iterations=cfg.password_iterations)
        publisher = Publisher(cfg, console_db, client_factory=broker.factory(2))
        publisher.start()
        app = create_app(cfg, db=console_db, publisher=publisher)
        app.extensions["lichtfabriek"].version = RELEASE

        pi_env = {"PAYLOAD_KEY": KEY, "SQLITE_PATH": str(tmp_path / "kubusd.db"),
                  **prefix, **pi_env}
        pi_cfg = Config.from_env(None, environ=pi_env)
        pi_cfg.validate()
        pi_db = DB(pi_cfg.sqlite_path)
        controller = Controller(pi_cfg, pi_db, Engine(), SignControl(pi_cfg.tzinfo),
                                version=pi_release)
        controller.restore()
        link = MqttLink(pi_cfg, controller.handle, client_factory=broker.factory(pi_speaks))
        link.start()
        output = Output(NullDriver())
        output.show([[0, 0, 0]] * 3, [False] * 5)
        reporter = StatusReporter(link, controller, output, pi_db, 30)
        opened.extend([console_db, pi_db])

        pi_client = broker.clients[1]
        for client in broker.clients:
            client.on_connect(client, None, {}, 0)

        def report():
            """The Pi's heartbeat."""
            with speaking(pi_client.speaks):
                assert reporter.publish()

        def reinstall_pi(speaks):
            """Another release on the Pi: it now speaks this format."""
            pi_client.speaks = speaks

        def strip():
            """The console's status strip."""
            with app.test_request_context():
                return pi_view(pi_summary(app.extensions["lichtfabriek"]))

        return SimpleNamespace(publisher=publisher, controller=controller, pi_db=pi_db,
                               pattern_topic=pi_cfg.topics.pattern_set,
                               report=report, strip=strip, reinstall_pi=reinstall_pi)

    yield build
    for db in opened:
        db.close()


def test_a_matching_pair_has_nothing_to_explain(pair):
    both = pair()
    counter = both.publisher.publish_default()
    assert both.pi_db.get_counters() == {both.pattern_topic: counter}, "the Pi took it"
    both.report()
    assert both.strip() == {
        "level": "ok", "notes": [],
        "headline": f"Pi online · {RELEASE} · showing: the default show · sign on"}


def test_a_pi_on_another_message_format(pair, caplog):
    """One side upgraded across a format change. Nothing is applied, and
    both ends say why: the Pi in its log, the console on the page."""
    both = pair(pi_speaks=3)
    with caplog.at_level(logging.WARNING, logger="kubusd"):
        both.publisher.publish_default()
    assert both.pi_db.get_counters() == {} and both.controller.forged == 1
    assert [r.getMessage() for r in caplog.records] == [
        "lf/test/pattern/set: envelope version 2, this is version 3: "
        "the sender runs another release"]
    both.report()
    strip = both.strip()
    assert (strip["level"], strip["headline"]) == ("warn", "No status from the Pi yet.")
    assert notes(strip) == [
        "The last message on the Pi's status topic (just now) is in message format 3; "
        "this console uses format 2. The Pi and the console probably run different "
        "releases: install the same release on both."]


def test_a_pi_with_another_key(pair):
    both = pair(PAYLOAD_KEY=crypto.new_key())
    both.publisher.publish_default()
    assert both.pi_db.get_counters() == {} and both.controller.forged == 1
    both.report()
    strip = both.strip()
    assert strip["headline"] == "No status from the Pi yet."
    assert notes(strip) == [
        "The last message on the Pi's status topic (just now) cannot be opened with this "
        "console's key. If it is from the Pi, PAYLOAD_KEY differs: it must be the same "
        "on both sides."]


def test_a_pi_with_another_key_id(pair):
    both = pair(KEY_ID="shed")
    both.publisher.publish_default()
    assert both.pi_db.get_counters() == {}
    both.report()
    assert notes(both.strip()) == [
        "The last message on the Pi's status topic (just now) uses key id shed; this "
        "console uses k1. If it is from the Pi, KEY_ID differs: it must be the same on "
        "both sides, with the same PAYLOAD_KEY."]


def test_a_pi_on_another_release_that_still_understands_the_console(pair):
    both = pair(pi_release="v26.11_0.0-beta2")
    counter = both.publisher.publish_default()
    assert both.pi_db.get_counters() == {both.pattern_topic: counter}
    both.report()
    strip = both.strip()
    assert strip["level"] == "warn" and strip["headline"].startswith("Pi online")
    assert strip["notes"] == [
        f"The Pi runs v26.11_0.0-beta2, this console {RELEASE}. "
        "Keep both on the same release."]


def test_the_hint_goes_once_the_pi_is_brought_in_line(pair):
    both = pair(pi_speaks=3)
    both.report()
    assert "message format 3" in both.strip()["notes"][0]
    both.reinstall_pi(speaks=2)
    counter = both.publisher.publish_default()
    assert both.pi_db.get_counters() == {both.pattern_topic: counter}
    both.report()
    assert both.strip() == {
        "level": "ok", "notes": [],
        "headline": f"Pi online · {RELEASE} · showing: the default show · sign on"}
