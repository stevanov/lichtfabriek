"""Password hashing for console accounts.

PBKDF2-HMAC-SHA256 from the standard library. The parameters are stored with
every hash (`pbkdf2_sha256$<iterations>$<salt>$<hash>`), so the work factor
can be raised later and old hashes still verify; `needs_rehash` tells when a
stored hash should be replaced at the next successful login.
"""

from __future__ import annotations

import hashlib
import secrets

ALGORITHM = "pbkdf2_sha256"
ITERATIONS = 600_000
LEGACY_ITERATIONS = 100_000  # alpha releases: bare hex hash + separate salt column
MAX_PASSWORD_LENGTH = 256
MIN_PASSWORD_LENGTH = 8


def _derive(password: str, salt: bytes, iterations: int) -> str:
    return hashlib.pbkdf2_hmac("sha256", password.encode(), salt, iterations).hex()


def hash_password(password: str, iterations: int = ITERATIONS) -> str:
    salt = secrets.token_bytes(16)
    return f"{ALGORITHM}${iterations}${salt.hex()}${_derive(password, salt, iterations)}"


def verify_password(password: str, stored: str, legacy_salt: str = "") -> bool:
    """Check `password` against a stored hash (current or alpha format)."""
    try:
        if stored.startswith(ALGORITHM + "$"):
            _, iterations, salt, expected = stored.split("$")
            actual = _derive(password, bytes.fromhex(salt), int(iterations))
        else:
            expected = stored
            actual = _derive(password, bytes.fromhex(legacy_salt), LEGACY_ITERATIONS)
    except (ValueError, TypeError):
        return False
    return secrets.compare_digest(actual, expected)


def needs_rehash(stored: str, iterations: int = ITERATIONS) -> bool:
    if not stored.startswith(ALGORITHM + "$"):
        return True
    try:
        return int(stored.split("$")[1]) != iterations
    except (ValueError, IndexError):
        return True
