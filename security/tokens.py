"""JWT creation and verification.

Tokens are signed with the HMAC secret from the security config and carry the
username (``sub``) and ``role``. On every request the token is verified *and*
the user is re-looked-up in the config, so removing/disabling a user takes
effect immediately even while old tokens are still unexpired.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Optional

import jwt
from pydantic import BaseModel

from config import SecurityConfig


class TokenData(BaseModel):
    """Decoded, validated JWT claims we care about."""

    username: str
    role: Optional[str] = None


def create_access_token(
    username: str, role: str, security: SecurityConfig
) -> str:
    """Create a signed JWT for ``username`` with ``role``."""
    now = datetime.now(timezone.utc)
    expire = now + timedelta(minutes=security.access_token_expire_minutes)
    payload = {
        "sub": username,
        "role": role,
        "iat": int(now.timestamp()),
        "exp": int(expire.timestamp()),
    }
    return jwt.encode(payload, security.secret_key, algorithm=security.algorithm)


def decode_access_token(
    token: str, security: SecurityConfig
) -> Optional[TokenData]:
    """Verify ``token`` and return its claims, or ``None`` if invalid/expired."""
    if not token or not security.secret_key:
        return None
    try:
        payload = jwt.decode(
            token, security.secret_key, algorithms=[security.algorithm]
        )
    except jwt.PyJWTError:
        return None
    username = payload.get("sub")
    if not username:
        return None
    return TokenData(username=username, role=payload.get("role"))
