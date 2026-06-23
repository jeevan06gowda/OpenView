"""Security package for OpenView.

Provides JWT-based authentication, bcrypt password handling, role-based access
control and audit logging. All credentials come from the external YAML config
(never hardcoded), consistent with the rest of the application.
"""

from . import audit
from .auth import (
    AuthUser,
    Forbidden,
    NotAuthenticated,
    authenticate,
    client_ip,
    get_current_user,
    issue_token,
    require_role,
    resolve_user,
)
from .passwords import hash_password, verify_password
from .rate_limit import (
    RateLimiter,
    get_analysis_limiter,
    get_login_limiter,
    reset_rate_limits,
)
from .scan_lock import (
    ScanInProgress,
    cluster_scan_guard,
    is_scanning,
    reset_scan_locks,
)
from .tokens import TokenData, create_access_token, decode_access_token

__all__ = [
    "audit",
    "RateLimiter",
    "get_analysis_limiter",
    "get_login_limiter",
    "reset_rate_limits",
    "ScanInProgress",
    "cluster_scan_guard",
    "is_scanning",
    "reset_scan_locks",
    "AuthUser",
    "Forbidden",
    "NotAuthenticated",
    "authenticate",
    "client_ip",
    "get_current_user",
    "issue_token",
    "require_role",
    "resolve_user",
    "hash_password",
    "verify_password",
    "TokenData",
    "create_access_token",
    "decode_access_token",
]
