"""Audit logging for security-relevant events.

Every entry is written as a single JSON line (JSONL) to the configured audit
log file, which is easy to ship to a SIEM or tail during an incident. Entries
record *who* did *what*, *when*, from *where*, and the outcome. Passwords and
tokens are never recorded.
"""

from __future__ import annotations

import json
import logging
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger("openview.audit")

# Serialise writes so concurrent requests don't interleave partial lines.
_write_lock = threading.Lock()


class AuditEvent:
    """Well-known audit action names (kept as constants to avoid typos)."""

    LOGIN_SUCCESS = "login_success"
    LOGIN_FAILURE = "login_failure"
    LOGOUT = "logout"
    ACCESS_DENIED = "access_denied"
    RATE_LIMITED = "rate_limited"
    ANALYSIS_RATE_LIMITED = "analysis_rate_limited"
    SCAN_BLOCKED = "scan_blocked"
    VIEW_CLUSTER = "view_cluster"
    ANALYZE_CLUSTER = "analyze_cluster"
    TOKEN_ISSUED = "token_issued"
    CONFIG_RELOAD = "config_reload"
    VIEW_AUDIT = "view_audit"
    REQUEST = "request"


def _audit_path() -> Optional[Path]:
    """Resolve the audit log path from config, returning ``None`` if disabled."""
    # Imported lazily to avoid a circular import at module load.
    from config import get_config

    try:
        config = get_config()
    except Exception:  # pragma: no cover - config errors handled elsewhere
        return None
    if not config.security:
        return None
    return Path(config.security.audit_log_path)


def record(
    action: str,
    *,
    username: Optional[str] = None,
    role: Optional[str] = None,
    ip: Optional[str] = None,
    status: str = "ok",
    detail: str = "",
    extra: Optional[Dict[str, Any]] = None,
) -> None:
    """Append a single audit event. Failures never break the request."""
    entry: Dict[str, Any] = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "action": action,
        "username": username or "anonymous",
        "role": role,
        "ip": ip,
        "status": status,
        "detail": detail,
    }
    if extra:
        entry.update(extra)

    # Always emit to the standard logger as a backstop.
    logger.info("AUDIT %s", json.dumps(entry, separators=(",", ":")))

    path = _audit_path()
    if path is None:
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(entry, separators=(",", ":"))
        with _write_lock:
            with path.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
    except OSError as exc:  # pragma: no cover - filesystem edge case
        logger.warning("Could not write audit log to %s: %s", path, exc)


def read_recent(limit: int = 200) -> List[Dict[str, Any]]:
    """Return the most recent audit entries (newest first) for the admin view."""
    path = _audit_path()
    if path is None or not path.exists():
        return []
    try:
        with path.open("r", encoding="utf-8") as fh:
            lines = fh.readlines()
    except OSError:
        return []

    entries: List[Dict[str, Any]] = []
    for line in lines[-limit:]:
        line = line.strip()
        if not line:
            continue
        try:
            entries.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    entries.reverse()
    return entries
