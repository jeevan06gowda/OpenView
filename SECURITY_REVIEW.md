# OpenView — Security Review & Remediation Plan

**Scope:** Full source review of the OpenView (formerly "ES Doctor") web
application — FastAPI app, configuration/secrets loader, security layer
(auth, RBAC, rate limiting, scan locking, audit), templates/static assets,
Docker/Compose packaging and the test suite.

**Review type:** Manual static review (no live pen-test).

**Overall assessment:** The application has a solid security foundation —
bcrypt password hashing, signed JWTs, hierarchical RBAC, secrets kept out of
the image, a non-root container, per-IP login throttling, a per-cluster scan
lock and an audit trail. The most important gaps are: **(1) it fails *open*
when the `security` block is absent**, **(2) `X-Forwarded-For` is trusted
unconditionally** (rate-limit bypass + audit spoofing), **(3) no transport
security / security headers / CSRF defenses**, and **(4) rate limiting, scan
locking and audit logging are single-instance and unbounded**, which limits
safe production scaling.

Severity legend: **Critical** · **High** · **Medium** · **Low** · **Info**

---

## 1. Security weaknesses (general)

| # | Severity | Finding | Location |
|---|----------|---------|----------|
| S1 | **High** | **Fail-open auth.** When the `security:` block is omitted, `security_enabled` is false and `require_role` returns `None`, so *every* page and API is fully public with no auth. A config mistake silently disables all access control. | `config/loader.py` (`security_enabled`), `security/auth.py` (`require_role`) |
| S2 | **High** | **No transport security or security headers.** No HSTS, `Content-Security-Policy`, `X-Content-Type-Options`, `X-Frame-Options`/frame-ancestors, or `Referrer-Policy`. Exposes the UI to clickjacking, MIME sniffing and downgrade. | `app.py` (no header middleware) |
| S3 | **Medium** | **No CSRF protection on state-changing forms.** `POST /login`, `/clusters/select`, `/config/reload` rely solely on `SameSite=Lax` cookies. Lax blocks most cross-site POSTs, but there is no token defense-in-depth, and `GET /logout` is CSRF-able (forced logout). | `app.py`, templates |
| S4 | **Medium** | **Potential secret leakage in error text.** Pydantic `ValidationError` is wrapped into `ConfigError` and surfaced to the UI/logs; v2 error messages can include offending field *values* (e.g. a malformed `password_hash`/`secret_key`). | `config/loader.py` `load_config` |
| S5 | **Low** | **Weak-secret acceptance.** `secret_key` is required when enabled but its strength/length is not validated; a short/guessable key weakens all JWTs. | `config/loader.py` `SecurityConfig` |
| S6 | **Low** | **No request body size limit.** FastAPI/uvicorn accept arbitrarily large bodies by default → memory-pressure DoS. | app-wide |

---

## 2. Authentication weaknesses

| # | Severity | Finding | Location |
|---|----------|---------|----------|
| A1 | **High** | **`X-Forwarded-For` trusted unconditionally.** `client_ip` takes the first XFF hop with no trusted-proxy allowlist. An attacker can forge it to (a) bypass per-IP login/token rate limiting and (b) poison audit-log IPs. | `security/auth.py` `client_ip` |
| A2 | **Medium** | **No server-side token revocation / real logout.** Logout only clears the cookie; a captured JWT stays valid until `exp`. There is no `jti`/denylist or token-version. *Partial* mitigation: each request re-checks the user exists and is not `disabled`. | `security/tokens.py`, `security/auth.py`, `app.py` `logout` |
| A3 | **Medium** | **Brute-force throttle is IP-only and in-memory.** No per-account lockout; distributed/rotating-IP attacks and multi-replica deployments bypass it. | `security/rate_limit.py` |
| A4 | **Low** | **Username enumeration via timing.** `authenticate` returns immediately for unknown users (no dummy bcrypt compare), leaking valid usernames through response timing (acknowledged in a code comment). | `security/auth.py` `authenticate` |
| A5 | **Low** | **No password policy / MFA / idle timeout.** `hash_tool` accepts any non-empty password; tokens have only an absolute `exp` (no inactivity timeout); no second factor. | `security/hash_tool.py`, `security/tokens.py` |
| A6 | **Info** | **`cookie_secure` defaults to `false`.** Reasonable for local dev, but must be `true` in production (currently a manual step). | `config/loader.py` |

*Done well:* HS256 with a pinned `algorithm` (no `alg=none` confusion), `httponly`
+ `SameSite=Lax` cookie, bcrypt cost 12 with 72-byte guard, immediate effect of
`disabled`/removed users.

---

## 3. RBAC weaknesses

| # | Severity | Finding | Location |
|---|----------|---------|----------|
| R1 | **High** | **Fail-open when security disabled** (same root cause as S1): RBAC dependencies become no-ops and return `None`, granting full access. | `security/auth.py` `require_role` |
| R2 | **Low** | **No resource-level authorization.** Any `readonly` user can view/scan *any* cluster; roles are global, not per-cluster/per-environment. A concern only for multi-tenant use. | `app.py` cluster routes |
| R3 | **Info** | **Privileged actions audited but not rate-limited.** `POST /config/reload` (operator) can be repeatedly triggered (file re-read each call). | `app.py` `config_reload` |

*Done well:* clean hierarchical `rank` model (admin > operator > readonly),
admin-only audit view, JSON 403 for API vs HTML page for browser.

---

## 4. Docker security issues

| # | Severity | Finding | Location |
|---|----------|---------|----------|
| D1 | **Medium** | **Unpinned base image & dependencies.** `python:3.12-slim` is a floating tag (no digest) and `pip install` has no `--require-hashes`; builds are non-reproducible and exposed to upstream tampering. | `Dockerfile` |
| D2 | **Medium** | **No runtime hardening in Compose.** No `read_only` root FS, `cap_drop: [ALL]`, `no-new-privileges`, or CPU/memory limits → larger blast radius and DoS exposure. | `docker-compose.yml` |
| D3 | **Low** | **`COPY . .` copies broad context.** Mitigated by `.dockerignore` (excludes tests, `.env`, `secrets/`, logs, `*.md`, `.venv`), but an explicit allowlist copy is safer against accidental inclusion. | `Dockerfile`, `.dockerignore` |
| D4 | **Low** | **Plain HTTP in-container; TLS assumed upstream.** No in-image TLS and no documented requirement for a TLS-terminating proxy. | `Dockerfile`, README |
| D5 | **Info** | **No image/dependency vulnerability scanning** (Trivy/Grype/`pip-audit`) in the workflow. | CI/CD |

*Done well:* dedicated non-root user (uid 10001), `PYTHONDONTWRITEBYTECODE`,
layer-cached deps, healthcheck, secrets via mounted files (not baked in).

---

## 5. Secrets management issues

| # | Severity | Finding | Location |
|---|----------|---------|----------|
| M1 | **Medium** | **Env-var precedence encourages the weakest source.** `get_secret` prefers `$NAME` over `*_FILE`/secret files; env vars are visible via `docker inspect`/`/proc`. Prefer file/secret sources by default in prod. | `config/secrets.py` |
| M2 | **Low** | **Inline defaults can hide weak/committed secrets.** `${NAME:-default}` allows a real-looking fallback to live in `clusters.yaml`. | `config/secrets.py`, example config |
| M3 | **Low** | **Audit log file permissions not enforced.** The log (usernames/IPs) is created with the process umask (often `0644` = world-readable). | `security/audit.py` `record` |
| M4 | **Info** | **No secret rotation story.** Single `secret_key`; rotating it invalidates all sessions and there is no overlap/kid support. | `security/tokens.py` |

*Done well:* no plaintext credentials in the image or (template) config; `${...}`
resolution from env / `*_FILE` / Docker secrets; `.gitignore`/`.dockerignore`
exclude `.env`, `secrets/`, certs and logs; `secret_key` required when enabled.

---

## 6. API security issues

| # | Severity | Finding | Location |
|---|----------|---------|----------|
| P1 | **High** | **Rate limiting is in-memory & per-process.** With >1 worker/replica the login and analysis limits are trivially bypassed; also reset on restart. | `security/rate_limit.py` |
| P2 | **Medium** | **Scan lock is in-memory & per-process.** The "one scan per cluster" guarantee does not hold across workers/replicas (documented, but a correctness/DoS gap). | `security/scan_lock.py` |
| P3 | **Medium** | **No global API throttle or abuse protection** beyond login + analysis (e.g. `/api/clusters` listing is unthrottled). | `app.py` API routes |
| P4 | **Low** | **SSRF-adjacent by design.** The server fetches operator-defined `hosts`. Low risk since config is trusted, but hosts are not constrained to `http(s)`/expected ports/networks. | `collector/client.py`, `config/loader.py` |
| P5 | **Info** | **No API versioning or documented schema/limits** for `/api/*` (e.g. `/api/v1`). | `app.py` |

*Done well:* every `/api/*` route requires a JWT (Bearer or cookie); JSON
`401`/`403`/`429`/`409` instead of HTML; token issuance is rate-limited and
audited; no permissive CORS middleware (same-origin by default).

---

## 7. Input validation issues

| # | Severity | Finding | Location |
|---|----------|---------|----------|
| I1 | **Low** | **No length caps on `username`/`password`** at the form/API boundary. bcrypt truncation is handled, but unbounded inputs are a minor DoS/log-noise vector. | `app.py` `login`/`api_token` |
| I2 | **Low** | **`hosts` are not URL-validated.** Strings only (min length 1); a malformed/non-`http(s)` host is only discovered at request time. | `config/loader.py` `ClusterConfig` |
| I3 | **Info** | **`GET /login?next=` not sanitized at input** (only the `POST` handler blocks open-redirects). Currently safe because it is HTML-escaped into a hidden field and re-checked on POST. | `app.py` `login_page`, `login` |

*Done well:* Pydantic validates the whole config and `TokenRequest`; cluster
ids are regex-constrained and only used for config lookups (no path traversal);
`POST /login` blocks open redirects (`/` and not `//`); `chart_data` is embedded
via `|tojson` (Jinja escapes `<`,`>`,`&`), so no script-injection through index
names; Jinja autoescaping is on for all HTML.

---

## 8. Logging issues

| # | Severity | Finding | Location |
|---|----------|---------|----------|
| L1 | **Medium** | **No log rotation/retention.** The audit JSONL grows unbounded; the per-request audit middleware adds an entry for *every* request, accelerating growth (disk-exhaustion risk). | `security/audit.py`, `app.py` `audit_requests` |
| L2 | **Medium** | **Config errors logged with potential secret values** (`logger.warning("Configuration problem: %s", exc)`), see S4. | `app.py` `_safe_get_config` |
| L3 | **Low** | **Audit also emitted to stdout** via the app logger; in shared logging backends this widens exposure of usernames/IPs and duplicates storage. | `security/audit.py` `record` |
| L4 | **Low** | **Spoofable IPs in audit** (depends on A1) reduce the audit trail's trustworthiness. | `security/audit.py` |
| L5 | **Info** | **No request IDs / correlation** to tie audit entries to app logs. | app-wide |

*Done well:* structured JSONL, locked writes (no interleaving), passwords/tokens
never logged, rich security events (login, token, analysis, access-denied,
rate-limited, scan-blocked, config-reload), and an admin viewer.

---

## 9. Production-readiness gaps

| # | Severity | Finding |
|---|----------|---------|
| G1 | **High** | **Fail-open default** (S1/R1) — production must *fail closed*: refuse to start (or refuse all requests) if security is not properly configured. |
| G2 | **High** | **Single-instance state** — rate limiter (P1), scan lock (P2) and in-process audit do not scale horizontally; needs a shared backend (e.g. Redis) before running multiple workers/replicas. |
| G3 | **Medium** | **`/healthz` is not a readiness probe** — it always returns `ok` even when the config is missing/invalid, so orchestrators route traffic to a broken instance. Add a `/readyz` that validates config/dependencies. |
| G4 | **Medium** | **No TLS/HSTS/security-header story** and `cookie_secure` defaults off (S2, A6, D4). |
| G5 | **Medium** | **No log rotation/retention or sizing guidance** (L1). |
| G6 | **Low** | **Single uvicorn process**, no worker/`gunicorn` tuning, graceful-shutdown or timeout configuration documented. |
| G7 | **Low** | **No CI security gates** — dependency/image scanning, `pip-audit`, SAST (D5). |
| G8 | **Info** | **No API versioning** (P5) and no documented backup/retention for audit logs. |

---

## Prioritized remediation plan

### P0 — Do before any production exposure
1. **Fail closed (S1/R1/G1).** In production, make the app refuse to start (or return 503 for all routes) when the `security` block is missing/invalid. Add an explicit `require_auth`/`environment=production` guard; never silently no-op RBAC.
2. **Fix `X-Forwarded-For` trust (A1/L4).** Only honor `X-Forwarded-For`/`Forwarded` from a configured trusted-proxy list (or use uvicorn `--proxy-headers` with `--forwarded-allow-ips`); otherwise use the socket peer IP. This restores rate-limit integrity and audit trustworthiness.
3. **Enforce TLS + security headers (S2/G4).** Add a middleware setting `Strict-Transport-Security`, `Content-Security-Policy`, `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`/`frame-ancestors 'none'`, `Referrer-Policy`. Default `cookie_secure=true` in prod and document a TLS-terminating proxy.
4. **Don't leak secrets in errors/logs (S4/L2).** Catch `ValidationError` and emit a sanitized message (field names + error types only); never log raw config values.

### P1 — High priority (next iteration)
5. **Shared rate limiter + scan lock (P1/P2/G2).** Back both with Redis (or equivalent) so limits/locks hold across workers/replicas; keep the in-memory impl as a single-node fallback.
6. **CSRF defenses (S3).** Add CSRF tokens (or double-submit cookie) to all POST forms; make `logout` a POST.
7. **Token revocation + real logout (A2).** Add a `jti` denylist or per-user token version bumped on logout/password change.
8. **Account lockout (A3) + login length caps (I1).** Add per-account failed-attempt lockout in addition to per-IP throttling.
9. **Readiness probe (G3).** Add `/readyz` that validates config and (optionally) a sample cluster reachability; keep `/healthz` as pure liveness.
10. **Audit log rotation/permissions (L1/L3/M3).** Rotate/retain audit files, create them `0600`, and make the stdout mirror opt-in.

### P2 — Medium / hardening
11. **Docker hardening (D1/D2):** pin base image by digest, add `--require-hashes` (or build a hashed lockfile), and in Compose set `read_only`, `cap_drop: [ALL]`, `no-new-privileges:true`, and CPU/memory limits.
12. **Secret-source precedence (M1):** prefer `*_FILE`/Docker-secret sources over env vars in production; validate `secret_key` length/entropy (S5).
13. **Global API throttle + body-size limit (P3/S6).** Add a default per-IP/user request limit and a max request-body size.
14. **Input validation (I2/I3):** validate `hosts` as `http(s)` URLs; sanitize `next` at input too.
15. **CI security gates (D5/G7):** add `pip-audit`, Trivy/Grype image scan and a SAST step.

### P3 — Lower priority / roadmap
16. Resource-level (per-cluster) authorization (R2); MFA + idle timeout (A5); dummy-hash timing equalization (A4); API versioning `/api/v1` (P5); request-ID correlation (L5); secret rotation with key IDs (M4).

---

## Summary scorecard

| Area | Rating |
|------|--------|
| Authentication | Good base; fix XFF trust, revocation, lockout |
| RBAC | Good model; must fail closed |
| Secrets management | Strong; tighten precedence, file perms |
| API security | Good; make limits/locks shared, add global throttle |
| Input validation | Good; minor caps/URL checks |
| Logging/audit | Good content; add rotation, fix IP trust & leak risk |
| Docker | Good base; pin & harden runtime |
| Production readiness | **Blocked by fail-open + single-instance state + no TLS/headers** |
