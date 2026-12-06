"""The FastAPI application.

OpenAPI 3.1 is the contract. ``tests/contract`` asserts the document the app
produces still matches the committed one, so a change to a model that would
break a client shows up as a failing test rather than as a surprise in a
generated SDK.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress

from fastapi import FastAPI, Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from mainframe_gateway import __version__
from mainframe_gateway.api import errors
from mainframe_gateway.api.dependencies import Components, build_components
from mainframe_gateway.api.routers import capabilities, dev, health, sessions
from mainframe_gateway.config.settings import Settings
from mainframe_gateway.observability.metrics import REGISTRY

LOG = logging.getLogger(__name__)

DESCRIPTION = """
A vendor-neutral TN3270/TN3270E gateway: authenticated, authorized terminal
automation over REST.

Three things about this API are unusual, and deliberate.

**A connected socket is not a logon.** `authentication.gatewayAuthenticated`
says the caller proved its identity to this gateway.
`authentication.hostAuthenticated` says a user is signed on to the host
application. They are separate fields because they are separate facts.

**An outcome is not a boolean.** `execution` reports `transportConnected`,
`terminalReady` and `applicationVerified` separately, and `outcome` may be
`UNKNOWN`: something was transmitted to the host and the result was not
observed. The host may have acted. The gateway will not retry it for you, and
neither should you without establishing what happened.

**Text and keys are different inputs.** `sendText` types characters and
transmits nothing. `pressKey` takes a value from a closed enumeration and may
commit a transaction. A literal `[Enter]` inside `sendText` is seven
characters typed into a field.

Coordinates are **one-based**, row then column, against the negotiated screen
geometry.
""".strip()


async def _sweep_forever(parts: Components) -> None:
    """Run the session sweep on a timer, for as long as the app is up.

    Expiry, lost-worker detection and the quota those sessions hold are not
    driven by request traffic: a session whose worker died is reclaimed here,
    whether or not anybody ever asks about it again. The sweep is
    idempotent, so a failure is logged and the next tick tries again rather
    than taking the task down.
    """
    interval = parts.settings.session_sweep_interval_seconds
    while True:
        await asyncio.sleep(interval)
        try:
            counts = await asyncio.to_thread(parts.manager.sweep)
        except asyncio.CancelledError:
            raise
        except Exception:
            LOG.exception("session sweep failed; retrying in %ds", interval)
            continue
        if counts.get("expired") or counts.get("lost"):
            LOG.info("session sweep expired=%d lost=%d", counts["expired"], counts["lost"])


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    parts: Components = app.state.components
    settings = parts.settings
    LOG.info(
        "gateway starting mode=%s environment=%s role=%s targets=%d sweep=%ds",
        settings.mode.value,
        settings.environment.value,
        settings.role,
        parts.targets.target_count,
        settings.session_sweep_interval_seconds,
    )
    sweeper = asyncio.create_task(_sweep_forever(parts), name="session-sweep")
    app.state.sweeper = sweeper
    try:
        yield
    finally:
        sweeper.cancel()
        with suppress(asyncio.CancelledError):
            await sweeper
        # Graceful shutdown: every worker is stopped and reaped. A worker left
        # behind holds a host connection nobody will ever close.
        LOG.info("gateway shutting down; stopping %d worker(s)", parts.supervisor.count)
        parts.shutdown()


def create_app(settings: Settings | None = None) -> FastAPI:
    parts = build_components(settings)

    app = FastAPI(
        title="Mainframe Terminal Automation Platform",
        version=__version__,
        description=DESCRIPTION,
        lifespan=lifespan,
        openapi_tags=[
            {
                "name": "sessions",
                "description": "Create, inspect, act on and close sessions.",
            },
            {"name": "capabilities", "description": "What this deployment supports."},
            {"name": "health", "description": "Liveness and readiness."},
            {"name": "development", "description": "Present only outside production."},
        ],
    )
    # FastAPI emits OpenAPI 3.1 for this version; asserted by the contract
    # tests rather than assumed, because the SDKs are generated from it.
    app.openapi_version = "3.1.0"
    app.state.components = parts

    errors.install(app)
    app.include_router(sessions.router)
    app.include_router(capabilities.router)
    app.include_router(health.router)
    if parts.dev_tokens.enabled:
        app.include_router(dev.router)

    if parts.settings.metrics_enabled:

        @app.get("/metrics", include_in_schema=False)
        def metrics_endpoint() -> Response:
            return Response(generate_latest(REGISTRY), media_type=CONTENT_TYPE_LATEST)

    return app
