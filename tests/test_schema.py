"""Tests for topics, message shapes and the safety caps (V2, V14, V21, V22)."""

import pytest

from shared import animation, schema


def spec(primitive="rainbow", **params):
    return {"primitive": primitive, "params": params}


def step(duration=2.0, **cubes):
    return {"duration_s": duration,
            "cubes": {k.lstrip("c"): v for k, v in cubes.items()}}


def pattern(steps):
    return {"pattern_id": "p1", "pattern_hash": "h1", "steps": steps}


# ---- topics ----

def test_topics_follow_the_prefix():
    t = schema.topics("lichtfabriek/alkmaar")
    assert t.pattern_set == "lichtfabriek/alkmaar/pattern/set"
    assert t.sign_set == "lichtfabriek/alkmaar/sign/set"
    assert t.sign_schedule == "lichtfabriek/alkmaar/sign/schedule"
    assert t.status == "lichtfabriek/alkmaar/status"
    assert t.status not in t.inbound and len(t.inbound) == 3
    assert schema.topics().pattern_set == "lichtfabriek/pattern/set"


@pytest.mark.parametrize("bad", ["", "/x", "x/", "a//b", "a/+/b", "#", "a b",
                                 "$SYS", "x" * 65, None])
def test_bad_topic_prefix(bad):
    with pytest.raises(ValueError, match="MQTT_TOPIC_PREFIX"):
        schema.check_topic_prefix(bad)


# ---- params ----

def test_params_roundtrip_canonical():
    params = {"speed": 1, "brightness": 1, "offset": 0, "seed": 3,
              "colors": [[255, 0, 0], [0.5, 128.0, 255]]}
    out = schema.canonical_params("pulse", params)
    assert out == {"speed": 1.0, "brightness": 1.0, "offset": 0.0, "seed": 3,
                   "colors": [[255, 0, 0], [0.5, 128, 255]]}
    assert all(isinstance(out[k], float) for k in ("speed", "brightness", "offset"))
    assert out["colors"] is not params["colors"]
    assert schema.canonical_params("off", {}) == {}


@pytest.mark.parametrize("params", [
    {"speed": 0}, {"speed": -1}, {"speed": 3.01}, {"speed": 20}, {"speed": "1"},
    {"speed": True}, {"speed": None}, {"speed": float("nan")},
    {"speed": float("inf")}, {"speed": 10**400},
    {"brightness": 1.01}, {"brightness": -0.1}, {"brightness": [1]},
    {"offset": 1.5}, {"offset": -0.01},
    {"seed": 1.5}, {"seed": True}, {"seed": -1}, {"seed": 2**31}, {"seed": [1]},
    {"colors": []}, {"colors": "red"}, {"colors": [[1, 2]]}, {"colors": [[256, 0, 0]]},
    {"colors": [[-1, 0, 0]]}, {"colors": [["a", 0, 0]]}, {"colors": [[True, 0, 0]]},
    {"colors": [[0, 0, 0]] * 17}, {"colors": [[float("nan"), 0, 0]]},
    {"ttl": 60}, {"colour": [[1, 2, 3]]},
])
def test_bad_params_raise_value_error(params):
    with pytest.raises(ValueError):
        schema.canonical_params("pulse", params)


@pytest.mark.parametrize("params", ["x", None, 5, [1]])
def test_params_must_be_an_object(params):
    with pytest.raises(ValueError, match="params must be an object"):
        schema.canonical_params("pulse", params)


def test_speed_limit_is_the_slider_limit():
    """The server allowed speed 20 while the editor stopped at 3 (V14)."""
    assert schema.MAX_SPEED == animation.MAX_SPEED == 3.0
    schema.canonical_params("strobe", {"speed": 3})
    with pytest.raises(ValueError, match="speed"):
        schema.canonical_params("strobe", {"speed": 3.5})


def test_sine_needs_two_colors():
    with pytest.raises(ValueError, match="at least 2"):
        schema.canonical_params("sine", {"colors": [[255, 0, 0]]})
    schema.canonical_params("sine", {"colors": [[255, 0, 0], [0, 0, 255]]})
    schema.canonical_params("sine", {})


def test_unknown_primitive():
    with pytest.raises(ValueError, match="unknown primitive"):
        schema.canonical_params("sign", {})


# ---- steps ----

def test_steps_canonical_form_fills_in_all_cubes():
    steps = schema.canonical_steps([step(2, c0=spec("fire")), step(3, c1=None)])
    assert steps == [
        {"duration_s": 2.0, "cubes": {"0": {"primitive": "fire", "params": {}},
                                      "1": None, "2": None}},
        {"duration_s": 3.0, "cubes": {"0": None, "1": None, "2": None}},
    ]


def test_canonical_steps_are_stable():
    steps = schema.canonical_steps([step(2, c0=spec("pulse", speed=2, colors=[[1, 2, 3]]))])
    assert schema.canonical_steps(steps) == steps


@pytest.mark.parametrize("steps, message", [
    ([], "non-empty"),
    ("x", "non-empty"),
    ([step()] * 21, "too many"),
    ([step(0.1, c0=spec())], "duration_s"),
    ([step(601, c0=spec())], "duration_s"),
    ([step(10**400, c0=spec())], "duration_s"),
    ([step(float("nan"), c0=spec())], "duration_s"),
    ([step("5", c0=spec())], "duration_s"),
    ([step(300, c0=spec()), step(301, c0=spec())], "total sequence"),
    ([{"duration_s": 2}], "cubes must be an object"),
    ([{"duration_s": 2, "cubes": {}}], "empty"),
    ([{"duration_s": 2, "cubes": {"3": None}}], "unknown field"),
    ([{"duration_s": 2, "cubes": {"0": None}, "extra": 1}], "unknown field"),
    ([step(2, c0="rainbow")], "must be an object"),
    ([step(2, c0={"primitive": "nope"})], "unknown"),
    ([step(2, c0={"primitive": "rainbow", "parms": {}})], "unknown field"),
    ([step(2, c0=spec(speed=9))], "speed"),
    ([None], "must be an object"),
])
def test_bad_steps_raise_value_error(steps, message):
    with pytest.raises(ValueError, match=message):
        schema.canonical_steps(steps)


def test_step_with_missing_params_is_fine():
    steps = schema.canonical_steps([step(2, c0={"primitive": "rainbow"})])
    assert steps[0]["cubes"]["0"] == {"primitive": "rainbow", "params": {}}


def test_sequence_bounds():
    schema.canonical_steps([step(0.5, c0=spec())] * 20)
    schema.canonical_steps([step(300, c0=spec())] * 2)  # exactly 10 min


# ---- pattern messages ----

def test_pattern_message():
    out = schema.normalize_pattern(pattern([step(2, c0=spec("fire"))]))
    assert set(out) == {"pattern_id", "pattern_hash", "steps"}
    assert out["steps"][0]["cubes"]["0"]["primitive"] == "fire"


def test_legacy_single_primitive_becomes_one_step_for_all_cubes():
    out = schema.normalize_pattern({"pattern_id": "p", "pattern_hash": "h",
                                    "primitive": "rainbow", "params": {"speed": 1.0}})
    assert len(out["steps"]) == 1
    assert out["steps"][0]["duration_s"] == schema.LEGACY_STEP_DURATION
    assert {c["primitive"] for c in out["steps"][0]["cubes"].values()} == {"rainbow"}
    with pytest.raises(ValueError, match="at least 2"):
        schema.normalize_pattern({"pattern_id": "p", "pattern_hash": "h",
                                  "primitive": "sine",
                                  "params": {"colors": [[255, 0, 0]]}})


def test_default_show_message():
    assert schema.normalize_pattern({"default": True}) == {"default": True}
    for bad in ({"default": False}, {"default": 1}, {"default": True, "steps": []},
                {"default": "yes"}):
        with pytest.raises(ValueError, match="default"):
            schema.normalize_pattern(bad)


@pytest.mark.parametrize("mutate", [
    {"pattern_id": "has spaces"}, {"pattern_id": ""}, {"pattern_id": None},
    {"pattern_id": "x" * 65}, {"pattern_hash": ""}, {"pattern_hash": 5},
    {"meta": {"creator": "bob"}},  # V19: nothing personal fits in a payload
    {"ttl": 60}, {"primitive": "rainbow"},
])
def test_bad_pattern_messages(mutate):
    msg = pattern([step(2, c0=spec())])
    msg.update(mutate)
    with pytest.raises(ValueError):
        schema.normalize_pattern(msg)


@pytest.mark.parametrize("msg", [None, [], "x", 5, {}])
def test_pattern_message_must_be_a_pattern(msg):
    with pytest.raises(ValueError):
        schema.normalize_pattern(msg)


def test_pattern_hash_is_a_content_hash():
    a = schema.canonical_steps([step(2, c0=spec("pulse", speed=2))])
    b = schema.canonical_steps([step(2.0, c0=spec("pulse", speed=2.0), c1=None)])
    c = schema.canonical_steps([step(2, c0=spec("pulse", speed=2.5))])
    assert schema.pattern_hash(a) == schema.pattern_hash(b)
    assert schema.pattern_hash(a) != schema.pattern_hash(c)
    assert len(schema.pattern_hash(a)) == 16
    schema.normalize_pattern({"pattern_id": "p", "pattern_hash": schema.pattern_hash(a),
                              "steps": a})


def test_primitive_set_matches_the_table():
    assert schema.PRIMITIVES == set(animation.PRIMITIVES)
    assert {"rainbow", "pulse", "fade", "chase", "holiday", "off", "random", "fire",
            "sparkle", "huesweep", "sine", "strobe", "police", "knight",
            "static"} == schema.PRIMITIVES


# ---- sign ----

def test_sign_set():
    assert schema.validate_sign_set({"on": True}) == {"on": True}
    for bad in ({"on": "yes"}, {"on": 1}, {}, {"on": True, "until": 5}, None):
        with pytest.raises(ValueError):
            schema.validate_sign_set(bad)


def test_sign_schedule():
    good = {"enabled": True, "start": "18:00", "stop": "23:00"}
    assert schema.validate_sign_schedule({"schedule": good}) == {"schedule": good}
    assert schema.canonical_schedule({"start": "00:00", "stop": "23:59"}) == {
        "enabled": True, "start": "00:00", "stop": "23:59"}


@pytest.mark.parametrize("schedule", [
    None, [], {"start": "18:00"}, {"start": "18-00", "stop": "23:00"},
    {"start": "24:00", "stop": "23:00"}, {"start": "18:60", "stop": "23:00"},
    {"start": "8:00", "stop": "23:00"}, {"start": 18, "stop": "23:00"},
    {"start": "18:00", "stop": "23:00", "enabled": "yes"},
    {"start": "18:00", "stop": "23:00", "days": [1]},
])
def test_bad_sign_schedule(schedule):
    with pytest.raises(ValueError):
        schema.validate_sign_schedule({"schedule": schedule})
