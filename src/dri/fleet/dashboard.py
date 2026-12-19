"""Mount the DRI read API on a dedicated central process with request-local hosts."""

from contextvars import ContextVar
import hashlib
import os
import re
import secrets
from types import SimpleNamespace

from fastapi import Depends, HTTPException, Request

from ..api import routes
from ..config import DRIConfig
from ..core.engine import PolicyEngine
from ..core.forecaster import MetricsForecaster
from ..core.recommender import ResourceRecommender

selected = ContextVar("selected_host")


class Service:
    """Forward lookups to one host without switching shared state during a request."""

    def __init__(self, name):
        self.name = name

    def __getattr__(self, name):
        return getattr(getattr(selected.get(), self.name), name)


def install(app, fleet):
    if os.getenv("DRI_USERS_FILE"):
        from ..api.access import Access
        accounts = Access()
        accounts.install(app)
        authenticate = accounts.authorize
    else:
        digest = os.environ["DRI_FLEET_VIEW_SHA256"]
        if not re.fullmatch("[a-f0-9]{64}", digest):
            raise ValueError("Expected a SHA-256 viewer digest")

        async def authenticate(request: Request):
            key = request.headers.get("x-api-key", "")
            if not key or not secrets.compare_digest(hashlib.sha256(key.encode()).hexdigest(), digest):
                raise HTTPException(401, "Dashboard key required")

        @app.get("/api/v1/session")
        async def session():
            return {"enabled": False}

    async def viewer(request: Request):
        if request.url.scheme != "https":
            raise HTTPException(403, "HTTPS required")
        await authenticate(request)
        if request.method != "GET":
            raise HTTPException(403, "The fleet dashboard is read only")

    @app.get("/api/v1/fleet/hosts", dependencies=[Depends(viewer)])
    async def hosts():
        return [{"id": name, "online": bool(fleet.hosts.get(name) and fleet.hosts[name].online())}
                for name, keys in sorted(fleet.registry().items()) if keys]

    async def scope(request: Request):
        await viewer(request)
        host = await fleet.host(request.query_params.get("host", ""))
        if not hasattr(host, "recommender"):
            host.recommender = ResourceRecommender(host.storage)
            host.forecaster = MetricsForecaster(host.storage)
            host.policy_engine = PolicyEngine(DRIConfig())
        host.agent = SimpleNamespace(
            metrics_processed=host.aggregator.metrics_processed, actions_executed=0,
            alerts_generated=0, healthy=host.online, docker_client=None,
            config=host.policy_engine.config, log_collector=None,
        )
        token = selected.set(host)
        try:
            yield
        finally:
            selected.reset(token)

    @app.get("/api/v1/health", dependencies=[Depends(scope)])
    async def health():
        host = selected.get()
        result = await routes.health_check()
        result.status = "healthy" if host.online() else "offline"
        return result

    @app.get("/api/v1/actions/audit", dependencies=[Depends(scope)])
    async def audit():
        # Remote restart results are in the host action history.
        return []

    # This application runs separately from the single-host agent.
    routes.set_dependencies(Service("storage"), Service("aggregator"), Service("policy_engine"),
                            Service("agent"), Service("recommender"), Service("forecaster"),
                            log_an=Service("log_analyzer"))
    app.include_router(routes.router, dependencies=[Depends(scope)])
