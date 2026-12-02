"""kubusd configuration.

Everything static comes from the environment or a `.env` file (SPEC §C, §I);
`kubusd/.env.example` is the contract. Nothing is hard-coded and nothing here
touches hardware: `validate()` only checks that the values make sense.
"""

from __future__ import annotations

import json
import socket
from dataclasses import dataclass, field
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from shared import crypto, schema
from shared.animation import DEFAULT_GAMMA
from shared.envfile import load_env
from shared.mqttutil import derived_client_id

DRIVERS = ("pigpio", "pca9685", "sim", "null")
NUM_PWM = 9   # 3 cubes x R, G, B
NUM_SIGN = 5  # anvil, raised, swing, impact, sparks

# BCM pins that are pulled down at power-up (9-27), leaving the SPI, I2C and
# UART pins free: the LEDs stay dark until kubusd drives them.
DEFAULT_PWM_PINS = [17, 27, 22, 23, 24, 25, 16, 20, 21]
DEFAULT_SIGN_PINS = [12, 13, 18, 19, 26]


@dataclass
class Config:
    # MQTT
    mqtt_broker: str = "localhost"
    mqtt_port: int = 1883
    mqtt_username: str | None = None
    mqtt_password: str | None = None
    mqtt_topic_prefix: str = schema.DEFAULT_TOPIC_PREFIX
    mqtt_client_id: str = ""
    # payload crypto (V9)
    payload_key: str = ""
    key_id: str = "k1"
    # LED output
    output_driver: str = "pigpio"
    pwm_frequency: int = 400
    led_gamma: float = DEFAULT_GAMMA
    pwm_active_low: bool = False
    sign_active_low: bool = False
    # pigpio driver: BCM pins, cube 0 R,G,B / cube 1 R,G,B / cube 2 R,G,B
    pigpiod_host: str = "localhost"
    pigpiod_port: int = 8888
    pwm_pins: list[int] = field(default_factory=lambda: list(DEFAULT_PWM_PINS))
    sign_pins: list[int] = field(default_factory=lambda: list(DEFAULT_SIGN_PINS))
    # PCA9685 driver: I2C bus/address and the board's channel numbers
    pca9685_bus: int = 1
    pca9685_address: int = 0x40
    pca9685_pwm_channels: list[int] = field(default_factory=lambda: list(range(9)))
    pca9685_sign_channels: list[int] = field(default_factory=lambda: list(range(9, 14)))
    # runtime
    sqlite_path: str = "./data/kubusd.db"
    sign_schedule: dict | None = None  # None = the sign runs 24/7
    tz: str = "Europe/Amsterdam"
    frame_rate: int = 30
    status_interval: int = 30
    log_level: str = "INFO"
    sim_cols: int = 60
    # problems that are worth a log line but do not stop the daemon
    warnings: list[str] = field(default_factory=list)

    @classmethod
    def from_env(cls, dotenv: str | Path | None = None, environ=None,
                 required: bool = False) -> "Config":
        """Read the config. `dotenv` values are overridden by the environment
        (`environ`, default os.environ). Raises ValueError naming the key."""
        env = load_env(dotenv, environ, required=required)
        c = cls()
        c.mqtt_broker = env.text("MQTT_BROKER", c.mqtt_broker)
        c.mqtt_port = env.integer("MQTT_PORT", c.mqtt_port, 1, 65535)
        c.mqtt_username = env.text("MQTT_USERNAME") or None
        c.mqtt_password = env.text("MQTT_PASSWORD") or None
        c.mqtt_topic_prefix = env.text("MQTT_TOPIC_PREFIX", c.mqtt_topic_prefix)
        c.mqtt_client_id = env.text("MQTT_CLIENT_ID")
        c.payload_key = env.text("PAYLOAD_KEY")
        c.key_id = env.text("KEY_ID", c.key_id)
        c.output_driver = env.text("OUTPUT_DRIVER", c.output_driver).lower()
        c.pwm_frequency = env.integer("PWM_FREQUENCY", c.pwm_frequency)
        c.led_gamma = env.number("LED_GAMMA", c.led_gamma)
        c.pwm_active_low = env.flag("PWM_ACTIVE_LOW", c.pwm_active_low)
        c.sign_active_low = env.flag("SIGN_ACTIVE_LOW", c.sign_active_low)
        c.pigpiod_host = env.text("PIGPIOD_HOST", c.pigpiod_host)
        c.pigpiod_port = env.integer("PIGPIOD_PORT", c.pigpiod_port, 1, 65535)
        c.pwm_pins = env.integer_list("PWM_PINS", c.pwm_pins)
        c.sign_pins = env.integer_list("SIGN_PINS", c.sign_pins)
        c.pca9685_bus = env.integer("PCA9685_BUS", c.pca9685_bus, 0, 99)
        c.pca9685_address = env.integer("PCA9685_ADDRESS", c.pca9685_address)
        c.pca9685_pwm_channels = env.integer_list(
            "PCA9685_PWM_CHANNELS", c.pca9685_pwm_channels)
        c.pca9685_sign_channels = env.integer_list(
            "PCA9685_SIGN_CHANNELS", c.pca9685_sign_channels)
        c.sqlite_path = env.text("SQLITE_PATH", c.sqlite_path)
        if dotenv is not None and c.sqlite_path != ":memory:":
            # a relative path in the env file is relative to that file, so
            # the state stays next to the config whatever the working dir is
            c.sqlite_path = str(Path(dotenv).resolve().parent / c.sqlite_path)
        c.tz = env.text("TZ", c.tz)
        c.frame_rate = env.integer("FRAME_RATE", c.frame_rate)
        c.status_interval = env.integer("STATUS_INTERVAL", c.status_interval)
        c.log_level = env.text("LOG_LEVEL", c.log_level).upper()
        c.sim_cols = env.integer("SIM_COLS", c.sim_cols, 20, 400)
        c.sign_schedule = c._parse_schedule(env.text("SIGN_SCHEDULE"))
        return c

    def _parse_schedule(self, raw: str) -> dict | None:
        """SIGN_SCHEDULE is optional JSON. A broken value must not stop the
        lights: it is reported and the sign falls back to always on."""
        if not raw.strip():
            return None
        try:
            return schema.canonical_schedule(json.loads(raw))
        except ValueError as e:
            self.warnings.append(f"SIGN_SCHEDULE ignored ({e}); the sign runs 24/7")
            return None

    # ---- derived ----

    @property
    def topics(self) -> schema.Topics:
        return schema.topics(self.mqtt_topic_prefix)

    @property
    def keys(self) -> dict[str, str]:
        """Accepted key_id -> shared secret."""
        return {self.key_id: self.payload_key}

    @property
    def client_id(self) -> str:
        if self.mqtt_client_id:
            return self.mqtt_client_id
        return derived_client_id(
            "kubusd", self.payload_key,
            f"{self.mqtt_topic_prefix}\x00{socket.gethostname()}")

    @property
    def tzinfo(self) -> ZoneInfo:
        return ZoneInfo(self.tz)

    # ---- validation ----

    def validate(self) -> None:
        """Raise ValueError for a config kubusd cannot run with."""
        crypto.check_key(self.payload_key)
        crypto.check_key_id(self.key_id)
        schema.check_topic_prefix(self.mqtt_topic_prefix)
        if self.mqtt_client_id and not (
                len(self.mqtt_client_id) <= 64 and self.mqtt_client_id.isprintable()):
            raise ValueError("MQTT_CLIENT_ID must be at most 64 printable characters")
        if self.output_driver not in DRIVERS:
            raise ValueError(
                f"OUTPUT_DRIVER must be one of {', '.join(DRIVERS)}, "
                f"got {self.output_driver!r}")
        if self.output_driver == "pca9685":
            self._validate_pca9685()
        else:
            self._validate_pins()
        if not 1.0 <= self.led_gamma <= 3.0:
            raise ValueError("LED_GAMMA must be between 1.0 and 3.0")
        if not 5 <= self.frame_rate <= 60:
            raise ValueError("FRAME_RATE must be between 5 and 60")
        if self.status_interval != 0 and not 5 <= self.status_interval <= 3600:
            raise ValueError("STATUS_INTERVAL must be 0 (off) or 5-3600 seconds")
        try:
            self.tzinfo
        except (ZoneInfoNotFoundError, ValueError, OSError):
            raise ValueError(f"TZ is not a known time zone: {self.tz!r}") from None

    def _validate_pins(self) -> None:
        _check_count("PWM_PINS", self.pwm_pins, NUM_PWM)
        _check_count("SIGN_PINS", self.sign_pins, NUM_SIGN)
        pins = self.pwm_pins + self.sign_pins
        for pin in pins:
            if not 0 <= pin <= 27:
                raise ValueError(f"GPIO pin {pin} does not exist (BCM 0-27)")
        _check_distinct("PWM_PINS and SIGN_PINS", pins)
        if not 10 <= self.pwm_frequency <= 8000:
            raise ValueError("PWM_FREQUENCY must be between 10 and 8000 Hz")
        if self.output_driver != "pigpio":
            return
        early = sorted(p for p in pins if p <= 8)
        if early:
            self.warnings.append(
                f"GPIO {early} are pulled high at power-up: those outputs are "
                "on until kubusd starts. GPIO 9-27 start low.")
        uart = sorted(p for p in pins if p in (14, 15))
        if uart:
            self.warnings.append(
                f"GPIO {uart} are the serial console pins: disable the serial "
                "console or pick other pins.")

    def _validate_pca9685(self) -> None:
        _check_count("PCA9685_PWM_CHANNELS", self.pca9685_pwm_channels, NUM_PWM)
        _check_count("PCA9685_SIGN_CHANNELS", self.pca9685_sign_channels, NUM_SIGN)
        channels = self.pca9685_pwm_channels + self.pca9685_sign_channels
        for channel in channels:
            if not 0 <= channel <= 15:
                raise ValueError(f"PCA9685 channel {channel} does not exist (0-15)")
        _check_distinct("PCA9685_PWM_CHANNELS and PCA9685_SIGN_CHANNELS", channels)
        if not 0x03 <= self.pca9685_address <= 0x77:
            raise ValueError("PCA9685_ADDRESS must be an I2C address 0x03-0x77")
        if not 24 <= self.pwm_frequency <= 1526:
            raise ValueError("PWM_FREQUENCY must be 24-1526 Hz for a PCA9685")


def _check_count(name: str, values: list[int], expected: int) -> None:
    if len(values) != expected:
        raise ValueError(f"{name} needs exactly {expected} numbers, got {len(values)}")


def _check_distinct(name: str, values: list[int]) -> None:
    seen = set()
    for value in values:
        if value in seen:
            raise ValueError(f"{name} use {value} more than once")
        seen.add(value)
