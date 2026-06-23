"""Role-based access control tests.

Roles, from most to least privileged: admin > operator > readonly.

* readonly  -> may view dashboards (/, /clusters)
* operator  -> readonly + privileged actions (POST /config/reload)
* admin     -> everything, incl. the audit log (/audit)
"""

from __future__ import annotations

import pytest


class TestReadOnlyAccess:
    def test_can_view_home_and_clusters(self, readonly_client):
        assert readonly_client.get("/").status_code == 200
        assert readonly_client.get("/clusters").status_code == 200

    def test_cannot_reload_config(self, readonly_client):
        resp = readonly_client.post("/config/reload")
        assert resp.status_code == 403

    def test_cannot_view_audit_log(self, readonly_client):
        resp = readonly_client.get("/audit")
        assert resp.status_code == 403


class TestOperatorAccess:
    def test_can_view_dashboards(self, operator_client):
        assert operator_client.get("/").status_code == 200
        assert operator_client.get("/clusters").status_code == 200

    def test_can_reload_config(self, operator_client):
        resp = operator_client.post("/config/reload")
        assert resp.status_code == 303

    def test_cannot_view_audit_log(self, operator_client):
        resp = operator_client.get("/audit")
        assert resp.status_code == 403


class TestAdminAccess:
    def test_can_view_audit_log(self, admin_client):
        resp = admin_client.get("/audit")
        assert resp.status_code == 200

    def test_can_reload_config(self, admin_client):
        resp = admin_client.post("/config/reload")
        assert resp.status_code == 303

    def test_can_view_dashboards(self, admin_client):
        assert admin_client.get("/").status_code == 200
        assert admin_client.get("/clusters").status_code == 200


class TestUnauthorizedAccess:
    @pytest.mark.parametrize("path", ["/", "/clusters", "/audit"])
    def test_unauthenticated_get_redirects_to_login(self, client, path):
        resp = client.get(path)
        assert resp.status_code == 303
        assert resp.headers["location"].startswith("/login")

    def test_unauthenticated_post_reload_redirects_to_login(self, client):
        resp = client.post("/config/reload")
        assert resp.status_code == 303
        assert resp.headers["location"].startswith("/login")

    def test_public_health_endpoint_needs_no_auth(self, client):
        resp = client.get("/healthz")
        assert resp.status_code == 200
        assert resp.text == "ok"
