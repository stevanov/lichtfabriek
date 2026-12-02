"""kubusd LED output.

`Output` turns the engine's colors into light: gamma correction, the flash
guard (V14), then integer levels for one of the hardware drivers. It only
sends what changed, and it never lets a hardware fault reach the render
loop: a failing driver is closed and reopened every few seconds, with all
outputs rewritten after a reconnect (V17).

Drivers reach the 14 outputs (9 PWM for the cubes, 5 on/off for the sign):

    pigpio    GPIO pins through the pigpio daemon's socket (V1)
    pca9685   a PCA9685 16-channel PWM board on I2C
    sim       ANSI terminal render, no hardware (V4)
    null      nothing; for tests and dry runs
"""

from __future__ import annotations

import logging
import os
import sys
import time

from shared.animation import (
    DEFAULT_GAMMA,
    NUM_CUBES,
    SIGN_OUTPUTS,
    FlashGuard,
    luminance,
    to_linear,
)

log = logging.getLogger("kubusd.output")

NUM_PWM = NUM_CUBES * 3
NUM_SIGN = len(SIGN_OUTPUTS)
RETRY_SECONDS = 2.0


class Driver:
    """Interface of a hardware driver. PWM levels run 0..resolution."""

    name = "driver"
    resolution = 255  # valid once open() has returned

    def open(self) -> None:
        """Connect and initialise the hardware. Raises when it is not there."""

    def set_pwm(self, index: int, level: int) -> None:
        raise NotImplementedError

    def set_sign(self, index: int, on: bool) -> None:
        raise NotImplementedError

    def commit(self) -> None:
        """Called once after the set_* calls of a frame."""

    def close(self) -> None:
        pass


class Output:
    def __init__(self, driver: Driver, gamma: float = DEFAULT_GAMMA,
                 guard: bool = True, pwm_active_low: bool = False,
                 sign_active_low: bool = False, clock=time.monotonic):
        self.driver = driver
        self.gamma = gamma
        self.guard = FlashGuard() if guard else None
        self.ok = False
        self.errors = 0
        self.last_error: str | None = None
        self._pwm_active_low = pwm_active_low
        self._sign_active_low = sign_active_low
        self._clock = clock
        self._written: list = [None] * (NUM_PWM + NUM_SIGN)
        self._retry_at = 0.0
        self._holds_logged = 0
        self._holds_log_at = 0.0

    def show(self, colors, sign, now: float | None = None) -> bool:
        """Put one frame on the outputs: `colors` = three [r, g, b] (0..1,
        before gamma), `sign` = five booleans. Returns False while the
        hardware is unreachable. Never raises."""
        now = self._clock() if now is None else now
        linear: list[float] = []
        for i, color in enumerate(colors):
            lin = to_linear(color, self.gamma)
            if self.guard is not None:
                lin = self.guard.filter(i, luminance(lin), lin, now)
            linear.extend(lin)
        self._report_holds(now)
        if not self.ok and not self._connect(now):
            return False
        try:
            self._write(self._levels(linear, sign))
            return True
        except Exception as e:  # noqa: BLE001 - any driver fault means reconnect
            self._failed(e, now)
            return False

    def _levels(self, linear, sign) -> list:
        resolution = self.driver.resolution
        levels: list = []
        for value in linear:
            level = round(value * resolution)
            levels.append(resolution - level if self._pwm_active_low else level)
        for on in sign:
            levels.append(bool(on) != self._sign_active_low)
        return levels

    def _write(self, levels: list) -> None:
        dirty = False
        for i, level in enumerate(levels):
            if level == self._written[i]:
                continue
            if i < NUM_PWM:
                self.driver.set_pwm(i, level)
            else:
                self.driver.set_sign(i - NUM_PWM, level)
            dirty = True
        if dirty:
            self.driver.commit()
            self._written = levels

    def _connect(self, now: float) -> bool:
        if now < self._retry_at:
            return False
        try:
            self.driver.open()
        except Exception as e:  # noqa: BLE001
            self._failed(e, now)
            return False
        self._written = [None] * (NUM_PWM + NUM_SIGN)
        self.ok = True
        log.info("output driver %s ready (%d PWM levels)",
                 self.driver.name, self.driver.resolution)
        return True

    def _failed(self, error: Exception, now: float) -> None:
        message = f"{type(error).__name__}: {error}"
        if self.ok or self.last_error != message:
            log.warning("output driver %s failed (%s); retrying every %.0f s",
                        self.driver.name, message, RETRY_SECONDS)
        self.ok = False
        self.errors += 1
        self.last_error = message
        self._retry_at = now + RETRY_SECONDS
        self._written = [None] * (NUM_PWM + NUM_SIGN)
        try:
            self.driver.close()
        except Exception:  # noqa: BLE001
            pass

    def _report_holds(self, now: float) -> None:
        if self.guard is None or self.guard.holds == self._holds_logged:
            return
        if now >= self._holds_log_at:
            log.warning("flash guard held back %d frames so far (pattern "
                        "flashes more than 3 times per second)", self.guard.holds)
            self._holds_logged = self.guard.holds
            self._holds_log_at = now + 60.0

    def close(self) -> None:
        """Everything off, then release the hardware."""
        if self.ok:
            try:
                self._write(self._levels([0.0] * NUM_PWM, [False] * NUM_SIGN))
            except Exception as e:  # noqa: BLE001
                log.warning("could not switch the outputs off: %s", e)
        self.ok = False
        try:
            self.driver.close()
        except Exception:  # noqa: BLE001
            pass


# ---- pigpio ----

class PigpioDriver(Driver):
    """GPIO pins via the pigpio daemon: hardware-timed PWM on any pin, no
    root access in this process (V1)."""

    name = "pigpio"

    def __init__(self, pwm_pins: list[int], sign_pins: list[int],
                 host: str = "localhost", port: int = 8888,
                 frequency: int = 400):
        self._pwm_pins = pwm_pins
        self._sign_pins = sign_pins
        self._host = host
        self._port = port
        self._frequency = frequency
        self._pi = None

    def open(self) -> None:
        import pigpio

        pi = pigpio.pi(self._host, self._port, show_errors=False)
        try:
            if not pi.connected:
                raise ConnectionError(
                    f"pigpiod is not reachable at {self._host}:{self._port}")
            for pin in self._pwm_pins:
                pi.set_mode(pin, pigpio.OUTPUT)
                pi.set_PWM_frequency(pin, self._frequency)
                # use every step the daemon has at this frequency
                pi.set_PWM_range(pin, pi.get_PWM_real_range(pin))
            for pin in self._sign_pins:
                pi.set_mode(pin, pigpio.OUTPUT)
            self.resolution = pi.get_PWM_range(self._pwm_pins[0])
        except Exception:
            _quiet(pi.stop)
            raise
        self._pi = pi

    def set_pwm(self, index: int, level: int) -> None:
        self._pi.set_PWM_dutycycle(self._pwm_pins[index], level)

    def set_sign(self, index: int, on: bool) -> None:
        self._pi.write(self._sign_pins[index], 1 if on else 0)

    def close(self) -> None:
        if self._pi is not None:
            _quiet(self._pi.stop)
            self._pi = None


# ---- PCA9685 ----

class I2CDevice:
    """One I2C slave through the kernel's i2c-dev interface. No extra
    package needed, only access to the bus device (group `i2c`)."""

    _I2C_SLAVE = 0x0703

    def __init__(self, bus: int, address: int):
        import fcntl

        self._fd = os.open(f"/dev/i2c-{bus}", os.O_RDWR)
        try:
            fcntl.ioctl(self._fd, self._I2C_SLAVE, address)
        except OSError:
            os.close(self._fd)
            raise

    def write(self, data: bytes) -> None:
        if os.write(self._fd, data) != len(data):
            raise OSError("short I2C write")

    def close(self) -> None:
        os.close(self._fd)


class Pca9685Driver(Driver):
    """A PCA9685 board: 16 hardware-timed 12-bit PWM channels on I2C. The
    sign outputs use channels switched fully on or off."""

    name = "pca9685"
    resolution = 4095

    _MODE1, _MODE2, _LED0, _ALL_LED, _PRESCALE = 0x00, 0x01, 0x06, 0xFA, 0xFE
    _OSCILLATOR_HZ = 25_000_000
    _FULL_OFF = bytes([0, 0, 0, 0x10])
    _FULL_ON = bytes([0, 0x10, 0, 0])

    def __init__(self, pwm_channels: list[int], sign_channels: list[int],
                 bus: int = 1, address: int = 0x40, frequency: int = 400,
                 device_factory=I2CDevice):
        self._pwm_channels = pwm_channels
        self._sign_channels = sign_channels
        self._bus = bus
        self._address = address
        self._frequency = frequency
        self._device_factory = device_factory
        self._dev = None
        self._state: dict[int, bytes] = {}
        self._pending: dict[int, bytes] = {}

    def open(self) -> None:
        dev = self._device_factory(self._bus, self._address)
        prescale = round(self._OSCILLATOR_HZ / (4096 * self._frequency)) - 1
        prescale = max(3, min(255, prescale))
        try:
            dev.write(bytes([self._MODE1, 0x10]))       # sleep: prescaler is writable
            dev.write(bytes([self._PRESCALE, prescale]))
            dev.write(bytes([self._MODE1, 0x20]))       # wake, register auto-increment
            time.sleep(0.001)                           # oscillator start-up
            dev.write(bytes([self._MODE1, 0xA0]))       # clear RESTART if it was set
            dev.write(bytes([self._MODE2, 0x04]))       # totem-pole outputs
            dev.write(bytes([self._ALL_LED]) + self._FULL_OFF)
        except Exception:
            _quiet(dev.close)
            raise
        self._dev = dev
        self._state = {}
        self._pending = {}

    def set_pwm(self, index: int, level: int) -> None:
        if level <= 0:
            data = self._FULL_OFF
        elif level >= self.resolution:
            data = self._FULL_ON
        else:
            data = bytes([0, 0, level & 0xFF, level >> 8])
        self._pending[self._pwm_channels[index]] = data

    def set_sign(self, index: int, on: bool) -> None:
        self._pending[self._sign_channels[index]] = (
            self._FULL_ON if on else self._FULL_OFF)

    def commit(self) -> None:
        """One I2C transfer covering the changed channels."""
        if not self._pending:
            return
        self._state.update(self._pending)
        first, last = min(self._pending), max(self._pending)
        self._pending = {}
        block = b"".join(self._state.get(ch, self._FULL_OFF)
                         for ch in range(first, last + 1))
        self._dev.write(bytes([self._LED0 + 4 * first]) + block)

    def close(self) -> None:
        if self._dev is not None:
            _quiet(self._dev.close)
            self._dev = None


# ---- no hardware ----

class NullDriver(Driver):
    """Drives nothing and remembers what it was told."""

    name = "null"

    def __init__(self):
        self.pwm = [0] * NUM_PWM
        self.sign = [False] * NUM_SIGN
        self.commits = 0

    def set_pwm(self, index: int, level: int) -> None:
        self.pwm[index] = level

    def set_sign(self, index: int, on: bool) -> None:
        self.sign[index] = on

    def commit(self) -> None:
        self.commits += 1


class SimDriver(NullDriver):
    """ANSI terminal render in the physical layout (docs/sign-layout.svg):
    the sign outputs across the top, the three cubes stacked below, cube 0
    on top (V24)."""

    name = "sim"
    resolution = 10000

    # hammer = light blue, sparks = warm amber, anvil = cool white
    _SIGN_COLORS = ((230, 230, 230), (207, 232, 245), (207, 232, 245),
                    (207, 232, 245), (255, 217, 138))
    _REPAINT_SECONDS = 1 / 15

    def __init__(self, cols: int = 60, width: int = 12,
                 gamma: float = DEFAULT_GAMMA, stream=None):
        super().__init__()
        self._cols = cols
        self._width = width
        self._gamma = gamma
        self._stream = stream
        self._lines = 0
        self._painted_at = 0.0

    @staticmethod
    def _bg(color) -> str:
        return f"\x1b[48;2;{color[0]};{color[1]};{color[2]}m"

    def render(self) -> list[str]:
        cells = []
        for name, on, color in zip(SIGN_OUTPUTS, self.sign, self._SIGN_COLORS):
            cell = self._bg(color) + "  \x1b[0m" if on else "\x1b[90m··\x1b[0m"
            cells.append(f"{name} {cell}")
        rows = ["  sign: " + "   ".join(cells), ""]
        left = " " * max(self._cols - (self._width + 2), 2)
        for cube in range(NUM_CUBES):
            # levels are linear light; undo the gamma to show the color
            rgb = [round((self.pwm[cube * 3 + k] / self.resolution)
                         ** (1 / self._gamma) * 255) for k in range(3)]
            label = f"  cube {cube} ".ljust(self._width)
            rows.append(f"{left}┌{'─' * self._width}┐")
            rows.append(f"{left}│{self._bg(rgb)}{label}\x1b[0m│")
            rows.append(f"{left}└{'─' * self._width}┘")
        return rows

    def commit(self) -> None:
        super().commit()
        now = time.monotonic()
        if now - self._painted_at < self._REPAINT_SECONDS:
            return
        self._painted_at = now
        out = self._stream or sys.stdout
        rows = self.render()
        if self._lines:
            out.write(f"\x1b[{self._lines}A")
        for row in rows:
            out.write("\x1b[K" + row + "\n")
        out.flush()
        self._lines = len(rows)


def _quiet(fn) -> None:
    try:
        fn()
    except Exception:  # noqa: BLE001
        pass


def make_driver(cfg, kind: str | None = None) -> Driver:
    kind = kind or cfg.output_driver
    if kind == "pigpio":
        return PigpioDriver(cfg.pwm_pins, cfg.sign_pins, cfg.pigpiod_host,
                            cfg.pigpiod_port, cfg.pwm_frequency)
    if kind == "pca9685":
        return Pca9685Driver(cfg.pca9685_pwm_channels, cfg.pca9685_sign_channels,
                             cfg.pca9685_bus, cfg.pca9685_address,
                             cfg.pwm_frequency)
    if kind == "sim":
        return SimDriver(cols=cfg.sim_cols, gamma=cfg.led_gamma)
    if kind == "null":
        return NullDriver()
    raise ValueError(f"unknown output driver {kind!r}")


def make_output(cfg, kind: str | None = None, guard: bool = True) -> Output:
    return Output(make_driver(cfg, kind), gamma=cfg.led_gamma, guard=guard,
                  pwm_active_low=cfg.pwm_active_low,
                  sign_active_low=cfg.sign_active_low)
