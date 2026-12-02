"""Tests for the LED output: gamma, guard, drivers, reconnect (V1, V4, V14, V17)."""

import io
import sys
import types

import pytest

from flashmeter import large_changes, worst_window
from kubusd import output as out
from kubusd.config import Config
from kubusd.output import (
    NullDriver, Output, Pca9685Driver, PigpioDriver, SimDriver, make_driver,
    make_output,
)
from shared import crypto

BLACK = [0.0, 0.0, 0.0]
DARK = [BLACK, BLACK, BLACK]
SIGN_OFF = [False] * 5


class Clock:
    def __init__(self):
        self.now = 50.0

    def __call__(self):
        return self.now


def make(driver=None, **kwargs):
    clock = Clock()
    driver = driver or NullDriver()
    return Output(driver, clock=clock, **kwargs), driver, clock


# ---- the Output pipeline ----

def test_gamma_is_applied_to_the_duty_cycle():
    output, driver, _ = make()
    assert output.show([[1.0, 0.5, 0.0], BLACK, [0.25, 0.25, 0.25]],
                       [True, False, False, True, False])
    assert driver.pwm == [255, round(0.5 ** 2.2 * 255), 0, 0, 0, 0,
                          round(0.25 ** 2.2 * 255)] + [round(0.25 ** 2.2 * 255)] * 2
    assert driver.sign == [True, False, False, True, False]
    linear, driver2, _ = make(gamma=1.0)
    linear.show([[0.5, 0.5, 0.5], BLACK, BLACK], SIGN_OFF)
    assert driver2.pwm[0] == 128


def test_only_changes_are_written():
    class Counting(NullDriver):
        calls = 0

        def set_pwm(self, index, level):
            Counting.calls += 1
            super().set_pwm(index, level)

    output, driver, _ = make(Counting())
    frame = [[1.0, 0.0, 0.0], BLACK, BLACK]
    output.show(frame, SIGN_OFF)
    assert (Counting.calls, driver.commits) == (9, 1)   # first frame: everything
    output.show(frame, SIGN_OFF)
    output.show(frame, SIGN_OFF)
    assert (Counting.calls, driver.commits) == (9, 1)   # nothing changed
    output.show([[1.0, 1.0, 0.0], BLACK, BLACK], SIGN_OFF)
    assert (Counting.calls, driver.commits) == (10, 2)  # one channel


def test_active_low_outputs_are_inverted():
    output, driver, _ = make(pwm_active_low=True, sign_active_low=True)
    output.show([[1.0, 0.0, 0.0], BLACK, BLACK], [True, False, False, False, False])
    assert driver.pwm[:3] == [0, 255, 255]
    assert driver.sign == [False, True, True, True, True]
    output.close()
    assert driver.pwm == [255] * 9 and driver.sign == [True] * 5   # off = high


def test_close_switches_everything_off():
    output, driver, _ = make()
    output.show([[1.0, 1.0, 1.0]] * 3, [True] * 5)
    output.close()
    assert driver.pwm == [0] * 9 and driver.sign == [False] * 5
    assert not output.ok


class Flaky(NullDriver):
    """A driver whose hardware can go away."""

    def __init__(self):
        super().__init__()
        self.present = True
        self.opens = 0
        self.closes = 0

    def open(self):
        self.opens += 1
        if not self.present:
            raise ConnectionError("no hardware")

    def set_pwm(self, index, level):
        if not self.present:
            raise BrokenPipeError("daemon died")
        super().set_pwm(index, level)

    def close(self):
        self.closes += 1


def test_hardware_failure_never_raises_and_reconnects_with_a_full_rewrite():
    output, driver, clock = make(Flaky())
    red = [[1.0, 0.0, 0.0], BLACK, BLACK]
    assert output.show(red, SIGN_OFF) and output.ok
    driver.present = False
    assert output.show([[0.0, 1.0, 0.0], BLACK, BLACK], SIGN_OFF) is False
    assert not output.ok and output.errors == 1 and "daemon died" in output.last_error
    assert driver.closes == 1, "the dead connection is closed"
    # no hammering: nothing is retried before RETRY_SECONDS have passed
    for _ in range(100):
        clock.now += 0.01
        assert output.show(red, SIGN_OFF) is False
    assert driver.opens == 1
    clock.now += out.RETRY_SECONDS
    assert output.show(red, SIGN_OFF) is False and driver.opens == 2
    # hardware is back: the next retry reconnects and rewrites every output
    driver.present = True
    driver.pwm = [7] * 9
    driver.sign = [True] * 5
    clock.now += out.RETRY_SECONDS + 0.1
    assert output.show(red, SIGN_OFF) and output.ok
    assert driver.pwm == [255, 0, 0, 0, 0, 0, 0, 0, 0] and driver.sign == SIGN_OFF


def test_start_without_hardware_keeps_trying():
    driver = Flaky()
    driver.present = False
    output, _, clock = make(driver)
    assert output.show(DARK, SIGN_OFF) is False
    driver.present = True
    clock.now += out.RETRY_SECONDS + 0.1
    assert output.show(DARK, SIGN_OFF) is True
    output.close()


def test_flash_guard_limits_what_reaches_the_driver():
    white = [[1.0, 1.0, 1.0]] * 3

    def run(guard):
        output, driver, clock = make(guard=guard)
        samples = []
        for i in range(300):                      # 15 flashes per second
            clock.now += 1 / 30
            output.show(white if i % 2 else DARK, SIGN_OFF)
            samples.append((clock.now, driver.pwm[0] / 255))
        return worst_window(large_changes(samples)), output

    limited, output = run(guard=True)
    assert limited <= 6 and output.guard.holds > 0
    unlimited, output = run(guard=False)
    assert unlimited > 20 and output.guard is None


# ---- pigpio driver against a fake pigpio module ----

class FakePi:
    daemon_up = True
    real_range = 500
    instances = []

    def __init__(self, host, port, show_errors=True):
        assert show_errors is False, "pigpio must not print its connection banner"
        self.host, self.port = host, port
        self.connected = FakePi.daemon_up
        self.stopped = False
        self.calls = []
        self.ranges = {}
        self.duty = {}
        self.levels = {}
        FakePi.instances.append(self)

    def _check(self):
        if not FakePi.daemon_up or self.stopped:
            raise BrokenPipeError("pigpiod went away")

    def set_mode(self, pin, mode):
        self._check()
        self.calls.append(("mode", pin, mode))

    def set_PWM_frequency(self, pin, frequency):
        self._check()
        self.calls.append(("frequency", pin, frequency))

    def get_PWM_real_range(self, pin):
        self._check()
        return FakePi.real_range

    def set_PWM_range(self, pin, range_):
        self._check()
        self.ranges[pin] = range_

    def get_PWM_range(self, pin):
        self._check()
        return self.ranges[pin]

    def set_PWM_dutycycle(self, pin, duty):
        self._check()
        assert 0 <= duty <= self.ranges[pin]
        self.duty[pin] = duty

    def write(self, pin, level):
        self._check()
        self.levels[pin] = level

    def stop(self):
        self.stopped = True


@pytest.fixture()
def fake_pigpio(monkeypatch):
    module = types.ModuleType("pigpio")
    module.pi = FakePi
    module.OUTPUT = 1
    FakePi.daemon_up = True
    FakePi.real_range = 500
    FakePi.instances = []
    monkeypatch.setitem(sys.modules, "pigpio", module)
    return FakePi


PWM_PINS = [17, 27, 22, 23, 24, 25, 16, 20, 21]
SIGN_PINS = [12, 13, 18, 19, 26]


def pigpio_output():
    clock = Clock()
    driver = PigpioDriver(PWM_PINS, SIGN_PINS, "pi.local", 8888, frequency=400)
    return Output(driver, gamma=1.0, clock=clock), clock


def test_pigpio_driver_sets_up_the_pins_and_uses_the_real_range(fake_pigpio):
    output, _ = pigpio_output()
    assert output.show([[1.0, 0.5, 0.0], BLACK, BLACK], [True, False, False, False, True])
    pi = fake_pigpio.instances[-1]
    assert (pi.host, pi.port) == ("pi.local", 8888)
    assert [c for c in pi.calls if c[0] == "frequency"] == [
        ("frequency", pin, 400) for pin in PWM_PINS]
    assert {c[1] for c in pi.calls if c[0] == "mode"} == set(PWM_PINS + SIGN_PINS)
    assert output.driver.resolution == 500
    assert pi.duty == {17: 500, 27: 250, 22: 0, 23: 0, 24: 0, 25: 0, 16: 0, 20: 0, 21: 0}
    assert pi.levels == {12: 1, 13: 0, 18: 0, 19: 0, 26: 1}
    output.close()
    assert set(pi.duty.values()) == {0} and set(pi.levels.values()) == {0}
    assert pi.stopped


def test_pigpio_daemon_restart_is_survived(fake_pigpio):
    """pigpio's `connected` flag never changes after the daemon dies, so the
    old check on it could not notice: the lights stayed dead until kubusd was
    restarted. A failing command is what gives it away."""
    output, clock = pigpio_output()
    green = [[0.0, 1.0, 0.0], BLACK, BLACK]
    assert output.show(green, SIGN_OFF)
    first = fake_pigpio.instances[-1]
    fake_pigpio.daemon_up = False
    assert first.connected is True, "exactly the trap"
    assert output.show([[1.0, 0.0, 0.0], BLACK, BLACK], SIGN_OFF) is False
    assert first.stopped, "the dead client is stopped (its thread would spin)"
    clock.now += out.RETRY_SECONDS + 0.1
    assert output.show(green, SIGN_OFF) is False       # daemon still down
    fake_pigpio.daemon_up = True
    clock.now += out.RETRY_SECONDS + 0.1
    assert output.show(green, SIGN_OFF) is True
    second = fake_pigpio.instances[-1]
    assert second is not first
    assert len([c for c in second.calls if c[0] == "frequency"]) == 9, "pins set up again"
    assert second.duty[27] == 500 and len(second.duty) == 9 and len(second.levels) == 5


def test_pigpio_not_running_at_start(fake_pigpio):
    fake_pigpio.daemon_up = False
    output, clock = pigpio_output()
    assert output.show(DARK, SIGN_OFF) is False
    assert "pigpiod is not reachable at pi.local:8888" in output.last_error
    assert fake_pigpio.instances[-1].stopped
    fake_pigpio.daemon_up = True
    clock.now += out.RETRY_SECONDS + 0.1
    assert output.show(DARK, SIGN_OFF) is True


def test_pigpio_module_missing_is_reported_not_fatal(monkeypatch):
    monkeypatch.setitem(sys.modules, "pigpio", None)   # import raises ImportError
    output, _ = pigpio_output()
    assert output.show(DARK, SIGN_OFF) is False
    assert "pigpio" in output.last_error


# ---- PCA9685 driver against a fake I2C device ----

class FakeI2C:
    present = True
    instances = []

    def __init__(self, bus, address):
        if not FakeI2C.present:
            raise OSError(121, "Remote I/O error")
        self.bus, self.address = bus, address
        self.writes = []
        self.closed = False
        FakeI2C.instances.append(self)

    def write(self, data):
        if not FakeI2C.present:
            raise OSError(121, "Remote I/O error")
        self.writes.append(bytes(data))

    def close(self):
        self.closed = True


@pytest.fixture()
def fake_i2c():
    FakeI2C.present = True
    FakeI2C.instances = []
    return FakeI2C


def pca_output(frequency=400):
    clock = Clock()
    driver = Pca9685Driver(list(range(9)), list(range(9, 14)), bus=1, address=0x40,
                           frequency=frequency, device_factory=FakeI2C)
    return Output(driver, gamma=1.0, clock=clock), clock


OFF4, ON4 = bytes([0, 0, 0, 0x10]), bytes([0, 0x10, 0, 0])


def test_pca9685_initialisation(fake_i2c):
    output, _ = pca_output(frequency=400)
    output.show(DARK, SIGN_OFF)
    dev = fake_i2c.instances[-1]
    assert (dev.bus, dev.address) == (1, 0x40)
    assert dev.writes[:6] == [
        bytes([0x00, 0x10]),          # MODE1: sleep
        bytes([0xFE, 14]),            # prescale for 400 Hz: 25 MHz / 4096 / 400 - 1
        bytes([0x00, 0x20]),          # MODE1: awake, auto-increment
        bytes([0x00, 0xA0]),          # MODE1: clear a pending RESTART
        bytes([0x01, 0x04]),          # MODE2: totem pole
        bytes([0xFA]) + OFF4,         # all channels off
    ]
    # first frame: one transfer for all 14 channels, all off
    assert dev.writes[6] == bytes([0x06]) + OFF4 * 14
    assert output.driver.resolution == 4095


def test_pca9685_levels_and_minimal_transfers(fake_i2c):
    output, _ = pca_output()
    output.show(DARK, SIGN_OFF)
    dev = fake_i2c.instances[-1]
    del dev.writes[:]
    # cube 0 red full, cube 0 blue half; sign output 4 on
    output.show([[1.0, 0.0, 0.5], BLACK, BLACK], [False, False, False, False, True])
    half = round(0.5 * 4095)
    assert dev.writes == [
        bytes([0x06]) + ON4 + OFF4 + bytes([0, 0, half & 0xFF, half >> 8])
        + OFF4 * 10 + ON4]
    del dev.writes[:]
    output.show([[1.0, 0.0, 0.5], BLACK, BLACK], [False, False, False, False, True])
    assert dev.writes == [], "nothing changed, nothing sent"
    output.show([[1.0, 0.0, 0.5], [0.0, 1 / 4095, 0.0], BLACK],
                [False, False, False, False, True])
    assert dev.writes == [bytes([0x06 + 4 * 4, 0, 0, 1, 0])], "only channel 4"
    output.close()
    assert dev.writes[-1] == bytes([0x06]) + OFF4 * 14 and dev.closed


def test_pca9685_custom_channel_map(fake_i2c):
    clock = Clock()
    driver = Pca9685Driver([15, 14, 13, 12, 11, 10, 9, 8, 7], [0, 1, 2, 3, 4],
                           device_factory=FakeI2C)
    output = Output(driver, gamma=1.0, clock=clock)
    output.show(DARK, SIGN_OFF)
    dev = fake_i2c.instances[-1]
    del dev.writes[:]
    output.show([[1.0, 0.0, 0.0], BLACK, BLACK], SIGN_OFF)
    assert dev.writes == [bytes([0x06 + 4 * 15]) + ON4]


@pytest.mark.parametrize("frequency, prescale", [(24, 253), (200, 30), (1000, 5), (1526, 3)])
def test_pca9685_prescale(fake_i2c, frequency, prescale):
    output, _ = pca_output(frequency=frequency)
    output.show(DARK, SIGN_OFF)
    assert fake_i2c.instances[-1].writes[1] == bytes([0xFE, prescale])


def test_pca9685_bus_error_reconnects_and_reinitialises(fake_i2c):
    output, clock = pca_output()
    red = [[1.0, 0.0, 0.0], BLACK, BLACK]
    assert output.show(red, SIGN_OFF)
    first = fake_i2c.instances[-1]
    fake_i2c.present = False
    assert output.show(DARK, SIGN_OFF) is False and first.closed
    fake_i2c.present = True
    clock.now += out.RETRY_SECONDS + 0.1
    assert output.show(red, SIGN_OFF)
    second = fake_i2c.instances[-1]
    assert second is not first and second.writes[0] == bytes([0x00, 0x10])
    assert second.writes[-1] == bytes([0x06]) + ON4 + OFF4 * 13


def test_pca9685_board_absent_at_start(fake_i2c):
    fake_i2c.present = False
    output, _ = pca_output()
    assert output.show(DARK, SIGN_OFF) is False
    assert "Remote I/O error" in output.last_error


# ---- simulator and factory ----

def test_simulator_renders_the_rig():
    stream = io.StringIO()
    driver = SimDriver(cols=40, gamma=2.2, stream=stream)
    output = Output(driver, gamma=2.2, clock=Clock())
    output.show([[1.0, 0.6, 0.0], BLACK, [0.2, 0.2, 0.2]], [True, True, False, False, False])
    text = stream.getvalue()
    for word in ("sign:", "anvil", "raised", "sparks", "cube 0", "cube 1", "cube 2"):
        assert word in text
    assert text.index("cube 0") < text.index("cube 1") < text.index("cube 2"), "V24"
    # the terminal shows the color the pattern asked for, not the duty cycle
    assert "\x1b[48;2;255;153;0m" in text
    assert "\x1b[48;2;51;51;51m" in text


def config(**env):
    env.setdefault("PAYLOAD_KEY", crypto.new_key())
    cfg = Config.from_env(None, environ=env)
    cfg.validate()
    return cfg


def test_factory_builds_the_configured_driver():
    assert isinstance(make_driver(config()), PigpioDriver)
    assert isinstance(make_driver(config(OUTPUT_DRIVER="pca9685")), Pca9685Driver)
    assert isinstance(make_driver(config(OUTPUT_DRIVER="null")), NullDriver)
    assert isinstance(make_driver(config(), "sim"), SimDriver)
    with pytest.raises(ValueError):
        make_driver(config(), "relay")
    output = make_output(config(OUTPUT_DRIVER="null", LED_GAMMA="1.8",
                                PWM_ACTIVE_LOW="1"), guard=False)
    assert output.gamma == 1.8 and output.guard is None and output._pwm_active_low
