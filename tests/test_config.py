"""Tests for kubusd config: env loading, validation, the .env.example contract."""

import re
from pathlib import Path

import pytest

from kubusd.config import DEFAULT_PWM_PINS, DEFAULT_SIGN_PINS, Config
from shared import crypto
from shared.envfile import parse_env

REPO = Path(__file__).resolve().parent.parent
KEY = crypto.new_key()


def config(**env) -> Config:
    env.setdefault("PAYLOAD_KEY", KEY)
    return Config.from_env(None, environ=env)


def test_defaults():
    cfg = config()
    cfg.validate()
    assert cfg.sqlite_path.startswith("./"), "no absolute default path (V20)"
    assert cfg.output_driver == "pigpio"
    assert cfg.mqtt_topic_prefix == "lichtfabriek"
    assert cfg.sign_schedule is None, "no schedule: the sign runs 24/7"
    assert cfg.frame_rate == 30 and cfg.led_gamma == 2.2
    assert cfg.keys == {"k1": KEY}
    assert cfg.warnings == []


def test_default_pins_are_low_at_power_up_and_leave_the_buses_free():
    pins = DEFAULT_PWM_PINS + DEFAULT_SIGN_PINS
    assert len(DEFAULT_PWM_PINS) == 9 and len(DEFAULT_SIGN_PINS) == 5
    assert len(set(pins)) == 14
    assert all(9 <= p <= 27 for p in pins), "GPIO 0-8 are pulled high at boot"
    assert not set(pins) & {2, 3, 14, 15, 9, 10, 11}, "I2C, UART and SPI stay free"


def test_nothing_is_read_from_os_environ_when_a_mapping_is_given(monkeypatch):
    monkeypatch.setenv("MQTT_BROKER", "from-os-environ")
    assert config().mqtt_broker == "localhost"


def test_paths_in_an_env_file_are_relative_to_that_file(tmp_path):
    env = tmp_path / "etc" / "kubusd.env"
    env.parent.mkdir()
    env.write_text(f"PAYLOAD_KEY={KEY}\nSQLITE_PATH=./data/kubusd.db\n")
    cfg = Config.from_env(env, environ={})
    assert cfg.sqlite_path == str(tmp_path / "etc" / "data" / "kubusd.db")
    env.write_text(f"PAYLOAD_KEY={KEY}\nSQLITE_PATH={tmp_path}/abs.db\n")
    assert Config.from_env(env, environ={}).sqlite_path == f"{tmp_path}/abs.db"


def test_missing_config_file_is_an_error_when_required(tmp_path):
    with pytest.raises(ValueError, match="not found"):
        Config.from_env(tmp_path / "typo.env", environ={}, required=True)


@pytest.mark.parametrize("env, message", [
    ({"PAYLOAD_KEY": ""}, "PAYLOAD_KEY is required"),
    ({"PAYLOAD_KEY": "x"}, "PAYLOAD_KEY is too weak"),
    ({"PAYLOAD_KEY": "test-key"}, "PAYLOAD_KEY is too weak"),
    ({"KEY_ID": "sleutel é"}, "KEY_ID"),
    ({"MQTT_TOPIC_PREFIX": "a/#"}, "MQTT_TOPIC_PREFIX"),
    ({"MQTT_CLIENT_ID": "x" * 65}, "MQTT_CLIENT_ID"),
    ({"OUTPUT_DRIVER": "gpio"}, "OUTPUT_DRIVER"),
    ({"PWM_PINS": "1,2,3"}, "PWM_PINS needs exactly 9"),
    ({"SIGN_PINS": "1,2,3,4,5,6"}, "SIGN_PINS needs exactly 5"),
    ({"SIGN_PINS": "17,13,18,19,26"}, "17 more than once"),
    ({"PWM_PINS": "17,27,22,23,24,25,16,20,28"}, "pin 28 does not exist"),
    ({"PWM_FREQUENCY": "5"}, "PWM_FREQUENCY"),
    ({"LED_GAMMA": "0.5"}, "LED_GAMMA"),
    ({"FRAME_RATE": "0"}, "FRAME_RATE"),
    ({"FRAME_RATE": "120"}, "FRAME_RATE"),
    ({"STATUS_INTERVAL": "2"}, "STATUS_INTERVAL"),
    ({"TZ": "Europe/Alkmaar"}, "TZ"),
    ({"OUTPUT_DRIVER": "pca9685", "PCA9685_PWM_CHANNELS": "0,1,2"}, "exactly 9"),
    ({"OUTPUT_DRIVER": "pca9685", "PCA9685_SIGN_CHANNELS": "8,9,10,11,12"}, "more than once"),
    ({"OUTPUT_DRIVER": "pca9685", "PCA9685_SIGN_CHANNELS": "12,13,14,15,16"}, "channel 16"),
    ({"OUTPUT_DRIVER": "pca9685", "PCA9685_ADDRESS": "0x80"}, "PCA9685_ADDRESS"),
    ({"OUTPUT_DRIVER": "pca9685", "PWM_FREQUENCY": "2000"}, "PWM_FREQUENCY"),
])
def test_validation_says_what_is_wrong(env, message):
    with pytest.raises(ValueError, match=message):
        config(**env).validate()


@pytest.mark.parametrize("key", ["MQTT_PORT", "FRAME_RATE", "PWM_PINS", "LED_GAMMA",
                                 "PIGPIOD_PORT", "PCA9685_ADDRESS", "PWM_ACTIVE_LOW"])
def test_unparsable_values_name_the_key(key):
    with pytest.raises(ValueError, match=key):
        config(**{key: "abc"})


def test_pca9685_settings():
    cfg = config(OUTPUT_DRIVER="PCA9685", PCA9685_ADDRESS="0x41", PCA9685_BUS="0",
                 PWM_FREQUENCY="1000")
    cfg.validate()
    assert (cfg.output_driver, cfg.pca9685_address, cfg.pca9685_bus) == ("pca9685", 0x41, 0)
    assert cfg.pca9685_pwm_channels == list(range(9))
    assert cfg.pca9685_sign_channels == [9, 10, 11, 12, 13]


def test_risky_pins_are_reported_not_refused():
    cfg = config(PWM_PINS="0,1,2,3,4,5,6,7,8", SIGN_PINS="10,11,12,13,14")
    cfg.validate()
    text = " ".join(cfg.warnings)
    assert "pulled high" in text and "serial console" in text


def test_sign_schedule_from_env():
    cfg = config(SIGN_SCHEDULE='{"enabled": true, "start": "18:00", "stop": "23:00"}')
    assert cfg.sign_schedule == {"enabled": True, "start": "18:00", "stop": "23:00"}
    assert cfg.warnings == []


@pytest.mark.parametrize("raw", [
    "{not json", "[1, 2]", '{"start": 18, "stop": "23:00"}', '"18:00-23:00"',
    '{"start": "18:00"}', '{"start": "25:00", "stop": "23:00"}',
])
def test_broken_sign_schedule_is_reported_and_ignored(raw):
    """Valid JSON of the wrong shape used to crash the render loop on its
    first frame. A schedule is never worth stopping the lights for."""
    cfg = config(SIGN_SCHEDULE=raw)
    cfg.validate()
    assert cfg.sign_schedule is None
    assert len(cfg.warnings) == 1 and "SIGN_SCHEDULE" in cfg.warnings[0]


def test_client_id_is_stable_unique_and_overridable():
    a, b = config(), config()
    assert a.client_id == b.client_id
    assert re.fullmatch(r"kubusd-[0-9a-f]{10}", a.client_id)
    assert config(MQTT_TOPIC_PREFIX="other").client_id != a.client_id
    assert config(PAYLOAD_KEY=crypto.new_key()).client_id != a.client_id
    assert KEY[:6] not in a.client_id
    assert config(MQTT_CLIENT_ID="my-pi").client_id == "my-pi"


def test_topics_use_the_prefix():
    assert config(MQTT_TOPIC_PREFIX="lf/site1").topics.pattern_set == "lf/site1/pattern/set"


# ---- the .env.example contract ----

def test_env_example_is_complete_and_valid():
    example = parse_env((REPO / "kubusd" / ".env.example").read_text())
    assert example["PAYLOAD_KEY"] == "", "the example must not carry a key (V9)"
    cfg = Config.from_env(None, environ=dict(example, PAYLOAD_KEY=KEY))
    cfg.validate()
    assert cfg.warnings == []
    assert cfg.pwm_pins == DEFAULT_PWM_PINS and cfg.sign_pins == DEFAULT_SIGN_PINS
    # every key the example documents is one kubusd reads, and the other way round
    source = (REPO / "kubusd" / "config.py").read_text()
    read = set(re.findall(r'env\.\w+\(\s*"([A-Z0-9_]+)"', source))
    documented = set(re.findall(r"^#?\s?([A-Z][A-Z0-9_]+)=", (
        REPO / "kubusd" / ".env.example").read_text(), re.M))
    assert documented == read
