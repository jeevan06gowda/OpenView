# ES Doctor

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
esdoctor/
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

The path is controlled by the `ESDOCTOR_CONFIG` environment variable and
defaults to `config/clusters.yaml`.

### Keeping secrets out of the file

Values support `${VAR}` and `${VAR:-default}` placeholders that are expanded
from the environment at load time, so passwords/API keys never have to live in
the YAML:

```yaml
auth:
  type: basic
  username: "${ES_STAGING_USER:-elastic}"
  password: "${ES_STAGING_PASSWORD}"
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
docker build -t esdoctor:latest .

# Run it, mounting your environment-specific config read-only
docker run --rm -p 8000:8000 \
  -v "$(pwd)/config/clusters.yaml:/config/clusters.yaml:ro" \
  -e ES_STAGING_PASSWORD=secret \
  esdoctor:latest
```

Open http://localhost:8000. To target a different environment, just mount a
different `clusters.yaml` — no rebuild required.

## Routes

| Method | Path                   | Description                              |
| ------ | ---------------------- | ---------------------------------------- |
| GET    | `/`                    | Homepage / overview                      |
| GET    | `/clusters`            | Cluster selection dropdown + table       |
| POST   | `/clusters/select`     | Handle dropdown submission (redirect)    |
| GET    | `/clusters/{id}`       | Cluster detail (diagnostics placeholder) |
| POST   | `/config/reload`       | Reload `clusters.yaml` without restart   |
| GET    | `/healthz`             | Liveness probe                           |

## Roadmap

1. Implement an HTTP-based collector (`collector/`) for ES diagnostic APIs.
2. Implement analyzers (`analyzers/`) that turn raw data into findings.
3. Render live health/node charts on the cluster detail page.
