"""Tests for the kubusd command line and render loop (V4, V12, V17)."""

import os
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from kubusd import __main__ as cli
from kubusd.db import DB
from shared import crypto

REPO = Path(__file__).resolve().parent.parent
KEY = crypto.new_key()


class FakeNotifier:
    def __init__(self, watchdog_interval=None):
        self.watchdog_interval = watchdog_interval
        self.events = []

    def ready(self, status=""):
        self.events.append("ready")

    def watchdog(self):
        self.events.append("watchdog")

    def stopping(self):
        self.events.append("stopping")


class FakeEngine:
    def __init__(self, delay=0.0):
        self.delay = delay

    def render(self, now):
        time.sleep(self.delay)
        return [[0.0, 0.0, 0.0]] * 3


class FakeSign:
    def frame(self, now):
        return [False] * 5


class FakeOutput:
    def __init__(self, fail_first=0):
        self.frames = 0
        self.fail_first = fail_first

    def show(self, colors, sign, now):
        self.frames += 1
        if self.frames <= self.fail_first:
            raise RuntimeError("driver bug")
        return True


def run_loop(seconds, fps=50, engine=None, output=None, notifier=None):
    output = output or FakeOutput()
    notifier = notifier or FakeNotifier()
    stop = threading.Event()
    threading.Timer(seconds, stop.set).start()
    started = time.monotonic()
    cli.render_loop(engine or FakeEngine(), FakeSign(), output, fps, stop, notifier)
    return output, notifier, time.monotonic() - started


def test_render_loop_keeps_the_frame_rate_and_stops_promptly():
    output, _, elapsed = run_loop(0.6, fps=50)
    assert 20 <= output.frames <= 32, f"{output.frames} frames in 0.6 s at 50 fps"
    assert elapsed < 0.8


def test_ready_once_and_watchdog_throttled():
    """The unit is Type=notify: without READY=1 systemd kills the service
    after its start timeout, which is exactly what used to happen. And the
    watchdog is fed a few times per timeout, not once per frame."""
    output, notifier, _ = run_loop(0.65, fps=50, notifier=FakeNotifier(0.2))
    assert notifier.events[0] == "ready"
    assert notifier.events.count("ready") == 1
    assert 3 <= notifier.events.count("watchdog") <= 5
    assert output.frames > 20


def test_no_watchdog_pings_without_a_watchdog():
    _, notifier, _ = run_loop(0.2, notifier=FakeNotifier(None))
    assert notifier.events == ["ready"]


def test_a_failing_frame_does_not_end_the_loop_or_feed_the_watchdog():
    output, notifier, _ = run_loop(0.3, output=FakeOutput(fail_first=5),
                                   notifier=FakeNotifier(0.01))
    assert output.frames > 8, "the loop went on"
    assert notifier.events[0] == "ready"

    always = FakeOutput(fail_first=10**9)
    _, notifier, _ = run_loop(0.2, output=always, notifier=FakeNotifier(0.01))
    assert notifier.events == [], "a loop that renders nothing is not healthy"


def test_slow_frames_are_dropped_not_queued():
    output, _, elapsed = run_loop(0.5, fps=50, engine=FakeEngine(delay=0.05))
    assert 6 <= output.frames <= 11
    assert elapsed < 0.75


# ---- command line ----

def write_env(tmp_path, **values):
    values.setdefault("PAYLOAD_KEY", KEY)
    values.setdefault("OUTPUT_DRIVER", "null")
    path = tmp_path / "kubusd.env"
    path.write_text("".join(f"{k}={v}\n" for k, v in values.items()))
    return str(path)


def test_keygen_prints_a_usable_key(capsys):
    assert cli.main(["keygen"]) == 0
    key = capsys.readouterr().out.strip()
    crypto.check_key(key)
    cli.main(["keygen"])
    assert capsys.readouterr().out.strip() != key


@pytest.mark.parametrize("values, message", [
    ({"PAYLOAD_KEY": ""}, "PAYLOAD_KEY is required"),
    ({"PAYLOAD_KEY": "short"}, "too weak"),
    ({"MQTT_PORT": "mqtt"}, "MQTT_PORT"),
    ({"OUTPUT_DRIVER": "leds"}, "OUTPUT_DRIVER"),
])
def test_config_errors_exit_with_the_no_restart_status(tmp_path, capsys, values, message):
    code = cli.main(["run", "--config", write_env(tmp_path, **values)])
    assert code == cli.EXIT_CONFIG == 2
    err = capsys.readouterr().err
    assert "configuration error" in err and message in err


def test_missing_config_file_is_a_config_error(tmp_path, capsys):
    assert cli.main(["run", "--config", str(tmp_path / "typo.env")]) == cli.EXIT_CONFIG
    assert "not found" in capsys.readouterr().err


def test_smoke_drives_every_output(tmp_path, caplog):
    import logging

    with caplog.at_level(logging.INFO):
        assert cli.main(["smoke", "--hold", "0", "--config", write_env(tmp_path)]) == 0
    text = caplog.text
    assert "cube 0 red" in text and "cube 2 blue" in text and "sign output 4" in text
    assert "9 PWM channels and 5 sign outputs" in text


def test_smoke_fails_when_the_hardware_is_not_there(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "pigpio", None)
    env = write_env(tmp_path, OUTPUT_DRIVER="pigpio")
    assert cli.main(["smoke", "--hold", "0", "--config", env]) == 1


def test_reset_counters(tmp_path, capsys):
    env = write_env(tmp_path)
    db = DB(str(tmp_path / "data" / "kubusd.db"))
    db.set_counter("lichtfabriek/pattern/set", 99)
    db.close()
    assert cli.main(["reset-counters", "--config", env]) == 0
    assert "forgot 1 replay counter" in capsys.readouterr().out
    assert DB(str(tmp_path / "data" / "kubusd.db")).get_counters() == {}


def test_module_runs_as_a_script():
    res = subprocess.run([sys.executable, "-m", "kubusd", "keygen"], cwd=REPO,
                         capture_output=True, text=True, timeout=60)
    assert res.returncode == 0 and len(res.stdout.strip()) == 44


# ---- the daemon under a stand-in for systemd ----

def collect(sock, seconds):
    messages = []
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        sock.settimeout(max(0.01, deadline - time.monotonic()))
        try:
            messages.append(sock.recv(256).decode())
        except socket.timeout:
            break
    return messages


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="needs AF_UNIX datagrams")
def test_daemon_reports_ready_feeds_the_watchdog_and_stops_cleanly(tmp_path):
    """`kubusd run` as systemd starts it (Type=notify, WatchdogSec), with an
    unreachable broker and no hardware: it must come up, say READY=1, keep
    feeding the watchdog, and exit 0 on SIGTERM after STOPPING=1."""
    sock_path = str(tmp_path / "notify.sock")
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    sock.bind(sock_path)
    env_file = write_env(tmp_path, MQTT_BROKER="127.0.0.1", MQTT_PORT="1")
    env = dict(os.environ, NOTIFY_SOCKET=sock_path, WATCHDOG_USEC="900000",
               PYTHONUNBUFFERED="1")
    proc = subprocess.Popen([sys.executable, "-m", "kubusd", "run", "--config", env_file],
                            cwd=REPO, env=env, stderr=subprocess.PIPE, text=True)
    try:
        sock.settimeout(30)
        first = sock.recv(256).decode()
        assert first.startswith("READY=1"), first
        pings = collect(sock, 1.5)
        assert 3 <= pings.count("WATCHDOG=1") <= 8, pings   # every 0.3 s, not per frame
        proc.send_signal(signal.SIGTERM)
        assert proc.wait(timeout=15) == 0
        assert "STOPPING=1" in collect(sock, 0.5)
    finally:
        if proc.poll() is None:
            proc.kill()
        stderr = proc.stderr.read()
        proc.stderr.close()
        sock.close()
    assert "Traceback" not in stderr, stderr
    assert "kubusd stopped" in stderr
    assert (tmp_path / "data" / "kubusd.db").exists()
