"""Tests for the JSON API: JWT protection, tokens, rate limiting, scan locking."""

from __future__ import annotations

from contextlib import asynccontextmanager

import pytest

import app as app_module
from security.scan_lock import ScanInProgress

from .conftest import ANALYSIS_MAX_REQUESTS, USERS


def _get_token(client, username: str) -> str:
    resp = client.post(
        "/api/token",
        json={"username": username, "password": USERS[username]["password"]},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["access_token"]


def _bearer(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


class TestApiAuthentication:
    def test_clusters_endpoint_requires_jwt(self, client):
        resp = client.get("/api/clusters")
        assert resp.status_code == 401
        assert resp.json()["detail"]

    def test_analysis_endpoint_requires_jwt(self, client):
        resp = client.get("/api/clusters/local-test/analysis")
        assert resp.status_code == 401

    def test_invalid_bearer_token_rejected(self, client):
        resp = client.get("/api/clusters", headers=_bearer("not-a-token"))
        assert resp.status_code == 401

    def test_bearer_token_grants_access(self, client):
        token = _get_token(client, "admin")
        resp = client.get("/api/clusters", headers=_bearer(token))
        assert resp.status_code == 200
        ids = [c["id"] for c in resp.json()["clusters"]]
        assert "local-test" in ids
        assert "staging" in ids

    def test_session_cookie_also_works_on_api(self, login_as):
        # A browser session (cookie) should reach the API too.
        c = login_as("viewer")
        resp = c.get("/api/clusters")
        assert resp.status_code == 200


class TestApiToken:
    def test_token_issued_for_valid_credentials(self, client):
        resp = client.post(
            "/api/token",
            json={
                "username": "viewer",
                "password": USERS["viewer"]["password"],
            },
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["token_type"] == "bearer"
        assert body["access_token"]
        assert body["expires_in"] > 0

    def test_token_rejected_for_invalid_credentials(self, client):
        resp = client.post(
            "/api/token",
            json={"username": "admin", "password": "wrong"},
        )
        assert resp.status_code == 401


class TestAnalysisRateLimiting:
    def test_analysis_is_rate_limited(self, client):
        token = _get_token(client, "viewer")
        headers = _bearer(token)

        for _ in range(ANALYSIS_MAX_REQUESTS):
            ok = client.get(
                "/api/clusters/local-test/analysis", headers=headers
            )
            assert ok.status_code == 200

        blocked = client.get(
            "/api/clusters/local-test/analysis", headers=headers
        )
        assert blocked.status_code == 429
        assert "analysis" in blocked.json()["detail"].lower()


class TestConcurrentScanProtection:
    @staticmethod
    @asynccontextmanager
    async def _always_busy(cluster_id):
        raise ScanInProgress(cluster_id)
        yield  # pragma: no cover - never reached

    def test_api_returns_409_when_scan_in_progress(self, client, monkeypatch):
        token = _get_token(client, "viewer")
        monkeypatch.setattr(
            app_module, "cluster_scan_guard", self._always_busy
        )
        resp = client.get(
            "/api/clusters/local-test/analysis", headers=_bearer(token)
        )
        assert resp.status_code == 409
        assert "already running" in resp.json()["detail"]

    def test_html_returns_409_when_scan_in_progress(
        self, readonly_client, monkeypatch
    ):
        monkeypatch.setattr(
            app_module, "cluster_scan_guard", self._always_busy
        )
        resp = readonly_client.get("/clusters/local-test")
        assert resp.status_code == 409
        assert "Scan in progress" in resp.text
