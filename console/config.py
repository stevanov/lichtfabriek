"""console configuration.

Everything comes from the environment or `console/.env` (SPEC §I);
`console/.env.example` is the contract. Secrets are injected at runtime
(env_file / secrets), never baked into an image or compose.yaml (V9).
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from shared import crypto, schema
from shared.envfile import load_env

_PLACEHOLDERS = {"", "admin", "password", "change-me", "changeme",
                 "change-me-on-first-deploy", "dev-insecure-change-me"}


@dataclass
class Config:
    # MQTT
    mqtt_broker: str = "localhost"
    mqtt_port: int = 1883
    mqtt_username: str | None = None
    mqtt_password: str | None = None
    mqtt_topic_prefix: str = schema.DEFAULT_TOPIC_PREFIX
    mqtt_client_id: str = ""
    publish_timeout: float = 5.0
    # payload crypto (V9)
    payload_key: str = ""
    key_id: str = "k1"
    # web app
    secret_key: str = ""
    admin_password: str = ""
    cookie_secure: bool = False
    session_hours: int = 12
    trust_proxy: bool = False
    rate_limit_per_minute: int = 10
    password_iterations: int = 600_000
    # runtime
    sqlite_path: str = "./data/console.db"
    tz: str = "Europe/Amsterdam"

    @classmethod
    def from_env(cls, dotenv: str | Path | None = None, environ=None) -> "Config":
        env = load_env(dotenv, environ)
        c = cls()
        c.mqtt_broker = env.text("MQTT_BROKER", c.mqtt_broker)
        c.mqtt_port = env.integer("MQTT_PORT", c.mqtt_port, 1, 65535)
        c.mqtt_username = env.text("MQTT_USERNAME") or None
        c.mqtt_password = env.text("MQTT_PASSWORD") or None
        c.mqtt_topic_prefix = env.text("MQTT_TOPIC_PREFIX", c.mqtt_topic_prefix)
        c.mqtt_client_id = env.text("MQTT_CLIENT_ID")
        c.publish_timeout = env.number("PUBLISH_TIMEOUT", c.publish_timeout, 1, 60)
        c.payload_key = env.text("PAYLOAD_KEY")
        c.key_id = env.text("KEY_ID", c.key_id)
        c.secret_key = env.text("SECRET_KEY")
        c.admin_password = env.text("ADMIN_PASSWORD")
        c.cookie_secure = env.flag("COOKIE_SECURE", c.cookie_secure)
        c.session_hours = env.integer("SESSION_HOURS", c.session_hours, 1, 24 * 30)
        c.trust_proxy = env.flag("TRUST_PROXY", c.trust_proxy)
        c.rate_limit_per_minute = env.integer(
            "RATE_LIMIT_PER_MINUTE", c.rate_limit_per_minute, 1, 10_000)
        c.password_iterations = env.integer(
            "PASSWORD_ITERATIONS", c.password_iterations, 1000, 10_000_000)
        c.sqlite_path = env.text("SQLITE_PATH", c.sqlite_path)
        c.tz = env.text("TZ", c.tz)
        return c

    @property
    def topics(self) -> schema.Topics:
        return schema.topics(self.mqtt_topic_prefix)

    @property
    def keys(self) -> dict[str, str]:
        return {self.key_id: self.payload_key}

    @property
    def client_id(self) -> str:
        # no persistent session, so a fresh id per process is fine and two
        # consoles (dev and live) on one broker cannot evict each other
        return self.mqtt_client_id or f"lichtfabriek-console-{secrets.token_hex(4)}"

    @property
    def tzinfo(self) -> ZoneInfo:
        return ZoneInfo(self.tz)

    def validate(self) -> None:
        """Raise ValueError for a config the console must not run with. A
        public repo ships usable-looking defaults: none of them may work."""
        crypto.check_key(self.payload_key)
        crypto.check_key_id(self.key_id)
        schema.check_topic_prefix(self.mqtt_topic_prefix)
        if self.secret_key.lower() in _PLACEHOLDERS or len(self.secret_key) < 32:
            raise ValueError(
                "SECRET_KEY must be a random value of at least 32 characters "
                '(python -c "import secrets; print(secrets.token_hex(32))")')
        if self.admin_password.lower() in _PLACEHOLDERS or len(self.admin_password) < 8:
            raise ValueError(
                "ADMIN_PASSWORD must be a real password of at least 8 characters")
        try:
            self.tzinfo
        except (ZoneInfoNotFoundError, ValueError, OSError):
            raise ValueError(f"TZ is not a known time zone: {self.tz!r}") from None
