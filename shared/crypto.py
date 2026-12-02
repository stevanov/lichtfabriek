"""Lichtfabriek payload crypto: one authenticated envelope for every message.

Envelope v2:

    version(1)=2 | key_id_len(1) | key_id | counter(8, big-endian)
        | nonce(12) | ciphertext + tag(16)

Cipher: ChaCha20-Poly1305 (IETF) with a random nonce (V9). PyNaCl is the
preferred backend; `cryptography` provides the same cipher where PyNaCl is
missing, so both ends always interoperate. The topic and the whole header
(version, key_id, counter) are bound as associated data: nothing in an
envelope can be changed or moved to another topic without the key.

Replay protection (V13) is the counter alone: a receiver accepts a counter
only when it is above the last one it accepted on that topic. The sender
takes its counter from its clock in microseconds (`next_counter`), so a
sender that lost its state still counts above everything it sent before. The
receiver never compares against its own clock, which a Pi without an RTC
cannot trust.

An envelope that is not accepted raises `Reject`. Its subclasses tell the two
ways in which a console and a Pi can fail to match: `OtherFormat` (the sender
runs another release) and `UnknownKey` / `NotAuthentic` (another key).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import time
from dataclasses import dataclass

ENVELOPE_VERSION = 2
# The first byte of every envelope, in every release, is its format version,
# and versions stay below 32. Text and JSON start at 32 or above, so junk on
# a public broker is not taken for a message from another release.
MAX_ENVELOPE_VERSION = 31
MIN_KEY_LENGTH = 32
MAX_COUNTER = 2**63 - 1
# Counter ticks per second of the sender's clock. Microseconds, not
# milliseconds: a burst of messages moves the counter one tick each, and it
# must not get ahead of the clock, or a sender that then lost its state would
# start below what it already sent. A million messages a second will not
# happen.
TICKS_PER_SECOND = 1_000_000

_NONCE_BYTES = 12
_TAG_BYTES = 16
_AAD_LABEL = b"lichtfabriek-v2"
_KDF_LABEL = b"lichtfabriek payload key v2\x00"
_KEY_ID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,32}$")
_MIN_ENVELOPE = 2 + 1 + 8 + _NONCE_BYTES + _TAG_BYTES


def _load_backends() -> dict:
    """name -> (encrypt, decrypt), each taking (key, nonce, data, aad)."""
    found = {}
    try:
        from nacl.bindings import (
            crypto_aead_chacha20poly1305_ietf_decrypt as nacl_decrypt,
            crypto_aead_chacha20poly1305_ietf_encrypt as nacl_encrypt,
        )

        found["pynacl"] = (
            lambda key, nonce, data, aad: nacl_encrypt(data, aad, nonce, key),
            lambda key, nonce, data, aad: nacl_decrypt(data, aad, nonce, key),
        )
    except ImportError:
        pass
    try:
        from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305

        found["cryptography"] = (
            lambda key, nonce, data, aad: ChaCha20Poly1305(key).encrypt(nonce, data, aad),
            lambda key, nonce, data, aad: ChaCha20Poly1305(key).decrypt(nonce, data, aad),
        )
    except ImportError:
        pass
    return found


BACKENDS = _load_backends()
if not BACKENDS:
    raise ImportError(
        "payload crypto needs PyNaCl (python3-nacl) or the cryptography package")
BACKEND = "pynacl" if "pynacl" in BACKENDS else next(iter(BACKENDS))


class Reject(Exception):
    """Envelope rejected (malformed, unknown key, bad auth, replay)."""


class OtherFormat(Reject):
    """An envelope in another format version: its sender runs another
    release. Read from one unauthenticated byte, so a hint, not a fact."""

    def __init__(self, version: int):
        super().__init__(f"envelope version {version}, this is version "
                         f"{ENVELOPE_VERSION}: the sender runs another release")
        self.version = version


class UnknownKey(Reject):
    """The envelope names a key id this receiver has no key for."""

    def __init__(self, key_id: str):
        super().__init__(f"unknown key_id {key_id!r}")
        self.key_id = key_id


class NotAuthentic(Reject):
    """The seal does not verify: sealed with another key or for another
    topic, or changed on the way."""

    def __init__(self):
        super().__init__("authentication failed")


class Replay(Reject):
    """An authentic envelope whose counter is not above the last accepted one."""

    def __init__(self, counter: int, last: int):
        super().__init__(f"replay: counter {counter} is not above {last}")
        self.counter = counter
        self.last = last


@dataclass(frozen=True)
class PayloadAuth:
    """An authenticated message."""

    message: dict
    counter: int
    key_id: str

    @property
    def issued_at(self) -> float:
        """Sender's clock when the message was sealed (seconds since epoch)."""
        return self.counter / TICKS_PER_SECOND


def new_key() -> str:
    """A fresh random shared key for `.env` (base64 of 32 random bytes)."""
    return base64.b64encode(os.urandom(32)).decode()


def check_key(secret: str, name: str = "PAYLOAD_KEY") -> None:
    """Refuse a missing or guessable shared key. Raises ValueError.

    The broker is public: anyone can record traffic and try keys offline, so
    the key has to be long and random, not a word or a placeholder.
    """
    if not secret:
        raise ValueError(f"{name} is required (generate one: python -m kubusd keygen)")
    if len(secret) < MIN_KEY_LENGTH or len(set(secret)) < 12:
        raise ValueError(
            f"{name} is too weak: use a generated key of at least "
            f"{MIN_KEY_LENGTH} random characters (python -m kubusd keygen)")


def check_key_id(key_id: str, name: str = "KEY_ID") -> None:
    if not isinstance(key_id, str) or not _KEY_ID_RE.match(key_id):
        raise ValueError(
            f"{name} must be 1-32 characters from A-Z a-z 0-9 _ . -, got {key_id!r}")


def derive_key(secret: str, key_id: str) -> bytes:
    """The 32-byte cipher key for one (shared secret, key_id) pair."""
    return hmac.new(secret.encode(), _KDF_LABEL + key_id.encode(),
                    hashlib.sha256).digest()


def next_counter(last: int | None, now: float | None = None) -> int:
    """The next message counter: the clock in microseconds, never going back.

    `last` is the previous counter this sender used (None when it has none).
    """
    ticks = int((time.time() if now is None else now) * TICKS_PER_SECOND)
    return max(ticks, (-1 if last is None else last) + 1)


def _aad(topic: str, header: bytes) -> bytes:
    topic_bytes = topic.encode()
    return _AAD_LABEL + len(topic_bytes).to_bytes(2, "big") + topic_bytes + header


def seal(topic: str, message: dict, secret: str, key_id: str,
         counter: int) -> bytes:
    """Seal `message` for `topic`. Returns the envelope bytes."""
    check_key_id(key_id, "key_id")
    if not isinstance(counter, int) or not 0 <= counter <= MAX_COUNTER:
        raise ValueError(f"counter out of range: {counter!r}")
    key_id_bytes = key_id.encode()
    header = (bytes([ENVELOPE_VERSION, len(key_id_bytes)]) + key_id_bytes
              + counter.to_bytes(8, "big"))
    plaintext = json.dumps(message, separators=(",", ":"),
                           allow_nan=False).encode()
    nonce = os.urandom(_NONCE_BYTES)
    encrypt = BACKENDS[BACKEND][0]
    return header + nonce + encrypt(
        derive_key(secret, key_id), nonce, plaintext, _aad(topic, header))


def _no_constants(name: str):
    raise ValueError(f"{name} is not valid JSON")


def open_envelope(topic: str, envelope: bytes, keys: dict[str, str],
                  last_counter: int = -1) -> PayloadAuth:
    """Authenticate and decrypt an envelope received on `topic`.

    `keys` maps each accepted key_id to its shared secret. `last_counter` is
    the last counter accepted on this topic. Raises Reject (Replay for an
    authentic but old message).
    """
    if len(envelope) < _MIN_ENVELOPE:
        raise Reject("envelope too short")
    version = envelope[0]
    if version != ENVELOPE_VERSION:
        if 0 < version <= MAX_ENVELOPE_VERSION:
            raise OtherFormat(version)
        raise Reject("not an envelope")
    key_id_len = envelope[1]
    header_len = 2 + key_id_len + 8
    if key_id_len == 0 or len(envelope) < header_len + _NONCE_BYTES + _TAG_BYTES:
        raise Reject("malformed envelope header")
    try:
        key_id = envelope[2:2 + key_id_len].decode()
    except UnicodeDecodeError:
        raise Reject("key_id is not valid UTF-8") from None
    secret = keys.get(key_id)
    if secret is None:
        raise UnknownKey(key_id)
    header = bytes(envelope[:header_len])
    counter = int.from_bytes(header[-8:], "big")
    nonce = bytes(envelope[header_len:header_len + _NONCE_BYTES])
    ciphertext = bytes(envelope[header_len + _NONCE_BYTES:])
    decrypt = BACKENDS[BACKEND][1]
    try:
        plaintext = decrypt(derive_key(secret, key_id), nonce, ciphertext,
                            _aad(topic, header))
    except Exception:
        raise NotAuthentic() from None
    if counter <= last_counter:
        raise Replay(counter, last_counter)
    try:
        message = json.loads(plaintext.decode(), parse_constant=_no_constants)
    except (ValueError, UnicodeDecodeError, RecursionError):
        raise Reject("payload is not valid JSON") from None
    if not isinstance(message, dict):
        raise Reject("payload is not a JSON object")
    return PayloadAuth(message=message, counter=counter, key_id=key_id)
