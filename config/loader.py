"""YAML configuration loader for ES Doctor.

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
from functools import lru_cache
from pathlib import Path
from typing import List, Optional

import yaml
from pydantic import BaseModel, Field, ValidationError, field_validator

# Path to the YAML file. Overridable via env var so the Docker image stays
# generic and the operator decides where the mounted config lives.
DEFAULT_CONFIG_PATH = Path(
    os.environ.get("ESDOCTOR_CONFIG", "config/clusters.yaml")
)

# Matches ${VAR} or ${VAR:-default} so secrets can be injected at runtime.
_ENV_PATTERN = re.compile(r"\$\{([^}^{:]+)(?::-([^}]*))?\}")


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


class ESDoctorConfig(BaseModel):
    """Top-level configuration document."""

    clusters: List[ClusterConfig] = Field(default_factory=list)

    def get_cluster(self, cluster_id: str) -> Optional[ClusterConfig]:
        """Return the cluster with ``cluster_id`` or ``None`` if absent."""
        for cluster in self.clusters:
            if cluster.id == cluster_id:
                return cluster
        return None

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


def _expand_env(value: object) -> object:
    """Recursively expand ``${VAR}`` placeholders in strings.

    Supports ``${VAR}`` and ``${VAR:-default}``. This lets operators keep
    secrets out of the YAML file and inject them via the environment instead.
    """

    if isinstance(value, str):

        def _replace(match: "re.Match[str]") -> str:
            var_name, default = match.group(1), match.group(2)
            return os.environ.get(var_name, default if default is not None else "")

        return _ENV_PATTERN.sub(_replace, value)
    if isinstance(value, list):
        return [_expand_env(item) for item in value]
    if isinstance(value, dict):
        return {key: _expand_env(item) for key, item in value.items()}
    return value


def load_config(path: Optional[Path | str] = None) -> ESDoctorConfig:
    """Load and validate the YAML configuration from ``path``.

    Raises :class:`ConfigError` with a friendly message on any failure so the
    caller can surface a clear error in the UI instead of a stack trace.
    """

    config_path = Path(path) if path is not None else DEFAULT_CONFIG_PATH

    if not config_path.exists():
        raise ConfigError(
            f"Configuration file not found at '{config_path}'. "
            "Mount a clusters.yaml file or set ESDOCTOR_CONFIG."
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

    expanded = _expand_env(parsed)

    try:
        return ESDoctorConfig.model_validate(expanded)
    except ValidationError as exc:
        raise ConfigError(
            f"Configuration in '{config_path}' is invalid:\n{exc}"
        ) from exc


@lru_cache(maxsize=1)
def _cached_config() -> ESDoctorConfig:
    return load_config()


def get_config() -> ESDoctorConfig:
    """Return the cached configuration, loading it on first access."""
    return _cached_config()


def reload_config() -> ESDoctorConfig:
    """Clear the cache and reload the configuration from disk."""
    _cached_config.cache_clear()
    return _cached_config()
