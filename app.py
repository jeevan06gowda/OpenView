"""ES Doctor - FastAPI application entry point.

A generic, Dockerized web app that helps engineers troubleshoot Elasticsearch
clusters. This module wires together:

* configuration loading (from an external YAML file),
* Jinja2 HTML templates,
* static assets (Bootstrap/Chart.js helpers),
* the HTTP routes for the homepage, cluster selection and the operations
  dashboard.

All cluster details come from the YAML config at runtime, so the same image
works for any environment. The app collects live diagnostics but does not
hardcode any endpoints, credentials or hostnames.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from analyzers import (
    HealthScore,
    Recommendation,
    build_recommendations,
    score_health,
)
from collector import (
    Diagnostics,
    ElasticsearchClient,
    ProbeResult,
    collect_diagnostics,
)
from config import ConfigError, ESDoctorConfig, get_config, reload_config

logger = logging.getLogger("esdoctor")
logging.basicConfig(level=logging.INFO)

BASE_DIR = Path(__file__).resolve().parent
TEMPLATES_DIR = BASE_DIR / "templates"
STATIC_DIR = BASE_DIR / "static"

APP_NAME = "ES Doctor"
APP_VERSION = "0.1.0"

app = FastAPI(title=APP_NAME, version=APP_VERSION)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

templates = Jinja2Templates(directory=str(TEMPLATES_DIR))
# Make app metadata available to every template without repeating it per route.
templates.env.globals.update(app_name=APP_NAME, app_version=APP_VERSION)


def _safe_get_config() -> tuple[Optional[ESDoctorConfig], Optional[str]]:
    """Load config, returning ``(config, error_message)``.

    Errors are returned rather than raised so routes can render a friendly
    page instead of a 500 stack trace when the YAML is missing or invalid.
    """

    try:
        return get_config(), None
    except ConfigError as exc:
        logger.warning("Configuration problem: %s", exc)
        return None, str(exc)


def _build_chart_data(diagnostics: Diagnostics) -> dict:
    """Shape diagnostics into compact series for the Chart.js dashboard.

    Returned as plain JSON-serialisable dicts that are embedded in the page,
    so the front-end needs no extra API round-trip.
    """

    node_labels = [n.name or n.node_id for n in diagnostics.nodes]
    heap_values = [n.heap_percent for n in diagnostics.nodes]
    disk_values = [n.disk_percent for n in diagnostics.nodes]

    # Top 10 indices by store size (ignoring entries with unknown size).
    sized = [i for i in diagnostics.indices if i.store_size_bytes is not None]
    top = sorted(sized, key=lambda i: i.store_size_bytes or 0, reverse=True)[:10]

    return {
        "heap": {"labels": node_labels, "values": heap_values},
        "disk": {"labels": node_labels, "values": disk_values},
        "indices": {
            "labels": [i.name for i in top],
            "values": [i.store_size_bytes for i in top],
            "human": [i.store_size_human for i in top],
        },
    }


@app.get("/healthz", response_class=HTMLResponse)
async def healthz() -> HTMLResponse:
    """Lightweight liveness probe for Docker/orchestrators."""
    return HTMLResponse("ok")


@app.get("/", response_class=HTMLResponse)
async def home(request: Request) -> HTMLResponse:
    """Render the homepage with a high-level overview."""
    config, error = _safe_get_config()
    cluster_count = len(config.clusters) if config else 0
    return templates.TemplateResponse(
        request,
        "home.html",
        {
            "active_page": "home",
            "cluster_count": cluster_count,
            "config_error": error,
        },
    )


@app.get("/clusters", response_class=HTMLResponse)
async def clusters(request: Request) -> HTMLResponse:
    """Render the cluster selection page with a dropdown of all clusters."""
    config, error = _safe_get_config()
    cluster_list = config.clusters if config else []
    return templates.TemplateResponse(
        request,
        "clusters.html",
        {
            "active_page": "clusters",
            "clusters": cluster_list,
            "config_error": error,
        },
    )


@app.post("/clusters/select")
async def select_cluster(cluster_id: str = Form(...)) -> RedirectResponse:
    """Handle the dropdown submission and redirect to the cluster page."""
    config, _ = _safe_get_config()
    if not config or config.get_cluster(cluster_id) is None:
        raise HTTPException(status_code=404, detail="Unknown cluster selected.")
    return RedirectResponse(url=f"/clusters/{cluster_id}", status_code=303)


@app.get("/clusters/{cluster_id}", response_class=HTMLResponse)
async def cluster_detail(request: Request, cluster_id: str) -> HTMLResponse:
    """Render the detail page for a selected cluster.

    Establishes a connection, detects the Elasticsearch version and validates
    the health endpoint, then shows name/version/connection status. Detailed
    health checks are intentionally out of scope here.
    """

    config, error = _safe_get_config()
    cluster = config.get_cluster(cluster_id) if config else None
    if cluster is None:
        raise HTTPException(status_code=404, detail="Cluster not found.")

    client = ElasticsearchClient(cluster)
    probe: ProbeResult = await client.probe()

    # Only attempt to collect detailed metrics if we actually connected.
    diagnostics: Optional[Diagnostics] = None
    health: Optional[HealthScore] = None
    recommendations: list[Recommendation] = []
    chart_data: dict = {}
    largest_indices: list = []
    if probe.is_connected:
        diagnostics = await collect_diagnostics(client)
        health = score_health(diagnostics)
        recommendations = build_recommendations(diagnostics)
        chart_data = _build_chart_data(diagnostics)
        largest_indices = sorted(
            diagnostics.indices,
            key=lambda i: i.store_size_bytes or 0,
            reverse=True,
        )

    return templates.TemplateResponse(
        request,
        "cluster_detail.html",
        {
            "active_page": "clusters",
            "cluster": cluster,
            "probe": probe,
            "diagnostics": diagnostics,
            "health": health,
            "recommendations": recommendations,
            "chart_data": chart_data,
            "largest_indices": largest_indices,
            "config_error": error,
        },
    )


@app.post("/config/reload")
async def config_reload() -> RedirectResponse:
    """Reload the YAML config from disk without restarting the container."""
    try:
        reload_config()
    except ConfigError as exc:
        logger.warning("Reload failed: %s", exc)
    return RedirectResponse(url="/clusters", status_code=303)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app:app", host="0.0.0.0", port=8000, reload=True)
