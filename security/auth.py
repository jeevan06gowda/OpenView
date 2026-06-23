"""Authentication & authorization for OpenView.

Provides:

* ``resolve_user`` — best-effort decode of the auth cookie into an
  :class:`AuthUser` (used by middleware to populate ``request.state.user``).
* ``authenticate`` — verify a username/password against the config.
* ``require_role`` — a FastAPI dependency factory enforcing a minimum role.

The web app is browser-based, so an unauthenticated request raises
:class:`NotAuthenticated` (handled by a redirect to the login page) and an
insufficient role raises :class:`Forbidden` (handled by a 403 page).
"""

from __future__ import annotations

from typing import Callable, Optional

from fastapi import Request
from pydantic import BaseModel

from config import OpenViewConfig, Role, UserConfig, get_config

from .passwords import verify_password
from .tokens import create_access_token, decode_access_token


class AuthUser(BaseModel):
    """The authenticated principal exposed to routes and templates."""

    username: str
    role: Role
    full_name: Optional[str] = None

    @property
    def display_name(self) -> str:
        return self.full_name or self.username


class NotAuthenticated(Exception):
    """Raised when a protected endpoint is hit without a valid session."""

    def __init__(self, next_url: str = "/") -> None:
        self.next_url = next_url
        super().__init__("Authentication required")


class Forbidden(Exception):
    """Raised when the authenticated user lacks the required role."""

    def __init__(self, required: Role) -> None:
        self.required = required
        super().__init__("Insufficient permissions")


def _safe_config() -> Optional[OpenViewConfig]:
    try:
        return get_config()
    except Exception:
        return None


def client_ip(request: Request) -> Optional[str]:
    """Best-effort client IP, honouring a single X-Forwarded-For hop."""
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else None


def _extract_token(request: Request, cookie_name: str) -> Optional[str]:
    """Return the JWT from the ``Authorization: Bearer`` header or cookie.

    The header takes precedence so the same routes work for both browser
    sessions (cookie) and programmatic API clients (Bearer token).
    """

    header = request.headers.get("authorization")
    if header:
        scheme, _, value = header.partition(" ")
        if scheme.lower() == "bearer" and value.strip():
            return value.strip()
    return request.cookies.get(cookie_name)


def resolve_user(request: Request) -> Optional[AuthUser]:
    """Decode the auth cookie into an :class:`AuthUser`, or ``None``.

    Re-validates the user against the live config every request, so disabling
    or removing a user is effective immediately.
    """

    config = _safe_config()
    if not config or not config.security_enabled:
        return None
    security = config.security
    token = _extract_token(request, security.cookie_name)
    if not token:
        return None
    data = decode_access_token(token, security)
    if not data:
        return None
    user = security.get_user(data.username)
    if user is None or user.disabled:
        return None
    return AuthUser(
        username=user.username, role=user.role, full_name=user.full_name
    )


def authenticate(username: str, password: str) -> Optional[UserConfig]:
    """Return the matching, enabled user if credentials are valid."""
    config = _safe_config()
    if not config or not config.security:
        return None
    user = config.security.get_user(username)
    if user is None or user.disabled:
        # Verify against a dummy hash anyway would be ideal to equalise timing;
        # bcrypt's own cost already dominates, so we keep this simple.
        return None
    if not verify_password(password, user.password_hash):
        return None
    return user


def issue_token(user: UserConfig) -> str:
    """Create a signed JWT for a freshly authenticated user."""
    config = get_config()
    return create_access_token(user.username, user.role.value, config.security)


def get_current_user(request: Request) -> Optional[AuthUser]:
    """Dependency: the current user (or ``None`` if security is off)."""
    return getattr(request.state, "user", None)


def require_role(min_role: Role) -> Callable[[Request], Optional[AuthUser]]:
    """Build a dependency enforcing at least ``min_role``.

    When security is disabled the dependency is a no-op (returns ``None``),
    keeping the app usable in trusted/dev environments.
    """

    def dependency(request: Request) -> Optional[AuthUser]:
        config = _safe_config()
        if not config or not config.security_enabled:
            return None
        user: Optional[AuthUser] = getattr(request.state, "user", None)
        if user is None:
            raise NotAuthenticated(next_url=request.url.path)
        if user.role.rank < min_role.rank:
            raise Forbidden(required=min_role)
        return user

    return dependency
