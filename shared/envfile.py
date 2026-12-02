"""`.env` reading shared by kubusd and console.

One parser and one set of typed getters, so both services read their config
the same way and report a bad value by the name of its key. Values from the
file are overridden by real environment variables; nothing is written back to
`os.environ`.
"""

from __future__ import annotations

import os
from pathlib import Path

_TRUE = {"1", "true", "yes", "on"}
_FALSE = {"0", "false", "no", "off"}


def parse_env(text: str) -> dict[str, str]:
    """Parse `.env` text into a dict.

    `KEY=value` per line; blank lines and lines starting with `#` are skipped;
    a leading `export ` is tolerated. One pair of matching outer quotes is
    removed. There are no inline comments: a `#` inside a value belongs to the
    value (passwords contain them).
    """
    out: dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].lstrip()
        key, sep, value = line.partition("=")
        key = key.strip()
        if not sep or not key:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        out[key] = value
    return out


class Env(dict):
    """Config values with typed getters that name the offending key."""

    def text(self, key: str, default: str = "") -> str:
        value = self.get(key)
        return default if value is None or value == "" else value

    def integer(self, key: str, default: int, lo: int | None = None,
                hi: int | None = None) -> int:
        raw = self.get(key)
        if raw is None or raw.strip() == "":
            return default
        try:
            value = _to_int(raw)
        except ValueError:
            raise ValueError(f"{key} must be a whole number, got {raw!r}") from None
        return _in_range(key, value, lo, hi)

    def number(self, key: str, default: float, lo: float | None = None,
               hi: float | None = None) -> float:
        raw = self.get(key)
        if raw is None or raw.strip() == "":
            return default
        try:
            value = float(raw.strip())
        except ValueError:
            raise ValueError(f"{key} must be a number, got {raw!r}") from None
        if value != value or value in (float("inf"), float("-inf")):
            raise ValueError(f"{key} must be a finite number, got {raw!r}")
        return _in_range(key, value, lo, hi)

    def flag(self, key: str, default: bool = False) -> bool:
        raw = self.get(key)
        if raw is None or raw.strip() == "":
            return default
        value = raw.strip().lower()
        if value in _TRUE:
            return True
        if value in _FALSE:
            return False
        raise ValueError(f"{key} must be 1/0, true/false, yes/no or on/off, got {raw!r}")

    def integer_list(self, key: str, default: list[int]) -> list[int]:
        raw = self.get(key)
        if raw is None or raw.strip() == "":
            return list(default)
        try:
            return [_to_int(part) for part in raw.split(",") if part.strip()]
        except ValueError:
            raise ValueError(
                f"{key} must be a comma-separated list of whole numbers, got {raw!r}"
            ) from None


def _to_int(raw: str) -> int:
    """Decimal (leading zeros allowed) or a prefixed literal such as 0x40."""
    text = raw.strip()
    try:
        return int(text, 10)
    except ValueError:
        return int(text, 0)


def _in_range(key, value, lo, hi):
    if lo is not None and value < lo:
        raise ValueError(f"{key} must be at least {lo}, got {value}")
    if hi is not None and value > hi:
        raise ValueError(f"{key} must be at most {hi}, got {value}")
    return value


def load_env(path: str | Path | None = None, environ=None,
             required: bool = False) -> Env:
    """Values from the file at `path`, overridden by the environment.

    A missing file is an error only when `required` (an explicit `--config`).
    `environ` defaults to `os.environ`; tests pass their own mapping.
    """
    values = Env()
    if path is not None:
        try:
            values.update(parse_env(Path(path).read_text(encoding="utf-8")))
        except FileNotFoundError:
            if required:
                raise ValueError(f"config file not found: {path}") from None
    values.update(os.environ if environ is None else environ)
    return values
