# OpenView

A generic, Dockerized web application that helps engineers troubleshoot
Elasticsearch clusters **without manually running Elasticsearch APIs**.

> **Status:** project skeleton. The UI, configuration system and Docker
> packaging are in place. Elasticsearch API calls (collectors/analyzers) are
> defined as interfaces but **not implemented yet**.

## Design principles

- **Completely generic.** No endpoints, credentials, hostnames, passwords or
  certificates are hardcoded anywhere in the code or image.
- **Config-driven.** All cluster information comes from an external YAML file.
- **One image, any environment.** The same Docker image works for any
  Elasticsearch environment by changing only the configuration file.

## Tech stack

Python 3.12 · FastAPI · Jinja2 · Bootstrap 5 · Chart.js · Docker

## Project structure

```
openview/
├── app.py                     # FastAPI app: routes, templates, static mounts
├── collector/                 # Data-gathering interfaces (ES calls not yet implemented)
│   ├── __init__.py
│   └── base.py
├── analyzers/                 # Analysis interfaces + result/severity types
│   ├── __init__.py
│   └── base.py
├── config/
│   ├── __init__.py
│   ├── loader.py              # YAML loader, env-var expansion, validation
│   └── clusters.yaml.example  # Copy to clusters.yaml and edit
├── templates/                 # Jinja2 templates (Bootstrap layout)
│   ├── base.html
│   ├── home.html
│   ├── clusters.html
│   └── cluster_detail.html
├── static/
│   ├── css/styles.css
│   └── js/main.js
├── requirements.txt
├── Dockerfile
├── .dockerignore
├── .gitignore
└── README.md
```

## Configuration

The app reads a single YAML file describing your clusters. Start from the
example:

```bash
cp config/clusters.yaml.example config/clusters.yaml
# edit config/clusters.yaml for your environment
```

The path is controlled by the `OPENVIEW_CONFIG` environment variable and
defaults to `config/clusters.yaml`.

### Secrets management

Credentials are **never** stored in plaintext in `clusters.yaml`. Values use
`${...}` placeholders that are resolved at load time. For `${NAME}` the
resolution order is:

1. environment variable `NAME`
2. environment variable `NAME_FILE` → read that file (Docker convention)
3. file `/run/secrets/NAME` (Docker / Swarm / Compose secrets)
4. inline default via `${NAME:-default}`

Explicit schemes are also supported: `${env:NAME}`, `${file:/abs/path}`, and
`${secret:NAME}` (a file in the secrets dir, overridable via
`OPENVIEW_SECRETS_DIR`).

```yaml
auth:
  type: basic
  username: "${ES_STAGING_USER:-elastic}"
  password: "${ES_STAGING_PASSWORD}" # env, ES_STAGING_PASSWORD_FILE, or secret
```

**Environment variables** — copy `.env.example` to `.env` and fill it in:

```bash
cp .env.example .env
set -a; source .env; set +a       # export for local runs
```

**Docker secrets** — see `docker-compose.yml` for a complete example that
mounts secret files and maps them via the `*_FILE` convention:

```bash
mkdir -p secrets
python -c "import secrets;print(secrets.token_urlsafe(48))" > secrets/openview_secret_key.txt
python -m security.hash_tool 'admin-password' > secrets/openview_admin_hash.txt
printf 'my-es-password' > secrets/es_staging_password.txt
docker compose up --build
```

## Run locally (without Docker)

```bash
python3.12 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp config/clusters.yaml.example config/clusters.yaml
python app.py            # or: uvicorn app:app --reload
```

Then open http://localhost:8000.

## Run with Docker

```bash
# Build the generic image
docker build -t openview:latest .

# Run it, mounting your environment-specific config read-only
docker run --rm -p 8000:8000 \
  -v "$(pwd)/config/clusters.yaml:/config/clusters.yaml:ro" \
  -e ES_STAGING_PASSWORD=secret \
  openview:latest
```

Open http://localhost:8000. To target a different environment, just mount a
different `clusters.yaml` — no rebuild required.

## Tests

```bash
pip install -r requirements-dev.txt
pytest
```

The suite (under `tests/`) covers secrets resolution, authentication and JWT
handling, role-based access control, the HTTP endpoints, login rate limiting and
audit logging. It runs fully offline — no real Elasticsearch cluster or secret
material is required.

## Routes

### Web UI (cookie session)

| Method | Path                   | Auth      | Description                            |
| ------ | ---------------------- | --------- | ------------------------------------- |
| GET    | `/`                    | readonly  | Homepage / overview                   |
| GET    | `/clusters`            | readonly  | Cluster selection dropdown + table    |
| POST   | `/clusters/select`     | readonly  | Handle dropdown submission (redirect) |
| GET    | `/clusters/{id}`       | readonly  | Cluster detail (rate limited + scan-locked) |
| GET    | `/audit`               | admin     | Recent audit log                      |
| POST   | `/config/reload`       | operator  | Reload `clusters.yaml` without restart |
| GET/POST | `/login`, `/logout`  | public    | Session login / logout                |
| GET    | `/healthz`             | public    | Liveness probe                        |

### JSON API (Bearer token or cookie)

| Method | Path                              | Auth     | Description                          |
| ------ | --------------------------------- | -------- | ----------------------------------- |
| POST   | `/api/token`                      | public   | Exchange credentials for a JWT      |
| GET    | `/api/clusters`                   | readonly | List configured clusters            |
| GET    | `/api/clusters/{id}/analysis`     | readonly | Run a diagnostics scan (rate limited + scan-locked) |

All API endpoints require a valid JWT, supplied either as
`Authorization: Bearer <token>` or via the session cookie. Get a token with:

```bash
TOKEN=$(curl -s -X POST localhost:8000/api/token \
  -H 'Content-Type: application/json' \
  -d '{"username":"viewer","password":"..."}' | jq -r .access_token)

curl -s localhost:8000/api/clusters -H "Authorization: Bearer $TOKEN"
```

## API protection

* **JWT everywhere** — every UI page and API endpoint (except `/login`,
  `/api/token` and `/healthz`) requires authentication; API clients get JSON
  `401`/`403` instead of HTML redirects.
* **Rate limiting** — login/token issuance is throttled per IP, and expensive
  analysis/scan requests are throttled per user (then IP). Over-limit callers
  get `429`. Limits are configurable under `security` in `clusters.yaml`.
* **Concurrent-scan protection** — a per-cluster lock ensures the same cluster
  is never scanned twice at once; a conflicting request returns `409`.
* **Audit trail** — every request is recorded to the audit log (JSONL), plus
  richer events for login, token issuance, analysis, access denials, rate-limit
  and scan blocks, and config reloads.

## Roadmap

1. Implement an HTTP-based collector (`collector/`) for ES diagnostic APIs.
2. Implement analyzers (`analyzers/`) that turn raw data into findings.
3. Render live health/node charts on the cluster detail page.
