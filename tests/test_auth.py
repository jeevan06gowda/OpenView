"""Authentication tests: login flow and JWT validation."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import jwt
import pytest

from config import get_config
from security.tokens import create_access_token, decode_access_token

from .conftest import COOKIE_NAME, USERS


class TestLogin:
    def test_valid_login_sets_cookie_and_redirects(self, client):
        resp = client.post(
            "/login",
            data={"username": "admin", "password": USERS["admin"]["password"]},
        )
        assert resp.status_code == 303
        assert resp.headers["location"] == "/"
        assert COOKIE_NAME in resp.cookies
        # The issued cookie grants access to a protected page.
        home = client.get("/")
        assert home.status_code == 200

    def test_valid_login_honours_safe_next(self, client):
        resp = client.post(
            "/login",
            data={
                "username": "viewer",
                "password": USERS["viewer"]["password"],
                "next": "/clusters",
            },
        )
        assert resp.status_code == 303
        assert resp.headers["location"] == "/clusters"

    def test_login_rejects_open_redirect(self, client):
        resp = client.post(
            "/login",
            data={
                "username": "viewer",
                "password": USERS["viewer"]["password"],
                "next": "//evil.example.com",
            },
        )
        assert resp.status_code == 303
        assert resp.headers["location"] == "/"

    def test_invalid_password(self, client):
        resp = client.post(
            "/login",
            data={"username": "admin", "password": "wrong-password"},
        )
        assert resp.status_code == 401
        assert "Invalid username or password" in resp.text
        assert COOKIE_NAME not in resp.cookies

    def test_unknown_user(self, client):
        resp = client.post(
            "/login",
            data={"username": "ghost", "password": "whatever"},
        )
        assert resp.status_code == 401
        assert COOKIE_NAME not in resp.cookies


class TestJwt:
    def test_round_trip_decode(self, app_env):
        security = get_config().security
        token = create_access_token("admin", "admin", security)
        data = decode_access_token(token, security)
        assert data is not None
        assert data.username == "admin"
        assert data.role == "admin"

    def test_expired_token_is_rejected(self, app_env):
        security = get_config().security
        now = datetime.now(timezone.utc)
        payload = {
            "sub": "admin",
            "role": "admin",
            "iat": int((now - timedelta(hours=2)).timestamp()),
            "exp": int((now - timedelta(hours=1)).timestamp()),
        }
        expired = jwt.encode(
            payload, security.secret_key, algorithm=security.algorithm
        )
        assert decode_access_token(expired, security) is None

    def test_invalid_signature_is_rejected(self, app_env):
        security = get_config().security
        token = create_access_token("admin", "admin", security)
        forged = token[:-3] + ("aaa" if not token.endswith("aaa") else "bbb")
        assert decode_access_token(forged, security) is None

    def test_garbage_token_is_rejected(self, app_env):
        security = get_config().security
        assert decode_access_token("not-a-real-token", security) is None

    @pytest.mark.parametrize("bad", ["", "x.y.z", "garbage"])
    def test_expired_cookie_redirects_to_login(self, client, bad):
        client.cookies.set(COOKIE_NAME, bad)
        resp = client.get("/")
        assert resp.status_code == 303
        assert resp.headers["location"].startswith("/login")

    def test_expired_jwt_cookie_redirects_to_login(self, client):
        security = get_config().security
        now = datetime.now(timezone.utc)
        payload = {
            "sub": "admin",
            "role": "admin",
            "iat": int((now - timedelta(hours=2)).timestamp()),
            "exp": int((now - timedelta(hours=1)).timestamp()),
        }
        expired = jwt.encode(
            payload, security.secret_key, algorithm=security.algorithm
        )
        client.cookies.set(COOKIE_NAME, expired)
        resp = client.get("/")
        assert resp.status_code == 303
        assert resp.headers["location"].startswith("/login")
