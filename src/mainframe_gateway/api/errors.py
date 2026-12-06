"""One exception handler, so no failure reaches a caller untyped.

Every deliberate failure in this codebase raises a
:class:`~mainframe_gateway.models.errors.GatewayError`, which carries its own
code and status. That is what lets a single handler produce a correct typed
response instead of a chain of ``isinstance`` checks with a generic 500 at the
end -- and a generic 500 on an action that may have transmitted would lose the
one fact the caller needs.
"""

from __future__ import annotations

import logging
import uuid

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from mainframe_gateway.models.errors import ErrorCode, ErrorResponse, GatewayError

LOG = logging.getLogger(__name__)

CORRELATION_HEADER = "X-Correlation-Id"


def correlation_id(request: Request) -> str:
    existing = request.headers.get(CORRELATION_HEADER)
    if existing and len(existing) <= 128 and existing.isprintable():
        return existing
    return uuid.uuid4().hex


#: The error responses every authenticated route can produce. Shared rather
#: than repeated per router: a route that documents no 401 is a route whose
#: generated client does not know it needs a token.
ERROR_RESPONSES: dict[int | str, dict[str, object]] = {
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
    413: {"model": ErrorResponse, "description": "Payload too large"},
    429: {"model": ErrorResponse, "description": "Quota exceeded"},
    502: {"model": ErrorResponse, "description": "The host or the worker failed"},
    503: {
        "model": ErrorResponse,
        "description": "A required dependency is unavailable",
    },
    504: {"model": ErrorResponse, "description": "A deadline passed"},
}


def install(app: FastAPI) -> None:
    @app.exception_handler(GatewayError)
    async def _gateway_error(request: Request, exc: GatewayError) -> JSONResponse:
        body = exc.to_response()
        body.correlation_id = correlation_id(request)
        headers = {CORRELATION_HEADER: body.correlation_id}
        if exc.code is ErrorCode.UNAUTHENTICATED or exc.code is ErrorCode.TOKEN_INVALID:
            headers["WWW-Authenticate"] = 'Bearer realm="mainframe-gateway"'
        return JSONResponse(
            status_code=exc.http_status,
            content=body.model_dump(by_alias=True, exclude_none=True),
            headers=headers,
        )

    @app.exception_handler(RequestValidationError)
    async def _validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        # The detail is the schema's own report, which names fields and types
        # and nothing from the host. Returning it is what makes a strict
        # schema usable rather than merely strict.
        body = ErrorResponse(
            code=ErrorCode.INVALID_REQUEST,
            message="the request body does not match the API schema",
            detail="; ".join(
                f"{'.'.join(str(p) for p in err['loc'])}: {err['msg']}" for err in exc.errors()[:10]
            ),
            correlation_id=correlation_id(request),
        )
        return JSONResponse(
            status_code=400,
            content=body.model_dump(by_alias=True, exclude_none=True),
            headers={CORRELATION_HEADER: body.correlation_id or ""},
        )

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception) -> JSONResponse:
        cid = correlation_id(request)
        # Logged with the correlation id and without the request body: a body
        # may contain a value typed into a host field.
        LOG.exception("unhandled error correlation_id=%s path=%s", cid, request.url.path)
        body = ErrorResponse(
            code=ErrorCode.INTERNAL_ERROR,
            message="the gateway failed to process this request",
            correlation_id=cid,
        )
        return JSONResponse(
            status_code=500,
            content=body.model_dump(by_alias=True, exclude_none=True),
            headers={CORRELATION_HEADER: cid},
        )
