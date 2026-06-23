"""YAML configuration loader for OpenView.

This module is the single source of truth for cluster connection details.
The application code never hardcodes hostnames, credentials, certificates or
any environment-specific values: it always asks this loader for them.

Design goals
------------
* Generic: the same image works for any Elasticsearch environment by only
  swapping the YAML file.
* Safe: secrets can be injected via environment variables using ``${VAR}``
  placeholders so they never have to live in the YAML file itself.
* Validated: the YAML is parsed into typed Pydantic models so the rest of the
  app receives well-formed, predictable data.
"""

from __future__ import annotations

import os
import re
from enum import Enum
from functools import lru_cache
from pathlib import Path
from typing import List, Optional

import yaml
from pydantic import (
    BaseModel,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

from .secrets import resolve_secrets

# Path to the YAML file. Overridable via env var so the Docker image stays
# generic and the operator decides where the mounted config lives.
DEFAULT_CONFIG_PATH = Path(
    os.environ.get("OPENVIEW_CONFIG", "config/clusters.yaml")
)


class ConfigError(RuntimeError):
    """Raised when the configuration file is missing or invalid."""


class ClusterAuth(BaseModel):
    """Authentication block for a cluster.

    All fields are optional so the app supports anonymous clusters, basic
    auth and API-key auth without any of them being mandatory.
    """

    type: str = Field(
        default="none",
        description="Auth scheme: 'none', 'basic' or 'api_key'.",
    )
    username: Optional[str] = Field(default=None, description="Basic-auth user.")
    password: Optional[str] = Field(default=None, description="Basic-auth password.")
    api_key: Optional[str] = Field(default=None, description="Base64 API key.")

    @field_validator("type")
    @classmethod
    def _normalise_type(cls, value: str) -> str:
        value = (value or "none").strip().lower()
        allowed = {"none", "basic", "api_key"}
        if value not in allowed:
            raise ValueError(f"auth.type must be one of {sorted(allowed)}")
        return value


class ClusterTLS(BaseModel):
    """TLS settings for talking to a cluster over HTTPS."""

    verify: bool = Field(
        default=True,
        description="Whether to verify the server certificate.",
    )
    ca_cert: Optional[str] = Field(
        default=None,
        description="Path (inside the container) to a CA bundle to trust.",
    )


class ClusterConfig(BaseModel):
    """A single Elasticsearch cluster definition."""

    id: str = Field(description="Stable, unique identifier used in URLs.")
    name: str = Field(description="Human-friendly display name.")
    hosts: List[str] = Field(
        description="One or more base URLs, e.g. https://es-node:9200.",
        min_length=1,
    )
    environment: str = Field(
        default="unknown",
        description="Free-form label, e.g. dev/staging/prod.",
    )
    description: Optional[str] = Field(
        default=None,
        description="Optional notes shown in the UI.",
    )
    auth: ClusterAuth = Field(default_factory=ClusterAuth)
    tls: ClusterTLS = Field(default_factory=ClusterTLS)
    request_timeout: float = Field(
        default=10.0,
        description="Default per-request timeout in seconds.",
        gt=0,
    )

    @field_validator("id")
    @classmethod
    def _validate_id(cls, value: str) -> str:
        value = (value or "").strip()
        if not value:
            raise ValueError("cluster id cannot be empty")
        if not re.fullmatch(r"[A-Za-z0-9_-]+", value):
            raise ValueError(
                "cluster id may only contain letters, numbers, '-' and '_'"
            )
        return value


class Role(str, Enum):
    """Access roles, ordered from most to least privileged.

    * ``admin``    — full access, including audit logs.
    * ``operator`` — read access plus privileged actions (e.g. config reload).
    * ``readonly`` — view-only access to dashboards.
    """

    ADMIN = "admin"
    OPERATOR = "operator"
    READONLY = "readonly"

    @property
    def rank(self) -> int:
        """Higher rank == more privileged. Used for RBAC comparisons."""
        return {Role.READONLY: 1, Role.OPERATOR: 2, Role.ADMIN: 3}[self]


class UserConfig(BaseModel):
    """A single application user (credentials live only in the YAML config)."""

    username: str
    password_hash: str = Field(
        description="bcrypt hash of the user's password (never plaintext)."
    )
    role: Role = Field(default=Role.READONLY)
    full_name: Optional[str] = None
    disabled: bool = False

    @field_validator("username")
    @classmethod
    def _validate_username(cls, value: str) -> str:
        value = (value or "").strip()
        if not value:
            raise ValueError("username cannot be empty")
        return value


class SecurityConfig(BaseModel):
    """Authentication / authorization settings.

    When ``enabled`` is true, all non-public endpoints require a valid JWT and
    the user must hold a sufficient role. Secrets (``secret_key``) should be
    injected via ``${ENV_VAR}`` placeholders rather than committed.
    """

    enabled: bool = True
    secret_key: Optional[str] = Field(
        default=None, description="HMAC signing key for JWTs."
    )
    algorithm: str = "HS256"
    access_token_expire_minutes: int = Field(default=60, gt=0)
    cookie_name: str = "openview_token"
    cookie_secure: bool = Field(
        default=False,
        description="Set true to only send the auth cookie over HTTPS.",
    )
    audit_log_path: str = "logs/audit.log"

    # Login brute-force protection (per client IP).
    rate_limit_enabled: bool = True
    login_max_attempts: int = Field(default=5, gt=0)
    login_window_seconds: int = Field(default=60, gt=0)

    # Throttling for expensive cluster analysis/scan requests (per user/IP).
    analysis_rate_limit_enabled: bool = True
    analysis_max_requests: int = Field(default=30, gt=0)
    analysis_window_seconds: int = Field(default=60, gt=0)

    users: List[UserConfig] = Field(default_factory=list)

    def get_user(self, username: str) -> Optional[UserConfig]:
        for user in self.users:
            if user.username == username:
                return user
        return None

    @field_validator("users")
    @classmethod
    def _validate_unique_users(
        cls, users: List[UserConfig]
    ) -> List[UserConfig]:
        seen: set[str] = set()
        for user in users:
            if user.username in seen:
                raise ValueError(f"duplicate username: {user.username!r}")
            seen.add(user.username)
        return users

    @field_validator("secret_key")
    @classmethod
    def _validate_secret(cls, value: Optional[str]) -> Optional[str]:
        # Empty string (e.g. an unset ${VAR}) is treated as missing.
        if value is not None and not value.strip():
            return None
        return value

    @model_validator(mode="after")
    def _require_secret_when_enabled(self) -> "SecurityConfig":
        if self.enabled and not self.secret_key:
            raise ValueError(
                "security.secret_key is required when security is enabled "
                "(set it via ${OPENVIEW_SECRET_KEY})."
            )
        return self


class OpenViewConfig(BaseModel):
    """Top-level configuration document."""

    clusters: List[ClusterConfig] = Field(default_factory=list)
    security: Optional[SecurityConfig] = None

    def get_cluster(self, cluster_id: str) -> Optional[ClusterConfig]:
        """Return the cluster with ``cluster_id`` or ``None`` if absent."""
        for cluster in self.clusters:
            if cluster.id == cluster_id:
                return cluster
        return None

    @property
    def security_enabled(self) -> bool:
        """True only when security is configured AND turned on."""
        return self.security is not None and self.security.enabled

    @field_validator("clusters")
    @classmethod
    def _validate_unique_ids(
        cls, clusters: List[ClusterConfig]
    ) -> List[ClusterConfig]:
        seen: set[str] = set()
        for cluster in clusters:
            if cluster.id in seen:
                raise ValueError(f"duplicate cluster id: {cluster.id!r}")
            seen.add(cluster.id)
        return clusters


def load_config(path: Optional[Path | str] = None) -> OpenViewConfig:
    """Load and validate the YAML configuration from ``path``.

    Raises :class:`ConfigError` with a friendly message on any failure so the
    caller can surface a clear error in the UI instead of a stack trace.
    """

    config_path = Path(path) if path is not None else DEFAULT_CONFIG_PATH

    if not config_path.exists():
        raise ConfigError(
            f"Configuration file not found at '{config_path}'. "
            "Mount a clusters.yaml file or set OPENVIEW_CONFIG."
        )

    try:
        raw_text = config_path.read_text(encoding="utf-8")
    except OSError as exc:  # pragma: no cover - filesystem edge case
        raise ConfigError(f"Could not read '{config_path}': {exc}") from exc

    try:
        parsed = yaml.safe_load(raw_text) or {}
    except yaml.YAMLError as exc:
        raise ConfigError(f"Invalid YAML in '{config_path}': {exc}") from exc

    if not isinstance(parsed, dict):
        raise ConfigError(
            f"Top-level YAML in '{config_path}' must be a mapping/object."
        )

    expanded = resolve_secrets(parsed)

    try:
        return OpenViewConfig.model_validate(expanded)
    except ValidationError as exc:
        raise ConfigError(
            f"Configuration in '{config_path}' is invalid:\n{exc}"
        ) from exc


@lru_cache(maxsize=1)
def _cached_config() -> OpenViewConfig:
    return load_config()


def get_config() -> OpenViewConfig:
    """Return the cached configuration, loading it on first access."""
    return _cached_config()


def reload_config() -> OpenViewConfig:
    """Clear the cache and reload the configuration from disk."""
    _cached_config.cache_clear()
    return _cached_config()
