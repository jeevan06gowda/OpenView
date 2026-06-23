"""Tests for secrets resolution (config/secrets.py)."""

from __future__ import annotations

import pytest

from config.secrets import get_secret, resolve_secrets


@pytest.fixture(autouse=True)
def _isolate_secrets_dir(tmp_path, monkeypatch):
    """Default the secrets dir to an empty temp dir for every test."""
    empty = tmp_path / "empty-secrets"
    empty.mkdir()
    monkeypatch.setenv("OPENVIEW_SECRETS_DIR", str(empty))


class TestEnvironmentVariables:
    def test_plain_env_var(self, monkeypatch):
        monkeypatch.setenv("DB_PASSWORD", "s3cr3t")
        assert resolve_secrets("${DB_PASSWORD}") == "s3cr3t"

    def test_explicit_env_scheme(self, monkeypatch):
        monkeypatch.setenv("API_KEY", "abc123")
        assert resolve_secrets("${env:API_KEY}") == "abc123"

    def test_embedded_in_larger_string(self, monkeypatch):
        monkeypatch.setenv("ES_HOST", "es.internal")
        monkeypatch.setenv("ES_PORT", "9200")
        result = resolve_secrets("https://${ES_HOST}:${ES_PORT}")
        assert result == "https://es.internal:9200"


class TestFileConvention:
    def test_name_file_convention(self, tmp_path, monkeypatch):
        secret_file = tmp_path / "pw.txt"
        secret_file.write_text("file-password\n", encoding="utf-8")
        # The _FILE convention: ${NAME} falls back to $NAME_FILE.
        monkeypatch.setenv("DB_PASSWORD_FILE", str(secret_file))
        assert get_secret("DB_PASSWORD") == "file-password"
        assert resolve_secrets("${DB_PASSWORD}") == "file-password"

    def test_explicit_file_scheme(self, tmp_path):
        secret_file = tmp_path / "token"
        secret_file.write_text("tok-xyz", encoding="utf-8")
        assert resolve_secrets(f"${{file:{secret_file}}}") == "tok-xyz"

    def test_trailing_newline_is_stripped(self, tmp_path, monkeypatch):
        secret_file = tmp_path / "pw"
        secret_file.write_text("value-with-newline\n", encoding="utf-8")
        monkeypatch.setenv("THING_FILE", str(secret_file))
        assert get_secret("THING") == "value-with-newline"

    def test_env_var_takes_precedence_over_file(self, tmp_path, monkeypatch):
        secret_file = tmp_path / "pw"
        secret_file.write_text("from-file", encoding="utf-8")
        monkeypatch.setenv("DUAL", "from-env")
        monkeypatch.setenv("DUAL_FILE", str(secret_file))
        assert get_secret("DUAL") == "from-env"


class TestDockerSecrets:
    def test_secret_resolved_from_secrets_dir(self, tmp_path, monkeypatch):
        secrets_dir = tmp_path / "run-secrets"
        secrets_dir.mkdir()
        (secrets_dir / "es_password").write_text("docker-secret\n", encoding="utf-8")
        monkeypatch.setenv("OPENVIEW_SECRETS_DIR", str(secrets_dir))
        assert get_secret("es_password") == "docker-secret"

    def test_explicit_secret_scheme(self, tmp_path, monkeypatch):
        secrets_dir = tmp_path / "run-secrets"
        secrets_dir.mkdir()
        (secrets_dir / "jwt_key").write_text("k-123", encoding="utf-8")
        monkeypatch.setenv("OPENVIEW_SECRETS_DIR", str(secrets_dir))
        assert resolve_secrets("${secret:jwt_key}") == "k-123"


class TestMissingSecrets:
    def test_missing_secret_returns_none(self, monkeypatch):
        monkeypatch.delenv("DEFINITELY_MISSING", raising=False)
        assert get_secret("DEFINITELY_MISSING") is None

    def test_missing_placeholder_resolves_to_empty(self, monkeypatch):
        monkeypatch.delenv("NOPE", raising=False)
        assert resolve_secrets("${NOPE}") == ""

    def test_inline_default_used_when_missing(self, monkeypatch):
        monkeypatch.delenv("MAYBE", raising=False)
        assert resolve_secrets("${MAYBE:-fallback}") == "fallback"

    def test_set_value_overrides_default(self, monkeypatch):
        monkeypatch.setenv("MAYBE", "real")
        assert resolve_secrets("${MAYBE:-fallback}") == "real"


class TestNestedConfiguration:
    def test_nested_dicts_and_lists(self, monkeypatch):
        monkeypatch.setenv("USER", "elastic")
        monkeypatch.setenv("PASS", "p@ss")
        monkeypatch.setenv("HOST_A", "node-a")

        raw = {
            "clusters": [
                {
                    "name": "prod",
                    "hosts": ["https://${HOST_A}:9200"],
                    "auth": {
                        "username": "${USER}",
                        "password": "${PASS}",
                    },
                }
            ],
            "count": 3,
            "enabled": True,
        }
        resolved = resolve_secrets(raw)

        cluster = resolved["clusters"][0]
        assert cluster["hosts"] == ["https://node-a:9200"]
        assert cluster["auth"] == {"username": "elastic", "password": "p@ss"}
        # Non-string values pass through untouched.
        assert resolved["count"] == 3
        assert resolved["enabled"] is True

    def test_non_string_scalars_pass_through(self):
        assert resolve_secrets(42) == 42
        assert resolve_secrets(None) is None
        assert resolve_secrets(True) is True
