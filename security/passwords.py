"""Password hashing helpers built on bcrypt.

Plaintext passwords are never stored or logged. The config file holds only
bcrypt hashes; this module hashes new passwords and verifies login attempts.
"""

from __future__ import annotations

import bcrypt

# bcrypt operates on bytes and silently truncates input beyond 72 bytes, so we
# guard against that explicitly.
_MAX_PASSWORD_BYTES = 72


def hash_password(password: str) -> str:
    """Return a bcrypt hash for ``password`` (cost factor 12)."""
    pw = _encode(password)
    return bcrypt.hashpw(pw, bcrypt.gensalt(rounds=12)).decode("utf-8")


def verify_password(password: str, password_hash: str) -> bool:
    """Return True if ``password`` matches the stored bcrypt ``password_hash``.

    Never raises on malformed input — a bad hash simply fails verification,
    which keeps the login path robust against misconfiguration.
    """

    if not password_hash:
        return False
    try:
        return bcrypt.checkpw(_encode(password), password_hash.encode("utf-8"))
    except (ValueError, TypeError):
        return False


def _encode(password: str) -> bytes:
    pw = (password or "").encode("utf-8")
    if len(pw) > _MAX_PASSWORD_BYTES:
        pw = pw[:_MAX_PASSWORD_BYTES]
    return pw
