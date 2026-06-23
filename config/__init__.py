"""Configuration package for OpenView.

Exposes the cluster configuration models and the loader used to read the
external YAML file. Nothing in this package contains environment-specific
data; everything is sourced at runtime from the configured YAML file.
"""

from .loader import (
    ClusterConfig,
    ClusterAuth,
    ClusterTLS,
    ConfigError,
    OpenViewConfig,
    Role,
    SecurityConfig,
    UserConfig,
    get_config,
    load_config,
    reload_config,
)
from .secrets import get_secret, resolve_secrets

__all__ = [
    "ClusterConfig",
    "ClusterAuth",
    "ClusterTLS",
    "ConfigError",
    "OpenViewConfig",
    "Role",
    "SecurityConfig",
    "UserConfig",
    "get_config",
    "load_config",
    "reload_config",
    "get_secret",
    "resolve_secrets",
]
