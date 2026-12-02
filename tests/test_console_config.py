"""Tests for the console config and its .env.example contract."""

import re
from pathlib import Path

import pytest

from conftest import SECRET_KEY, console_config
from console.config import Config
from shared import crypto
from shared.envfile import parse_env

REPO = Path(__file__).resolve().parent.parent


def test_defaults(tmp_path):
    cfg = console_config(tmp_path)
    cfg.validate()
    assert cfg.mqtt_topic_prefix == "lichtfabriek" and cfg.key_id == "k1"
    assert cfg.trust_proxy is False and cfg.cookie_secure is False
    assert Config().password_iterations == 600_000
    assert Config().sqlite_path.startswith("./"), "no absolute default path (V20)"


@pytest.mark.parametrize("env, message", [
    ({"PAYLOAD_KEY": ""}, "PAYLOAD_KEY is required"),
    ({"PAYLOAD_KEY": "test-key"}, "PAYLOAD_KEY is too weak"),
    ({"SECRET_KEY": ""}, "SECRET_KEY"),
    ({"SECRET_KEY": "change-me"}, "SECRET_KEY"),
    ({"SECRET_KEY": "dev-insecure-change-me"}, "SECRET_KEY"),
    ({"SECRET_KEY": "test-secret"}, "SECRET_KEY"),
    ({"ADMIN_PASSWORD": ""}, "ADMIN_PASSWORD"),
    ({"ADMIN_PASSWORD": "admin"}, "ADMIN_PASSWORD"),
    ({"ADMIN_PASSWORD": "Change-Me"}, "ADMIN_PASSWORD"),
    ({"ADMIN_PASSWORD": "change-me-on-first-deploy"}, "ADMIN_PASSWORD"),
    ({"ADMIN_PASSWORD": "short"}, "ADMIN_PASSWORD"),
    ({"KEY_ID": "bad id"}, "KEY_ID"),
    ({"MQTT_TOPIC_PREFIX": "a/+/b"}, "MQTT_TOPIC_PREFIX"),
    ({"TZ": "Mars/Olympus"}, "TZ"),
])
def test_placeholders_and_bad_values_are_refused(tmp_path, env, message):
    with pytest.raises(ValueError, match=message):
        console_config(tmp_path, **env).validate()


@pytest.mark.parametrize("key", ["MQTT_PORT", "RATE_LIMIT_PER_MINUTE", "TRUST_PROXY",
                                 "SESSION_HOURS", "PUBLISH_TIMEOUT"])
def test_unparsable_values_name_the_key(tmp_path, key):
    with pytest.raises(ValueError, match=key):
        console_config(tmp_path, **{key: "abc"})


def test_env_example_is_complete_and_holds_no_secrets():
    text = (REPO / "console" / ".env.example").read_text()
    example = parse_env(text)
    for secret in ("PAYLOAD_KEY", "SECRET_KEY", "ADMIN_PASSWORD", "MQTT_PASSWORD"):
        assert example[secret] == "", f"{secret} must be empty in the example (V9)"
    with pytest.raises(ValueError):
        Config.from_env(None, environ=example).validate()   # unusable as shipped
    filled = dict(example, PAYLOAD_KEY=crypto.new_key(), SECRET_KEY=SECRET_KEY,
                  ADMIN_PASSWORD="a-real-password")
    Config.from_env(None, environ=filled).validate()
    source = (REPO / "console" / "config.py").read_text()
    read = set(re.findall(r'env\.\w+\(\s*"([A-Z0-9_]+)"', source))
    documented = set(re.findall(r"^#?\s?([A-Z][A-Z0-9_]+)=", text, re.M))
    assert documented == read


def test_both_services_agree_on_the_shared_settings():
    """PAYLOAD_KEY, KEY_ID and MQTT_TOPIC_PREFIX must mean the same on both
    sides: same names, same defaults."""
    console = parse_env((REPO / "console" / ".env.example").read_text())
    kubusd = parse_env((REPO / "kubusd" / ".env.example").read_text())
    for key in ("KEY_ID", "MQTT_TOPIC_PREFIX", "MQTT_BROKER", "MQTT_PORT", "TZ"):
        assert console[key] == kubusd[key], key
