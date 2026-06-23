"""Tests for the HTTP endpoints: cluster listing, analysis and health."""

from __future__ import annotations

import pytest

import app as app_module
from collector import ConnectionState, Diagnostics, ProbeResult


class TestHealthEndpoint:
    def test_healthz_is_public_and_ok(self, client):
        resp = client.get("/healthz")
        assert resp.status_code == 200
        assert resp.text == "ok"


class TestClusterListing:
    def test_lists_configured_clusters(self, readonly_client):
        resp = readonly_client.get("/clusters")
        assert resp.status_code == 200
        assert "Local Test Cluster" in resp.text
        assert "Staging Cluster" in resp.text

    def test_select_unknown_cluster_404s(self, readonly_client):
        resp = readonly_client.post(
            "/clusters/select", data={"cluster_id": "does-not-exist"}
        )
        assert resp.status_code == 404

    def test_select_known_cluster_redirects(self, readonly_client):
        resp = readonly_client.post(
            "/clusters/select", data={"cluster_id": "local-test"}
        )
        assert resp.status_code == 303
        assert resp.headers["location"] == "/clusters/local-test"


class TestClusterAnalysis:
    def test_unknown_cluster_detail_404s(self, readonly_client):
        resp = readonly_client.get("/clusters/nope")
        assert resp.status_code == 404

    def test_unreachable_cluster_renders_status(self, readonly_client):
        # The configured host points at a closed port, so the probe should
        # report the cluster as unreachable rather than crashing.
        resp = readonly_client.get("/clusters/local-test")
        assert resp.status_code == 200
        assert "Unreachable" in resp.text

    def test_connected_cluster_renders_analysis(
        self, readonly_client, monkeypatch
    ):
        """With a connected probe + diagnostics, the dashboard renders a score."""

        class _FakeClient:
            def __init__(self, cluster):
                self.cluster = cluster

            async def probe(self):
                return ProbeResult(
                    cluster_id=self.cluster.id,
                    cluster_display_name=self.cluster.name,
                    state=ConnectionState.CONNECTED,
                    reachable_host=self.cluster.hosts[0],
                    es_version="8.13.4",
                    es_major_version=8,
                    supported=True,
                    health_status="green",
                    message="Connected.",
                )

        async def _fake_collect(_client):
            return Diagnostics()

        monkeypatch.setattr(app_module, "ElasticsearchClient", _FakeClient)
        monkeypatch.setattr(app_module, "collect_diagnostics", _fake_collect)

        resp = readonly_client.get("/clusters/local-test")
        assert resp.status_code == 200
        assert "8.13.4" in resp.text
        # The health-score gauge is only rendered when analysis succeeds.
        assert "/ 100" in resp.text
