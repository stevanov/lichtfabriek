"""Tests for the payload envelope (V9, V12, V13)."""

import json

import pytest

from shared import crypto

TOPIC = "lichtfabriek/pattern/set"
SECRET = crypto.new_key()
KEYS = {"k1": SECRET}


def seal(message=None, counter=1, topic=TOPIC, secret=SECRET, key_id="k1"):
    return crypto.seal(topic, {"a": 1} if message is None else message,
                       secret, key_id, counter)


def test_roundtrip():
    auth = crypto.open_envelope(TOPIC, seal(counter=1), KEYS, last_counter=0)
    assert auth.message == {"a": 1}
    assert auth.counter == 1
    assert auth.key_id == "k1"


def test_wrong_topic_rejected():
    with pytest.raises(crypto.Reject, match="authentication"):
        crypto.open_envelope("lichtfabriek/sign/set", seal(), KEYS)


def test_wrong_key_rejected():
    with pytest.raises(crypto.Reject, match="authentication"):
        crypto.open_envelope(TOPIC, seal(), {"k1": crypto.new_key()})


def test_unknown_key_id_rejected_before_any_crypto():
    env = seal(key_id="k2")
    with pytest.raises(crypto.Reject, match="unknown key_id"):
        crypto.open_envelope(TOPIC, env, KEYS)
    # with the key added (rotation) it opens
    assert crypto.open_envelope(TOPIC, env, {"k1": SECRET, "k2": SECRET}).key_id == "k2"


def test_replay_rejected_and_carries_the_counters():
    env = seal(counter=5)
    crypto.open_envelope(TOPIC, env, KEYS, last_counter=4)
    with pytest.raises(crypto.Replay) as info:
        crypto.open_envelope(TOPIC, env, KEYS, last_counter=5)
    assert (info.value.counter, info.value.last) == (5, 5)
    assert isinstance(info.value, crypto.Reject)


def test_forged_message_is_never_reported_as_a_replay():
    """Authentication comes first: only an authentic message can be 'old'."""
    env = bytearray(seal(counter=1))
    env[-1] ^= 1
    with pytest.raises(crypto.Reject) as info:
        crypto.open_envelope(TOPIC, bytes(env), KEYS, last_counter=10**15)
    assert not isinstance(info.value, crypto.Replay)


def test_every_byte_is_authenticated():
    """Flipping any single byte (version, key_id, counter, nonce, ciphertext,
    tag) must be detected. v1 left the timestamp outside the authenticated
    data, so anyone could rewrite it."""
    env = seal(counter=1234567890123)
    for i in range(len(env)):
        tampered = bytearray(env)
        tampered[i] ^= 0x01
        with pytest.raises(crypto.Reject):
            crypto.open_envelope(TOPIC, bytes(tampered), KEYS)


def test_counter_cannot_be_raised_by_a_third_party():
    env = bytearray(seal(counter=7))
    offset = 2 + len("k1")
    env[offset:offset + 8] = (10**12).to_bytes(8, "big")
    with pytest.raises(crypto.Reject, match="authentication"):
        crypto.open_envelope(TOPIC, bytes(env), KEYS, last_counter=7)


@pytest.mark.parametrize("garbage", [
    b"", b"\x02", b"\x02\x02k1", b"\x01" + b"x" * 80, b"\x02\x00" + b"x" * 80,
    b"\x02\xff" + b"x" * 80, b"\x02\x02\xff\xfe" + b"x" * 80, b"x" * 9000,
])
def test_malformed_envelopes_are_rejected_cleanly(garbage):
    with pytest.raises(crypto.Reject):
        crypto.open_envelope(TOPIC, garbage, KEYS)


def test_a_reject_says_in_which_way_the_two_sides_differ():
    """What lets a receiver tell a sender on another release, or with
    another key, from noise."""
    env = seal()
    for other in (1, 3, crypto.MAX_ENVELOPE_VERSION):       # 1 = the alpha releases
        with pytest.raises(crypto.OtherFormat) as info:
            crypto.open_envelope(TOPIC, bytes([other]) + env[1:], KEYS)
        assert info.value.version == other
        assert f"version {other}" in str(info.value) and "another release" in str(info.value)
    with pytest.raises(crypto.UnknownKey) as info:
        crypto.open_envelope(TOPIC, seal(key_id="k2"), KEYS)
    assert info.value.key_id == "k2"
    for keys, topic in (({"k1": crypto.new_key()}, TOPIC), (KEYS, "lichtfabriek/sign/set")):
        with pytest.raises(crypto.NotAuthentic):
            crypto.open_envelope(topic, env, keys)
    for kind in (crypto.OtherFormat, crypto.UnknownKey, crypto.NotAuthentic, crypto.Replay):
        assert issubclass(kind, crypto.Reject), "one 'except Reject' still catches all"


def test_junk_is_not_taken_for_another_release():
    """A format version is a small number; text and JSON start at 32."""
    assert 0 < crypto.ENVELOPE_VERSION <= crypto.MAX_ENVELOPE_VERSION < 32
    for junk in (b'{"v": 3, "pad": "' + b"x" * 60 + b'"}', b"hello " * 20, bytes(80),
                 bytes([crypto.MAX_ENVELOPE_VERSION + 1]) + b"x" * 80, b"\xff" * 80):
        with pytest.raises(crypto.Reject) as info:
            crypto.open_envelope(TOPIC, junk, KEYS)
        assert type(info.value) is crypto.Reject, junk[:12]


def test_payload_must_be_a_json_object_without_nan():
    import os

    for message in ([1, 2], "text", 5):
        env = crypto.seal(TOPIC, message, SECRET, "k1", 1)
        with pytest.raises(crypto.Reject, match="object"):
            crypto.open_envelope(TOPIC, env, KEYS)
    with pytest.raises(ValueError):
        crypto.seal(TOPIC, {"x": float("nan")}, SECRET, "k1", 1)
    # NaN smuggled in by a sender that does not check
    header = bytes([2, 2]) + b"k1" + (1).to_bytes(8, "big")
    nonce = os.urandom(12)
    body = crypto.BACKENDS[crypto.BACKEND][0](
        crypto.derive_key(SECRET, "k1"), nonce, b'{"x": NaN}',
        crypto._aad(TOPIC, header))
    with pytest.raises(crypto.Reject, match="JSON"):
        crypto.open_envelope(TOPIC, header + nonce + body, KEYS)


def test_key_id_rules():
    for bad in ("", "sleutel-é", "has space", "x" * 33):
        with pytest.raises(ValueError):
            crypto.seal(TOPIC, {}, SECRET, bad, 1)
        with pytest.raises(ValueError):
            crypto.check_key_id(bad)
    crypto.check_key_id("site-2026.v2_a")


def test_counter_range():
    for bad in (-1, 2**63, 1.5, "1"):
        with pytest.raises(ValueError):
            crypto.seal(TOPIC, {}, SECRET, "k1", bad)
    env = crypto.seal(TOPIC, {}, SECRET, "k1", crypto.MAX_COUNTER)
    assert crypto.open_envelope(TOPIC, env, KEYS).counter == crypto.MAX_COUNTER


def test_next_counter_follows_the_clock_and_never_goes_back():
    assert crypto.TICKS_PER_SECOND == 1_000_000
    assert crypto.next_counter(None, now=1000.0) == 1_000_000_000
    assert crypto.next_counter(5, now=1000.0) == 1_000_000_000
    # the clock stepped back, or two messages in the same microsecond
    assert crypto.next_counter(1_000_000_000, now=1000.0) == 1_000_000_001
    assert crypto.next_counter(2_000_000_000, now=1000.0) == 2_000_000_001


def test_a_burst_does_not_run_the_counter_ahead_of_the_clock():
    """With millisecond ticks, 400 messages in 200 ms left the counter 200 ms
    in the future: a sender that then lost its state restarted below it and
    was refused as a replay. (Found by CI: only a fast disk is quick enough.)"""
    start, counter = 1_800_000_000.0, None
    for i in range(400):                                  # 2000 messages a second
        counter = crypto.next_counter(counter, now=start + i * 0.0005)
    burst_end = start + 400 * 0.0005
    assert counter <= burst_end * crypto.TICKS_PER_SECOND, "never ahead of the clock"
    assert crypto.next_counter(None, now=burst_end + 0.001) > counter


def test_a_sender_that_lost_its_state_is_still_accepted():
    """The blocker this replaces: a console with a fresh database used to
    restart at counter 1 and was rejected by a Pi that had seen counter 400."""
    seen_by_pi = crypto.next_counter(None, now=1_800_000_000.0)
    fresh_console = crypto.next_counter(None, now=1_800_000_060.0)
    env = seal(counter=fresh_console)
    assert crypto.open_envelope(TOPIC, env, KEYS, last_counter=seen_by_pi)


def test_issued_at_is_the_senders_clock():
    counter = crypto.next_counter(None, now=1_800_000_000.25)
    auth = crypto.open_envelope(TOPIC, seal(counter=counter), KEYS)
    assert auth.issued_at == pytest.approx(1_800_000_000.25)


def test_weak_keys_are_refused():
    for weak in ("", "x", "test-key", "k" * 44, "change-me", "password123",
                 "abcabcabcabcabcabcabcabcabcabcabcabc"):
        with pytest.raises(ValueError):
            crypto.check_key(weak)
    crypto.check_key(crypto.new_key())
    crypto.check_key("9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08")


def test_new_keys_are_random_and_long():
    keys = {crypto.new_key() for _ in range(20)}
    assert len(keys) == 20
    assert all(len(k) == 44 for k in keys)


def test_envelope_layout_is_stable():
    """The wire format is a contract between console and Pi releases."""
    env = seal(message={"on": True}, counter=258, key_id="k1")
    assert env[0] == 2 and env[1] == 2 and env[2:4] == b"k1"
    assert int.from_bytes(env[4:12], "big") == 258
    plaintext = json.dumps({"on": True}, separators=(",", ":"))
    assert len(env) == 12 + 12 + len(plaintext) + 16


@pytest.mark.skipif(len(crypto.BACKENDS) < 2,
                    reason="needs both PyNaCl and cryptography")
def test_backends_interoperate(monkeypatch):
    for sealer in crypto.BACKENDS:
        for opener in crypto.BACKENDS:
            monkeypatch.setattr(crypto, "BACKEND", sealer)
            env = seal(counter=9)
            monkeypatch.setattr(crypto, "BACKEND", opener)
            assert crypto.open_envelope(TOPIC, env, KEYS).message == {"a": 1}
