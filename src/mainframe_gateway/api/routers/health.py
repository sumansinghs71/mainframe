"""Liveness and readiness.

They answer different questions, so they are different endpoints with
different dependencies. Liveness says this process is running and able to
serve; a mainframe being down is not a reason for an orchestrator to restart
it, so no host is contacted. Readiness reflects this process's configured
role and its own dependencies.
"""

from __future__ import annotations

from fastapi import APIRouter, Response, status

from mainframe_gateway import __version__
from mainframe_gateway.api.dependencies import ComponentsDep
from mainframe_gateway.config.settings import DeploymentMode
from mainframe_gateway.models.capabilities import HealthResponse

router = APIRouter(tags=["health"])


@router.get(
    "/health/live",
    response_model=HealthResponse,
    summary="Liveness",
    description=(
        "Whether this process is running. Deliberately independent of every mainframe: "
        "an "
        "unreachable host is not a reason to restart the gateway."
    ),
)
def live(parts: ComponentsDep) -> HealthResponse:
    settings = parts.settings
    return HealthResponse(
        status="ok",
        mode=settings.mode.value,
        role=settings.role,
        checks={"process": "ok"},
        version=__version__,
    )


@router.get(
    "/health/ready",
    response_model=HealthResponse,
    summary="Readiness",
    description=(
        "Whether this process can accept work in its configured role. Reports the "
        "checks it "
        "ran, including the non-durable in-memory registry of standalone mode."
    ),
)
def ready(parts: ComponentsDep, response: Response) -> HealthResponse:
    settings = parts.settings
    checks: dict[str, str] = {}

    if settings.serves_api:
        if parts.verifier.configured:
            checks["identity"] = "oidc configured"
        elif parts.dev_tokens.enabled:
            checks["identity"] = "development tokens (not for production)"
        else:
            checks["identity"] = "none configured: no token can be verified"
        checks["destinationPolicy"] = (
            f"{parts.targets.target_count} approved target(s), "
            f"policy version {parts.targets.version}"
        )

    if settings.runs_workers:
        checks["workers"] = f"{parts.supervisor.count} running"

    if settings.mode is DeploymentMode.STANDALONE:
        checks["sessionStore"] = "in-memory, not durable: a restart loses every session"
    else:
        checks["sessionStore"] = "postgresql configured"

    degraded = checks.get("identity", "").startswith("none")
    if degraded:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE

    return HealthResponse(
        status="degraded" if degraded else "ok",
        mode=settings.mode.value,
        role=settings.role,
        checks=checks,
        version=__version__,
    )
