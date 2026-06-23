"""Shared pytest fixtures for the OpenView test suite.

These fixtures spin up a fully-configured, isolated instance of the app for
each test: a temporary ``clusters.yaml`` with security enabled, real bcrypt
user hashes injected via environment placeholders, an isolated audit log and a
fresh login rate-limiter. Nothing here touches a real Elasticsearch cluster or
real secret material.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Callable, Dict

import pytest

# Make the project importable when pytest is run from anywhere.
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient  # noqa: E402

from security.passwords import hash_password  # noqa: E402

# --- Well-known test principals --------------------------------------------

# username -> (plaintext password, role as it appears in the YAML)
USERS: Dict[str, Dict[str, str]] = {
    "admin": {"password": "admin-pass-123", "role": "admin"},
    "operator": {"password": "operator-pass-123", "role": "operator"},
    "viewer": {"password": "viewer-pass-123", "role": "readonly"},
}

SECRET_KEY = "test-secret-key-0123456789-abcdefghijklmnopqrstuvwxyz"
LOGIN_MAX_ATTEMPTS = 5
ANALYSIS_MAX_REQUESTS = 5
COOKIE_NAME = "openview_token"


@pytest.fixture(scope="session")
def password_hashes() -> Dict[str, str]:
    """Real bcrypt hashes for the test users (computed once per session)."""
    return {name: hash_password(info["password"]) for name, info in USERS.items()}


def _write_config(path: Path, audit_path: Path) -> None:
    path.write_text(
        f"""
clusters:
  - id: local-test
    name: Local Test Cluster
    environment: test
    hosts:
      - http://127.0.0.1:59999
  - id: staging
    name: Staging Cluster
    environment: staging
    hosts:
      - http://127.0.0.1:59998
    auth:
      type: basic
      username: "${{ES_STAGING_USER}}"
      password: "${{ES_STAGING_PASSWORD}}"

security:
  enabled: true
  secret_key: "${{OPENVIEW_SECRET_KEY}}"
  algorithm: HS256
  access_token_expire_minutes: 60
  cookie_name: {COOKIE_NAME}
  audit_log_path: {audit_path.as_posix()}
  rate_limit_enabled: true
  login_max_attempts: {LOGIN_MAX_ATTEMPTS}
  login_window_seconds: 300
  analysis_rate_limit_enabled: true
  analysis_max_requests: {ANALYSIS_MAX_REQUESTS}
  analysis_window_seconds: 300
  users:
    - username: admin
      full_name: Test Admin
      role: admin
      password_hash: "${{OPENVIEW_ADMIN_HASH}}"
    - username: operator
      full_name: Test Operator
      role: operator
      password_hash: "${{OPENVIEW_OPERATOR_HASH}}"
    - username: viewer
      full_name: Test Viewer
      role: readonly
      password_hash: "${{OPENVIEW_VIEWER_HASH}}"
""".strip()
        + "\n",
        encoding="utf-8",
    )


@pytest.fixture
def audit_path(tmp_path: Path) -> Path:
    """Path to the per-test audit log file."""
    return tmp_path / "audit.log"


@pytest.fixture
def app_env(tmp_path, audit_path, password_hashes, monkeypatch) -> Path:
    """Configure an isolated, security-enabled app instance for one test.

    Returns the path to the generated ``clusters.yaml``.
    """

    import config.loader as loader
    from security import reset_rate_limits, reset_scan_locks

    config_path = tmp_path / "clusters.yaml"
    _write_config(config_path, audit_path)

    # Inject secrets the config references via ${...} placeholders.
    monkeypatch.setenv("OPENVIEW_SECRET_KEY", SECRET_KEY)
    monkeypatch.setenv("OPENVIEW_ADMIN_HASH", password_hashes["admin"])
    monkeypatch.setenv("OPENVIEW_OPERATOR_HASH", password_hashes["operator"])
    monkeypatch.setenv("OPENVIEW_VIEWER_HASH", password_hashes["viewer"])
    monkeypatch.setenv("ES_STAGING_USER", "elastic")
    monkeypatch.setenv("ES_STAGING_PASSWORD", "staging-pw")
    # Keep secret lookups away from any real /run/secrets on the host.
    monkeypatch.setenv("OPENVIEW_SECRETS_DIR", str(tmp_path / "no-secrets"))

    # Point the loader at our temp file and rebuild caches.
    monkeypatch.setattr(loader, "DEFAULT_CONFIG_PATH", config_path)
    loader.reload_config()
    reset_rate_limits()
    reset_scan_locks()

    yield config_path

    # Tidy up shared global state so later tests start clean.
    loader._cached_config.cache_clear()
    reset_rate_limits()
    reset_scan_locks()


@pytest.fixture
def client(app_env) -> TestClient:
    """An unauthenticated TestClient that does not auto-follow redirects."""
    from app import app as fastapi_app

    with TestClient(fastapi_app, follow_redirects=False) as test_client:
        yield test_client


def do_login(client: TestClient, username: str) -> "TestClient":
    """Log ``client`` in as ``username`` using the known test password."""
    resp = client.post(
        "/login",
        data={"username": username, "password": USERS[username]["password"]},
    )
    assert resp.status_code == 303, resp.text
    return client


@pytest.fixture
def login_as(app_env) -> Callable[[str], TestClient]:
    """Factory returning a fresh TestClient already logged in as a user."""
    from app import app as fastapi_app

    created: list[TestClient] = []

    def _make(username: str) -> TestClient:
        c = TestClient(fastapi_app, follow_redirects=False)
        created.append(c)
        return do_login(c, username)

    yield _make

    for c in created:
        c.close()


@pytest.fixture
def admin_client(login_as) -> TestClient:
    return login_as("admin")


@pytest.fixture
def operator_client(login_as) -> TestClient:
    return login_as("operator")


@pytest.fixture
def readonly_client(login_as) -> TestClient:
    return login_as("viewer")
