"""Tests for the shared .env reader."""

import pytest

from shared.envfile import Env, load_env, parse_env


def test_parse_basics():
    env = parse_env(
        "# comment\n"
        "\n"
        "PLAIN=value\n"
        "  SPACED = padded value  \n"
        "export EXPORTED=yes\n"
        "EMPTY=\n"
        "no equals sign\n"
        "=no key\n")
    assert env == {"PLAIN": "value", "SPACED": "padded value",
                   "EXPORTED": "yes", "EMPTY": ""}


def test_quotes_and_special_characters():
    env = parse_env(
        "JSON='{\"enabled\": true, \"start\": \"18:00\"}'\n"
        'DOUBLE="two words"\n'
        "HASH=pa#ss=word\n"       # no inline comments, '=' allowed in values
        "KEY=abc+/def==\n"        # base64 padding survives
        "ODD='unbalanced\n")
    assert env["JSON"] == '{"enabled": true, "start": "18:00"}'
    assert env["DOUBLE"] == "two words"
    assert env["HASH"] == "pa#ss=word"
    assert env["KEY"] == "abc+/def=="
    assert env["ODD"] == "'unbalanced"


def test_environment_overrides_file_and_nothing_leaks(tmp_path, monkeypatch):
    import os

    path = tmp_path / "x.env"
    path.write_text("A=file\nB=file\n")
    monkeypatch.setenv("B", "environment")
    env = load_env(path)
    assert env["A"] == "file" and env["B"] == "environment"
    assert "A" not in os.environ, "loading must not write to os.environ"
    # an explicit mapping replaces os.environ entirely
    assert load_env(path, environ={})["B"] == "file"


def test_missing_file(tmp_path):
    assert load_env(tmp_path / "nope.env", environ={}) == {}
    with pytest.raises(ValueError, match="not found"):
        load_env(tmp_path / "nope.env", environ={}, required=True)


def test_typed_getters():
    env = Env({"PORT": " 1883 ", "ADDR": "0x40", "PINS": "05, 6,0x10", "ON": "Yes",
               "OFF": "0", "GAMMA": "2.2", "BLANK": "  "})
    assert env.integer("PORT", 1) == 1883
    assert env.integer("ADDR", 0) == 0x40
    assert env.integer_list("PINS", []) == [5, 6, 16]
    assert env.flag("ON") is True and env.flag("OFF", True) is False
    assert env.number("GAMMA", 1.0) == 2.2
    assert env.integer("BLANK", 7) == 7 and env.integer("MISSING", 9) == 9
    assert env.text("BLANK", "d") == "  " and env.text("MISSING", "d") == "d"


@pytest.mark.parametrize("call, key", [
    (lambda e: e.integer("PORT", 1), "PORT"),
    (lambda e: e.number("GAMMA", 1.0), "GAMMA"),
    (lambda e: e.number("INF", 1.0), "INF"),
    (lambda e: e.flag("FLAG"), "FLAG"),
    (lambda e: e.integer_list("PINS", []), "PINS"),
    (lambda e: e.integer("BIG", 1, hi=10), "BIG"),
    (lambda e: e.integer("NEG", 1, lo=0), "NEG"),
])
def test_bad_values_name_the_key(call, key):
    env = Env({"PORT": "mqtt", "GAMMA": "bright", "INF": "inf", "FLAG": "maybe",
               "PINS": "1,two,3", "BIG": "11", "NEG": "-1"})
    with pytest.raises(ValueError, match=key):
        call(env)
