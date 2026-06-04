"""Reusable Elasticsearch HTTP client for ES Doctor.

This module is the single place that talks to Elasticsearch over the network.
It is intentionally version-agnostic: it speaks the small subset of the REST
API that is stable across Elasticsearch 6.x, 7.x and 8.x — namely the root
endpoint (``GET /``) for version detection and ``GET /_cluster/health`` for a
liveness/health probe.

Design decisions
----------------
* **httpx, async.** The web layer (FastAPI) is async, so the client is async
  too. ``httpx`` gives us connection pooling, timeouts, TLS control and both
  basic-auth and custom-header (API key) support in one library.
* **Config-driven only.** Every connection parameter (hosts, auth, TLS,
  timeout) comes from :class:`config.ClusterConfig`. Nothing is hardcoded, so
  the same code works for any environment.
* **Multi-host failover.** A cluster may list several hosts; we try them in
  order and use the first that answers. This tolerates a single dead node.
* **Typed, friendly results.** Instead of leaking exceptions to the UI, public
  methods return a :class:`ProbeResult` describing exactly what happened
  (connected? which version? what kind of error?), so templates can render a
  clean status without try/except logic.
* **No raw API endpoints hardcoded in the app.** Callers use semantic methods
  (``probe``, ``test_connection``, ``get_health``) rather than URLs.
"""

from __future__ import annotations

from enum import Enum
from typing import Any, Dict, List, Optional, Tuple

import httpx
from pydantic import BaseModel, Field

from config import ClusterConfig


class ESRequestError(RuntimeError):
    """Raised when a request to Elasticsearch fails.

    ``auth_error`` distinguishes authentication/authorization failures from
    generic connectivity or HTTP errors so the UI can react appropriately.
    """

    def __init__(self, message: str, *, auth_error: bool = False) -> None:
        super().__init__(message)
        self.auth_error = auth_error


def format_bytes(num_bytes: Optional[float]) -> str:
    """Render a byte count as a human-friendly string (e.g. '1.4 GB')."""
    if num_bytes is None:
        return "—"
    value = float(num_bytes)
    for unit in ("B", "KB", "MB", "GB", "TB", "PB"):
        if abs(value) < 1024.0 or unit == "PB":
            if unit == "B":
                return f"{int(value)} {unit}"
            return f"{value:.1f} {unit}"
        value /= 1024.0
    return f"{value:.1f} PB"


class ConnectionState(str, Enum):
    """Coarse outcome of a connection attempt, used to drive the UI."""

    CONNECTED = "connected"
    AUTH_ERROR = "auth_error"
    UNREACHABLE = "unreachable"
    ERROR = "error"


# Map a connection state to a Bootstrap contextual colour so templates don't
# have to embed presentation logic.
STATE_BOOTSTRAP_COLOR = {
    ConnectionState.CONNECTED: "success",
    ConnectionState.AUTH_ERROR: "warning",
    ConnectionState.UNREACHABLE: "danger",
    ConnectionState.ERROR: "secondary",
}


class ProbeResult(BaseModel):
    """The outcome of probing a cluster, ready to render in the UI."""

    cluster_id: str
    cluster_display_name: str
    state: ConnectionState
    reachable_host: Optional[str] = Field(
        default=None, description="The host URL that answered, if any."
    )
    es_version: Optional[str] = Field(
        default=None, description="Full version string, e.g. '8.13.4'."
    )
    es_major_version: Optional[int] = Field(
        default=None, description="Major version number, e.g. 8."
    )
    distribution: Optional[str] = Field(
        default=None, description="Distribution/flavor, e.g. 'elasticsearch'."
    )
    es_cluster_name: Optional[str] = Field(
        default=None, description="Cluster name reported by Elasticsearch."
    )
    health_status: Optional[str] = Field(
        default=None, description="green/yellow/red from _cluster/health."
    )
    supported: bool = Field(
        default=False,
        description="Whether the detected major version is supported (6/7/8).",
    )
    message: str = Field(
        default="", description="Human-readable detail for the UI."
    )

    @property
    def color(self) -> str:
        """Bootstrap contextual colour for this result's state."""
        return STATE_BOOTSTRAP_COLOR.get(self.state, "secondary")

    @property
    def is_connected(self) -> bool:
        return self.state == ConnectionState.CONNECTED


# Elasticsearch major versions this tool aims to support.
SUPPORTED_MAJOR_VERSIONS = (6, 7, 8)


class ElasticsearchClient:
    """A thin, reusable async client for a single configured cluster.

    Usage::

        client = ElasticsearchClient(cluster_config)
        result = await client.probe()

    The client is cheap to construct; it builds one shared ``httpx`` config
    derived from the cluster definition.
    """

    def __init__(self, cluster: ClusterConfig) -> None:
        self.cluster = cluster
        self._auth, self._headers = self._build_auth(cluster)
        self._verify = self._build_verify(cluster)
        self._timeout = httpx.Timeout(cluster.request_timeout)

    # -- construction helpers ------------------------------------------------

    @staticmethod
    def _build_auth(
        cluster: ClusterConfig,
    ) -> Tuple[Optional[httpx.Auth], Dict[str, str]]:
        """Translate the config's auth block into httpx auth + headers.

        * ``basic``  -> httpx.BasicAuth (sent on every request)
        * ``api_key``-> ``Authorization: ApiKey <key>`` header
        * ``none``   -> no auth
        """

        auth = cluster.auth
        if auth.type == "basic" and auth.username is not None:
            return httpx.BasicAuth(auth.username, auth.password or ""), {}
        if auth.type == "api_key" and auth.api_key:
            return None, {"Authorization": f"ApiKey {auth.api_key}"}
        return None, {}

    @staticmethod
    def _build_verify(cluster: ClusterConfig) -> Any:
        """Resolve the httpx ``verify`` argument from the TLS config.

        A CA bundle path takes precedence; otherwise we honour the boolean
        ``verify`` flag. Passing a path lets operators trust a private CA
        without disabling verification entirely.
        """

        tls = cluster.tls
        if tls.ca_cert:
            return tls.ca_cert
        return tls.verify

    def _normalise_host(self, host: str) -> str:
        """Strip a trailing slash so we can safely append paths."""
        return host.rstrip("/")

    def _open(self) -> httpx.AsyncClient:
        """Create an httpx client configured from the cluster definition."""
        return httpx.AsyncClient(
            auth=self._auth,
            verify=self._verify,
            timeout=self._timeout,
            follow_redirects=True,
        )

    # -- low-level request ---------------------------------------------------

    async def _get_json(
        self, client: httpx.AsyncClient, host: str, path: str
    ) -> httpx.Response:
        """Perform a GET against ``host + path`` and return the response."""
        url = f"{self._normalise_host(host)}{path}"
        return await client.get(url, headers=self._headers or None)

    async def get_json(
        self, path: str, params: Optional[Dict[str, Any]] = None
    ) -> Any:
        """GET ``path`` and return the decoded JSON body.

        Reuses the cluster's auth/TLS settings and tries each host in order
        (failover). Raises :class:`ESRequestError` on auth failure, HTTP error
        or unreachable hosts so collectors can handle problems uniformly. This
        is the single primitive every collector builds on, which keeps API
        endpoints out of the rest of the codebase.
        """

        last_error: Optional[str] = None
        async with self._open() as client:
            for host in self.cluster.hosts:
                url = f"{self._normalise_host(host)}{path}"
                try:
                    resp = await client.get(
                        url, params=params, headers=self._headers or None
                    )
                except httpx.HTTPError as exc:
                    last_error = f"{host}: {exc}"
                    continue

                if resp.status_code in (401, 403):
                    raise ESRequestError(
                        f"Authentication failed (HTTP {resp.status_code}).",
                        auth_error=True,
                    )
                if resp.status_code >= 400:
                    last_error = f"{host}: HTTP {resp.status_code} for {path}"
                    continue

                try:
                    return resp.json()
                except ValueError as exc:
                    raise ESRequestError(
                        f"Invalid JSON from {host}{path}: {exc}"
                    ) from exc

        raise ESRequestError(
            last_error or f"Could not reach any host for {path}."
        )

    # -- public API ----------------------------------------------------------

    async def probe(self) -> ProbeResult:
        """Connect, detect version and validate the health endpoint.

        Tries each configured host in order. Returns a :class:`ProbeResult`
        that fully describes the outcome — never raises for the common
        network/auth failures, so the UI can render a clean status.
        """

        last_error: Optional[str] = None

        async with httpx.AsyncClient(
            auth=self._auth,
            verify=self._verify,
            timeout=self._timeout,
            follow_redirects=True,
        ) as client:
            for host in self.cluster.hosts:
                try:
                    root = await self._get_json(client, host, "/")
                except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
                    last_error = f"{host}: {exc}"
                    continue  # try the next host
                except httpx.HTTPError as exc:
                    last_error = f"{host}: {exc}"
                    continue

                # Authentication / authorization failures are definitive: the
                # host is reachable, so don't fall through to other hosts.
                if root.status_code in (401, 403):
                    return self._auth_error(host, root.status_code)

                if root.status_code >= 400:
                    last_error = (
                        f"{host}: unexpected HTTP {root.status_code}"
                    )
                    continue

                version, major, distribution, es_cluster_name = (
                    self._parse_root(root)
                )

                # Best-effort health check; failure here doesn't mean the
                # connection failed, so we degrade gracefully.
                health_status = await self._safe_health(client, host)

                supported = major in SUPPORTED_MAJOR_VERSIONS
                message = self._connected_message(major, supported)

                return ProbeResult(
                    cluster_id=self.cluster.id,
                    cluster_display_name=self.cluster.name,
                    state=ConnectionState.CONNECTED,
                    reachable_host=host,
                    es_version=version,
                    es_major_version=major,
                    distribution=distribution,
                    es_cluster_name=es_cluster_name,
                    health_status=health_status,
                    supported=supported,
                    message=message,
                )

        # Every host failed to connect.
        return ProbeResult(
            cluster_id=self.cluster.id,
            cluster_display_name=self.cluster.name,
            state=ConnectionState.UNREACHABLE,
            message=(
                "Could not reach any configured host. "
                f"Last error: {last_error}"
                if last_error
                else "Could not reach any configured host."
            ),
        )

    async def test_connection(self) -> bool:
        """Convenience boolean wrapper around :meth:`probe`."""
        result = await self.probe()
        return result.is_connected

    async def get_health(self) -> Optional[str]:
        """Return the cluster health status (green/yellow/red) or ``None``.

        This validates the ``_cluster/health`` endpoint specifically. Detailed
        health analysis is intentionally out of scope for now.
        """

        async with httpx.AsyncClient(
            auth=self._auth,
            verify=self._verify,
            timeout=self._timeout,
            follow_redirects=True,
        ) as client:
            for host in self.cluster.hosts:
                status = await self._safe_health(client, host)
                if status is not None:
                    return status
        return None

    # -- parsing / messaging helpers ----------------------------------------

    @staticmethod
    def _parse_root(
        response: httpx.Response,
    ) -> Tuple[Optional[str], Optional[int], Optional[str], Optional[str]]:
        """Extract version info from the ``GET /`` payload.

        The root endpoint shape is stable across 6.x/7.x/8.x::

            {
              "name": "...",
              "cluster_name": "...",
              "version": {"number": "8.13.4", "build_flavor": "default", ...}
            }
        """

        try:
            data: Dict[str, Any] = response.json()
        except ValueError:
            return None, None, None, None

        version_block = data.get("version") or {}
        version_str = version_block.get("number")
        # 'build_flavor' exists on 6.x/7.x; 8.x uses 'default' implicitly.
        distribution = (
            version_block.get("build_flavor")
            or version_block.get("distribution")
        )
        cluster_name = data.get("cluster_name")

        major: Optional[int] = None
        if isinstance(version_str, str) and version_str:
            head = version_str.split(".", 1)[0]
            if head.isdigit():
                major = int(head)

        return version_str, major, distribution, cluster_name

    async def _safe_health(
        self, client: httpx.AsyncClient, host: str
    ) -> Optional[str]:
        """Return ``status`` from _cluster/health, or ``None`` on any issue."""
        try:
            resp = await self._get_json(client, host, "/_cluster/health")
        except httpx.HTTPError:
            return None
        if resp.status_code != 200:
            return None
        try:
            return resp.json().get("status")
        except ValueError:
            return None

    def _auth_error(self, host: str, status_code: int) -> ProbeResult:
        return ProbeResult(
            cluster_id=self.cluster.id,
            cluster_display_name=self.cluster.name,
            state=ConnectionState.AUTH_ERROR,
            reachable_host=host,
            message=(
                f"Authentication failed (HTTP {status_code}). "
                "Check the credentials in your configuration."
            ),
        )

    @staticmethod
    def _connected_message(major: Optional[int], supported: bool) -> str:
        if major is None:
            return "Connected, but the version could not be determined."
        if supported:
            return f"Connected to a supported Elasticsearch {major}.x cluster."
        return (
            f"Connected to Elasticsearch {major}.x. This major version is "
            "outside the officially supported range (6.x–8.x); some features "
            "may not work."
        )


async def probe_cluster(cluster: ClusterConfig) -> ProbeResult:
    """Module-level convenience: build a client and probe ``cluster``."""
    return await ElasticsearchClient(cluster).probe()
