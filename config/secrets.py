"""Secrets resolution for OpenView.

The configuration file must never contain plaintext credentials. Instead it
references secrets via ``${...}`` placeholders that are resolved at load time
from (in order of precedence):

1. an environment variable,
2. a ``<NAME>_FILE`` environment variable pointing at a file (the common
   Docker-secrets convention used by official images),
3. a file named ``<NAME>`` inside the secrets directory
   (``/run/secrets`` by default — where Docker/Swarm/Compose mount secrets),
4. an inline default supplied as ``${NAME:-default}``.

Explicit schemes are also supported:

* ``${env:NAME}``        — only an environment variable.
* ``${file:/abs/path}``  — the contents of a specific file.
* ``${secret:NAME}``     — a file ``<NAME>`` in the secrets directory.

This keeps the same Docker image generic: which backend provides a secret is a
deployment decision, not a code change.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Optional

# Where Docker/Swarm/Compose mount secrets. Overridable for testing or
# non-standard setups.
def _secrets_dir() -> Path:
    return Path(os.environ.get("OPENVIEW_SECRETS_DIR", "/run/secrets"))


# Matches a single ``${ ... }`` placeholder (no nesting).
_PLACEHOLDER = re.compile(r"\$\{([^{}]+)\}")


def _read_file(path: str) -> Optional[str]:
    """Read a secret file, returning its contents without a trailing newline.

    Returns ``None`` if the file is missing/unreadable so resolution can fall
    back to a default rather than failing the whole config load.
    """

    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError:
        return None
    # Secret files almost always have a trailing newline; strip just that.
    return text.rstrip("\r\n")


def get_secret(name: str) -> Optional[str]:
    """Resolve ``name`` from env var, ``<NAME>_FILE`` env var, or secrets dir.

    Returns ``None`` if the secret cannot be found anywhere.
    """

    value = os.environ.get(name)
    if value:
        return value

    file_env = os.environ.get(f"{name}_FILE")
    if file_env:
        from_file = _read_file(file_env)
        if from_file is not None:
            return from_file

    secret_file = _secrets_dir() / name
    if secret_file.exists():
        from_dir = _read_file(str(secret_file))
        if from_dir is not None:
            return from_dir

    return None


def _resolve_expression(expression: str) -> str:
    """Resolve the inner text of a single ``${...}`` placeholder."""
    # Split off an optional inline default: ``EXPR:-default``.
    if ":-" in expression:
        expr, default = expression.split(":-", 1)
    else:
        expr, default = expression, None
    expr = expr.strip()

    resolved: Optional[str]
    if expr.startswith("file:"):
        resolved = _read_file(expr[len("file:"):].strip())
    elif expr.startswith("secret:"):
        resolved = get_secret(expr[len("secret:"):].strip())
    elif expr.startswith("env:"):
        resolved = os.environ.get(expr[len("env:"):].strip())
    else:
        # Default chain: env var -> <NAME>_FILE -> secrets dir.
        resolved = get_secret(expr)

    if resolved is not None and resolved != "":
        return resolved
    return default if default is not None else ""


def _resolve_str(value: str) -> str:
    return _PLACEHOLDER.sub(lambda m: _resolve_expression(m.group(1)), value)


def resolve_secrets(value: object) -> object:
    """Recursively resolve every ``${...}`` placeholder in a parsed config.

    Strings are expanded; lists/dicts are walked; everything else is returned
    unchanged.
    """

    if isinstance(value, str):
        return _resolve_str(value)
    if isinstance(value, list):
        return [resolve_secrets(item) for item in value]
    if isinstance(value, dict):
        return {key: resolve_secrets(item) for key, item in value.items()}
    return value
