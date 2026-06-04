"""Configuration package for ES Doctor.

Exposes the cluster configuration models and the loader used to read the
external YAML file. Nothing in this package contains environment-specific
data; everything is sourced at runtime from the configured YAML file.
"""

from .loader import (
    ClusterConfig,
    ClusterAuth,
    ClusterTLS,
    ConfigError,
    ESDoctorConfig,
    get_config,
    load_config,
    reload_config,
)

__all__ = [
    "ClusterConfig",
    "ClusterAuth",
    "ClusterTLS",
    "ConfigError",
    "ESDoctorConfig",
    "get_config",
    "load_config",
    "reload_config",
]
