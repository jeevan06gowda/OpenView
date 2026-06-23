"""OpenView - FastAPI application entry point.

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
from urllib.parse import quote

from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.responses import (
    HTMLResponse,
    JSONResponse,
    RedirectResponse,
    Response,
)
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel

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
from config import (
    ConfigError,
    OpenViewConfig,
    Role,
    get_config,
    reload_config,
)
from security import (
    AuthUser,
    Forbidden,
    NotAuthenticated,
    ScanInProgress,
    audit,
    authenticate,
    client_ip,
    cluster_scan_guard,
    get_analysis_limiter,
    get_login_limiter,
    issue_token,
    require_role,
    resolve_user,
)
from security.audit import AuditEvent

logger = logging.getLogger("openview")
logging.basicConfig(level=logging.INFO)

BASE_DIR = Path(__file__).resolve().parent
TEMPLATES_DIR = BASE_DIR / "templates"
STATIC_DIR = BASE_DIR / "static"

APP_NAME = "OpenView"
APP_VERSION = "0.1.0"

app = FastAPI(title=APP_NAME, version=APP_VERSION)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

templates = Jinja2Templates(directory=str(TEMPLATES_DIR))
# Make app metadata available to every template without repeating it per route.
templates.env.globals.update(app_name=APP_NAME, app_version=APP_VERSION)

# Dependencies enforcing role-based access (no-ops when security is disabled).
require_readonly = require_role(Role.READONLY)
require_operator = require_role(Role.OPERATOR)
require_admin = require_role(Role.ADMIN)

# Paths that should not generate an audit "request" entry (noise / liveness).
_AUDIT_SKIP_PREFIXES = ("/static",)
_AUDIT_SKIP_PATHS = {"/healthz", "/favicon.ico"}


class RateLimited(Exception):
    """Raised when a caller exceeds a configured rate limit (HTTP 429)."""

    def __init__(self, message: str, *, scope: str = "request") -> None:
        self.message = message
        self.scope = scope
        super().__init__(message)


def _wants_json(request: Request) -> bool:
    """True for API clients that should receive JSON errors, not HTML/redirects."""
    if request.url.path.startswith("/api/"):
        return True
    accept = request.headers.get("accept", "")
    return "application/json" in accept and "text/html" not in accept


def _audit_actor(request: Request):
    """Return ``(username, role)`` for the current request's user, if any."""
    user: Optional[AuthUser] = getattr(request.state, "user", None)
    if user is None:
        return None, None
    return user.username, user.role.value


@app.middleware("http")
async def populate_user(request: Request, call_next):
    """Resolve the current user once per request for templates and RBAC."""
    try:
        request.state.user = resolve_user(request)
    except Exception:  # never let auth resolution break the request
        request.state.user = None
    return await call_next(request)


@app.middleware("http")
async def audit_requests(request: Request, call_next):
    """Audit every user action (one JSONL entry per non-static request).

    Runs outside :func:`populate_user`, so ``request.state.user`` is already
    resolved by the time we record the entry. Specific routes still emit richer,
    domain-specific events (login, analysis, config reload, ...) in addition to
    this access trail.
    """

    response = await call_next(request)
    try:
        path = request.url.path
        if not path.startswith(_AUDIT_SKIP_PREFIXES) and path not in _AUDIT_SKIP_PATHS:
            username, role = _audit_actor(request)
            audit.record(
                AuditEvent.REQUEST,
                username=username,
                role=role,
                ip=client_ip(request),
                status=str(response.status_code),
                detail=f"{request.method} {path}",
            )
    except Exception:  # auditing must never break the response
        pass
    return response


@app.exception_handler(NotAuthenticated)
async def _not_authenticated(request: Request, exc: NotAuthenticated) -> Response:
    """Redirect browsers to login; return 401 JSON to API clients."""
    if _wants_json(request):
        return JSONResponse(
            status_code=401,
            content={"detail": "Authentication required."},
            headers={"WWW-Authenticate": "Bearer"},
        )
    return RedirectResponse(
        url=f"/login?next={quote(exc.next_url)}", status_code=303
    )


@app.exception_handler(Forbidden)
async def _forbidden(request: Request, exc: Forbidden) -> Response:
    """Render a 403 page (or JSON) and record the denial in the audit log."""
    username, role = _audit_actor(request)
    audit.record(
        AuditEvent.ACCESS_DENIED,
        username=username,
        role=role,
        ip=client_ip(request),
        status="denied",
        detail=f"required '{exc.required.value}' for {request.url.path}",
    )
    if _wants_json(request):
        return JSONResponse(
            status_code=403,
            content={"detail": f"Requires '{exc.required.value}' role."},
        )
    return templates.TemplateResponse(
        request,
        "forbidden.html",
        {"active_page": "", "required": exc.required.value},
        status_code=403,
    )


@app.exception_handler(RateLimited)
async def _rate_limited(request: Request, exc: RateLimited) -> Response:
    """Return 429 (JSON for API, a notice page for browsers)."""
    if _wants_json(request):
        return JSONResponse(status_code=429, content={"detail": exc.message})
    return templates.TemplateResponse(
        request,
        "notice.html",
        {
            "active_page": "",
            "title": "Too many requests",
            "icon": "bi-hourglass-split",
            "color": "warning",
            "message": exc.message,
        },
        status_code=429,
    )


@app.exception_handler(ScanInProgress)
async def _scan_in_progress(request: Request, exc: ScanInProgress) -> Response:
    """Return 409 when a scan for the same cluster is already running."""
    username, role = _audit_actor(request)
    audit.record(
        AuditEvent.SCAN_BLOCKED,
        username=username,
        role=role,
        ip=client_ip(request),
        status="blocked",
        detail=f"cluster={exc.cluster_id}",
    )
    if _wants_json(request):
        return JSONResponse(status_code=409, content={"detail": str(exc)})
    return templates.TemplateResponse(
        request,
        "notice.html",
        {
            "active_page": "",
            "title": "Scan in progress",
            "icon": "bi-arrow-repeat",
            "color": "info",
            "message": str(exc),
        },
        status_code=409,
    )


def _safe_get_config() -> tuple[Optional[OpenViewConfig], Optional[str]]:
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


async def _run_scan(
    request: Request,
    cluster,
    current_user: Optional[AuthUser],
) -> tuple[ProbeResult, Optional[Diagnostics]]:
    """Probe a cluster and collect diagnostics, with protection applied.

    Enforces the analysis rate limit (per user/IP) and the per-cluster scan
    lock so a cluster is never scanned concurrently. Raises :class:`RateLimited`
    or :class:`ScanInProgress` which the exception handlers turn into 429/409.
    """

    username = current_user.username if current_user else None
    role = current_user.role.value if current_user else None
    ip = client_ip(request)

    limiter = get_analysis_limiter()
    rate_key = username or ip or "anonymous"
    if limiter is not None and not limiter.allow(rate_key):
        audit.record(
            AuditEvent.ANALYSIS_RATE_LIMITED,
            username=username,
            role=role,
            ip=ip,
            status="blocked",
            detail=f"cluster={cluster.id}",
        )
        raise RateLimited(
            "Too many analysis requests. Please wait a moment and retry.",
            scope="analysis",
        )

    # Serialise scans of the same cluster; ScanInProgress is raised if busy.
    async with cluster_scan_guard(cluster.id):
        client = ElasticsearchClient(cluster)
        probe: ProbeResult = await client.probe()
        diagnostics: Optional[Diagnostics] = None
        if probe.is_connected:
            diagnostics = await collect_diagnostics(client)

    audit.record(
        AuditEvent.ANALYZE_CLUSTER,
        username=username,
        role=role,
        ip=ip,
        status="ok",
        detail=f"cluster={cluster.id} state={probe.state.value}",
    )
    return probe, diagnostics


@app.get("/healthz", response_class=HTMLResponse)
async def healthz() -> HTMLResponse:
    """Lightweight liveness probe for Docker/orchestrators (public)."""
    return HTMLResponse("ok")


@app.get("/login", response_class=HTMLResponse)
async def login_page(request: Request, next: str = "/") -> Response:
    """Render the login form (or redirect away if not needed)."""
    config, _ = _safe_get_config()
    if not config or not config.security_enabled:
        return RedirectResponse(url="/", status_code=303)
    if getattr(request.state, "user", None) is not None:
        return RedirectResponse(url="/", status_code=303)
    return templates.TemplateResponse(
        request,
        "login.html",
        {"active_page": "login", "next": next, "error": None},
    )


@app.post("/login", response_class=HTMLResponse)
async def login(
    request: Request,
    username: str = Form(...),
    password: str = Form(...),
    next: str = Form("/"),
) -> Response:
    """Authenticate credentials and issue a JWT auth cookie."""
    ip = client_ip(request)

    # Brute-force protection: throttle repeated attempts from the same IP.
    limiter = get_login_limiter()
    if limiter is not None and not limiter.allow(ip or "unknown"):
        audit.record(
            AuditEvent.RATE_LIMITED,
            username=username,
            ip=ip,
            status="blocked",
            detail="login rate limit exceeded",
        )
        return templates.TemplateResponse(
            request,
            "login.html",
            {
                "active_page": "login",
                "next": next,
                "error": "Too many login attempts. Please wait and try again.",
            },
            status_code=429,
        )

    user = authenticate(username, password)
    if user is None:
        audit.record(
            AuditEvent.LOGIN_FAILURE, username=username, ip=ip, status="failure"
        )
        return templates.TemplateResponse(
            request,
            "login.html",
            {
                "active_page": "login",
                "next": next,
                "error": "Invalid username or password.",
            },
            status_code=401,
        )

    security = get_config().security
    token = issue_token(user)
    # Prevent open-redirects: only allow same-site absolute paths.
    target = next if next.startswith("/") and not next.startswith("//") else "/"
    response = RedirectResponse(url=target, status_code=303)
    response.set_cookie(
        key=security.cookie_name,
        value=token,
        httponly=True,
        samesite="lax",
        secure=security.cookie_secure,
        max_age=security.access_token_expire_minutes * 60,
    )
    audit.record(
        AuditEvent.LOGIN_SUCCESS,
        username=user.username,
        role=user.role.value,
        ip=ip,
    )
    return response


@app.get("/logout")
async def logout(request: Request) -> RedirectResponse:
    """Clear the auth cookie and return to the login page."""
    config, _ = _safe_get_config()
    user: Optional[AuthUser] = getattr(request.state, "user", None)
    response = RedirectResponse(url="/login", status_code=303)
    if config and config.security:
        response.delete_cookie(config.security.cookie_name)
    if user is not None:
        audit.record(
            AuditEvent.LOGOUT,
            username=user.username,
            role=user.role.value,
            ip=client_ip(request),
        )
    return response


@app.get("/", response_class=HTMLResponse)
async def home(
    request: Request,
    current_user: Optional[AuthUser] = Depends(require_readonly),
) -> HTMLResponse:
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
async def clusters(
    request: Request,
    current_user: Optional[AuthUser] = Depends(require_readonly),
) -> HTMLResponse:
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
async def select_cluster(
    cluster_id: str = Form(...),
    current_user: Optional[AuthUser] = Depends(require_readonly),
) -> RedirectResponse:
    """Handle the dropdown submission and redirect to the cluster page."""
    config, _ = _safe_get_config()
    if not config or config.get_cluster(cluster_id) is None:
        raise HTTPException(status_code=404, detail="Unknown cluster selected.")
    return RedirectResponse(url=f"/clusters/{cluster_id}", status_code=303)


@app.get("/audit", response_class=HTMLResponse)
async def audit_log_page(
    request: Request,
    current_user: Optional[AuthUser] = Depends(require_admin),
) -> HTMLResponse:
    """Admin-only view of recent audit events."""
    entries = audit.read_recent(300)
    if current_user is not None:
        audit.record(
            AuditEvent.VIEW_AUDIT,
            username=current_user.username,
            role=current_user.role.value,
            ip=client_ip(request),
        )
    return templates.TemplateResponse(
        request,
        "audit.html",
        {"active_page": "audit", "entries": entries},
    )


@app.get("/clusters/{cluster_id}", response_class=HTMLResponse)
async def cluster_detail(
    request: Request,
    cluster_id: str,
    current_user: Optional[AuthUser] = Depends(require_readonly),
) -> HTMLResponse:
    """Render the detail page for a selected cluster.

    Establishes a connection, detects the Elasticsearch version and validates
    the health endpoint, then shows name/version/connection status. Detailed
    health checks are intentionally out of scope here.
    """

    config, error = _safe_get_config()
    cluster = config.get_cluster(cluster_id) if config else None
    if cluster is None:
        raise HTTPException(status_code=404, detail="Cluster not found.")

    # Rate-limited + concurrency-guarded scan (may raise RateLimited /
    # ScanInProgress, handled by the registered exception handlers).
    probe, diagnostics = await _run_scan(request, cluster, current_user)

    health: Optional[HealthScore] = None
    recommendations: list[Recommendation] = []
    chart_data: dict = {}
    largest_indices: list = []
    if diagnostics is not None:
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
async def config_reload(
    request: Request,
    current_user: Optional[AuthUser] = Depends(require_operator),
) -> RedirectResponse:
    """Reload the YAML config from disk without restarting the container."""
    status = "ok"
    try:
        reload_config()
    except ConfigError as exc:
        logger.warning("Reload failed: %s", exc)
        status = "error"
    audit.record(
        AuditEvent.CONFIG_RELOAD,
        username=current_user.username if current_user else None,
        role=current_user.role.value if current_user else None,
        ip=client_ip(request),
        status=status,
    )
    return RedirectResponse(url="/clusters", status_code=303)


# ---------------------------------------------------------------------------
# JSON API
# ---------------------------------------------------------------------------
# A small, scriptable API surface. Every endpoint requires a JWT (Bearer token
# obtained from POST /api/token, or the session cookie). Errors are returned as
# JSON rather than HTML redirects.


class TokenRequest(BaseModel):
    """Credentials payload for issuing an API token."""

    username: str
    password: str


@app.post("/api/token")
async def api_token(request: Request, body: TokenRequest) -> JSONResponse:
    """Exchange username/password for a JWT (rate limited, audited)."""
    ip = client_ip(request)

    limiter = get_login_limiter()
    if limiter is not None and not limiter.allow(ip or "unknown"):
        audit.record(
            AuditEvent.RATE_LIMITED,
            username=body.username,
            ip=ip,
            status="blocked",
            detail="api token rate limit exceeded",
        )
        raise RateLimited(
            "Too many authentication attempts. Please wait and retry.",
            scope="login",
        )

    user = authenticate(body.username, body.password)
    if user is None:
        audit.record(
            AuditEvent.LOGIN_FAILURE,
            username=body.username,
            ip=ip,
            status="failure",
            detail="api",
        )
        raise HTTPException(status_code=401, detail="Invalid credentials.")

    security = get_config().security
    token = issue_token(user)
    audit.record(
        AuditEvent.TOKEN_ISSUED,
        username=user.username,
        role=user.role.value,
        ip=ip,
        detail="api",
    )
    return JSONResponse(
        {
            "access_token": token,
            "token_type": "bearer",
            "expires_in": security.access_token_expire_minutes * 60,
        }
    )


@app.get("/api/clusters")
async def api_clusters(
    request: Request,
    current_user: Optional[AuthUser] = Depends(require_readonly),
) -> dict:
    """List configured clusters (JWT required)."""
    config, error = _safe_get_config()
    if config is None:
        raise HTTPException(status_code=503, detail=error or "No configuration.")
    return {
        "clusters": [
            {
                "id": c.id,
                "name": c.name,
                "environment": c.environment,
                "description": c.description,
            }
            for c in config.clusters
        ]
    }


@app.get("/api/clusters/{cluster_id}/analysis")
async def api_cluster_analysis(
    request: Request,
    cluster_id: str,
    current_user: Optional[AuthUser] = Depends(require_readonly),
) -> dict:
    """Run a protected diagnostics scan and return the result as JSON.

    JWT required. Rate limited per user/IP and guarded so the same cluster is
    never scanned concurrently (returns 429 / 409 respectively).
    """

    config, error = _safe_get_config()
    cluster = config.get_cluster(cluster_id) if config else None
    if cluster is None:
        raise HTTPException(status_code=404, detail="Cluster not found.")

    probe, diagnostics = await _run_scan(request, cluster, current_user)

    health: Optional[HealthScore] = None
    recommendations: list[Recommendation] = []
    if diagnostics is not None:
        health = score_health(diagnostics)
        recommendations = build_recommendations(diagnostics)

    return {
        "cluster": {
            "id": cluster.id,
            "name": cluster.name,
            "environment": cluster.environment,
        },
        "connected": probe.is_connected,
        "probe": probe,
        "health": health,
        "recommendations": recommendations,
        "errors": diagnostics.errors if diagnostics is not None else {},
    }


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app:app", host="0.0.0.0", port=8000, reload=True)
