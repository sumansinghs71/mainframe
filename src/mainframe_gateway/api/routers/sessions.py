"""Session endpoints."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Path, Query, Response, status

from mainframe_gateway.api.dependencies import ComponentsDep, PrincipalDep
from mainframe_gateway.models.actions import ActionRequest, ActionResponse
from mainframe_gateway.models.errors import ErrorResponse
from mainframe_gateway.models.screens import ScreenSnapshot
from mainframe_gateway.models.sessions import CreateSessionRequest, SessionResource

router = APIRouter(prefix="/v1/mainframe", tags=["sessions"])

SessionId = Annotated[
    str,
    Path(
        alias="sessionId",
        min_length=4,
        max_length=128,
        pattern=r"^[A-Za-z0-9_\-]+$",
        description="The opaque session id returned by create. Not an authorization credential.",
    ),
]

_ERRORS: dict[int | str, dict[str, object]] = {
    400: {"model": ErrorResponse, "description": "Request or coordinates invalid"},
    401: {"model": ErrorResponse, "description": "No usable bearer token"},
    403: {"model": ErrorResponse, "description": "Refused by policy"},
    404: {"model": ErrorResponse, "description": "No such session for this caller"},
    409: {
        "model": ErrorResponse,
        "description": (
            "Conflict: a stale screen version, a session needing reconciliation, or an "
            "action whose outcome is unknown"
        ),
    },
    429: {"model": ErrorResponse, "description": "Quota exceeded"},
    502: {"model": ErrorResponse, "description": "The host or the worker failed"},
    504: {"model": ErrorResponse, "description": "A deadline passed"},
}


@router.post(
    "/sessions",
    response_model=SessionResource,
    response_model_exclude_none=True,
    status_code=status.HTTP_201_CREATED,
    responses=_ERRORS,
    summary="Create a terminal session",
    description=(
        "Opens a TN3270/TN3270E session against an authorized destination. The response "
        "separates gatewayAuthenticated from hostAuthenticated: a connected socket is not "
        "an application logon. Pass clientSessionId to make creation idempotent; it is a "
        "correlation id and never the authoritative session id."
    ),
)
def create_session(
    body: CreateSessionRequest,
    parts: ComponentsDep,
    principal: PrincipalDep,
) -> SessionResource:
    return parts.manager.create(body, principal)


@router.get(
    "/sessions/{sessionId}",
    response_model=SessionResource,
    response_model_exclude_none=True,
    responses=_ERRORS,
    summary="Inspect a session",
    description=(
        "Reports the session's lifecycle state after checking it against reality. A record "
        "that survived a restart does not imply the host connection did: if the owning "
        "worker is gone the state is LOST."
    ),
)
def get_session(
    session_id: SessionId,
    parts: ComponentsDep,
    principal: PrincipalDep,
) -> SessionResource:
    return parts.manager.get(session_id, principal)


@router.delete(
    "/sessions/{sessionId}",
    response_model=SessionResource,
    response_model_exclude_none=True,
    responses=_ERRORS,
    summary="Close a session",
    description="Releases the worker and the host connection. Idempotent.",
)
def close_session(
    session_id: SessionId,
    parts: ComponentsDep,
    principal: PrincipalDep,
) -> SessionResource:
    return parts.manager.close(session_id, principal)


@router.post(
    "/sessions/{sessionId}/actions",
    response_model=ActionResponse,
    response_model_exclude_none=True,
    responses=_ERRORS,
    summary="Execute one terminal action",
    description=(
        "Executes a single typed action. execution.outcome reports what was observed and is "
        "not a boolean: UNKNOWN means something was transmitted and the result was not seen, "
        "in which case the host may have acted and the gateway will not retry. "
        "execution.applicationVerified is null unless an application condition was actually "
        "evaluated."
    ),
)
def execute_action(
    session_id: SessionId,
    body: ActionRequest,
    parts: ComponentsDep,
    principal: PrincipalDep,
    response: Response,
) -> ActionResponse:
    result = parts.manager.execute(session_id, body, principal)
    if result.idempotent_replay:
        response.headers["X-Idempotent-Replay"] = "true"
    return result


@router.get(
    "/sessions/{sessionId}/screen",
    response_model=ScreenSnapshot,
    response_model_exclude_none=True,
    responses=_ERRORS,
    summary="Read the current screen",
    description=(
        "Returns the full screen. Rows are right-trimmed for readability; coordinates still "
        "address the full negotiated width, and non-display fields are masked before the "
        "snapshot leaves the worker."
    ),
)
def read_screen(
    session_id: SessionId,
    parts: ComponentsDep,
    principal: PrincipalDep,
    include_fields: Annotated[bool, Query(alias="includeFields")] = False,
    include_rendering: Annotated[bool, Query(alias="includeRendering")] = False,
) -> ScreenSnapshot:
    return parts.manager.read_screen(
        session_id,
        principal,
        include_fields=include_fields,
        include_rendering=include_rendering,
    )
