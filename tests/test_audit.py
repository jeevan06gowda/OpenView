"""Audit logging tests.

Every security-relevant action should leave a JSONL entry in the configured
audit log. We assert on both the file contents and ``audit.read_recent``.
"""

from __future__ import annotations

import json

from security import audit
from security.audit import AuditEvent

from .conftest import USERS


def _read_events(path):
    if not path.exists():
        return []
    events = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            events.append(json.loads(line))
    return events


def _actions(events):
    return [e["action"] for e in events]


class TestAuditLogging:
    def test_successful_login_is_audited(self, client, audit_path):
        client.post(
            "/login",
            data={"username": "admin", "password": USERS["admin"]["password"]},
        )
        events = _read_events(audit_path)
        success = [e for e in events if e["action"] == AuditEvent.LOGIN_SUCCESS]
        assert len(success) == 1
        assert success[0]["username"] == "admin"
        assert success[0]["role"] == "admin"
        assert success[0]["status"] == "ok"

    def test_failed_login_is_audited(self, client, audit_path):
        client.post(
            "/login", data={"username": "admin", "password": "nope"}
        )
        events = _read_events(audit_path)
        failures = [e for e in events if e["action"] == AuditEvent.LOGIN_FAILURE]
        assert len(failures) == 1
        assert failures[0]["username"] == "admin"
        assert failures[0]["status"] == "failure"

    def test_access_denied_is_audited(self, operator_client, audit_path):
        # Operator hitting an admin-only page triggers a 403 + audit entry.
        resp = operator_client.get("/audit")
        assert resp.status_code == 403
        events = _read_events(audit_path)
        denials = [e for e in events if e["action"] == AuditEvent.ACCESS_DENIED]
        assert len(denials) == 1
        assert denials[0]["username"] == "operator"
        assert denials[0]["status"] == "denied"
        assert "/audit" in denials[0]["detail"]

    def test_rate_limited_is_audited(self, client, audit_path):
        ip = "198.51.100.5"
        for _ in range(20):
            resp = client.post(
                "/login",
                data={"username": "admin", "password": "wrong"},
                headers={"X-Forwarded-For": ip},
            )
            if resp.status_code == 429:
                break
        events = _read_events(audit_path)
        limited = [e for e in events if e["action"] == AuditEvent.RATE_LIMITED]
        assert len(limited) >= 1
        assert limited[0]["status"] == "blocked"

    def test_logout_is_audited(self, admin_client, audit_path):
        admin_client.get("/logout")
        events = _read_events(audit_path)
        logouts = [e for e in events if e["action"] == AuditEvent.LOGOUT]
        assert len(logouts) == 1
        assert logouts[0]["username"] == "admin"

    def test_privileged_action_is_audited(self, operator_client, audit_path):
        operator_client.post("/config/reload")
        events = _read_events(audit_path)
        reloads = [e for e in events if e["action"] == AuditEvent.CONFIG_RELOAD]
        assert len(reloads) == 1
        assert reloads[0]["username"] == "operator"

    def test_view_audit_is_recorded(self, admin_client, audit_path):
        admin_client.get("/audit")
        events = _read_events(audit_path)
        assert AuditEvent.VIEW_AUDIT in _actions(events)

    def test_every_request_is_audited(self, readonly_client, audit_path):
        readonly_client.get("/clusters")
        events = _read_events(audit_path)
        requests = [
            e
            for e in events
            if e["action"] == AuditEvent.REQUEST
            and e["detail"].endswith("/clusters")
        ]
        assert requests
        assert requests[-1]["username"] == "viewer"

    def test_analysis_is_audited(self, readonly_client, audit_path):
        readonly_client.get("/clusters/local-test")
        events = _read_events(audit_path)
        assert AuditEvent.ANALYZE_CLUSTER in _actions(events)

    def test_api_token_issuance_is_audited(self, client, audit_path):
        client.post(
            "/api/token",
            json={"username": "admin", "password": USERS["admin"]["password"]},
        )
        events = _read_events(audit_path)
        issued = [e for e in events if e["action"] == AuditEvent.TOKEN_ISSUED]
        assert len(issued) == 1
        assert issued[0]["username"] == "admin"

    def test_entries_are_valid_jsonl_with_expected_fields(
        self, client, audit_path
    ):
        client.post(
            "/login",
            data={"username": "viewer", "password": USERS["viewer"]["password"]},
        )
        events = _read_events(audit_path)
        assert events, "expected at least one audit event"
        for entry in events:
            for field in ("timestamp", "action", "username", "status"):
                assert field in entry

    def test_read_recent_returns_newest_first(self, app_env, audit_path):
        audit.record(AuditEvent.LOGIN_SUCCESS, username="first")
        audit.record(AuditEvent.LOGOUT, username="second")
        recent = audit.read_recent(10)
        assert recent[0]["username"] == "second"
        assert recent[1]["username"] == "first"

    def test_no_secrets_in_audit_log(self, client, audit_path):
        client.post(
            "/login",
            data={"username": "admin", "password": USERS["admin"]["password"]},
        )
        contents = audit_path.read_text(encoding="utf-8")
        assert USERS["admin"]["password"] not in contents
