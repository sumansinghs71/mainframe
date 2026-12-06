"""Typed error codes, and the single error body the API returns.

Every code here is a distinguishable outcome a caller may need to branch on.
In particular the timeout family is deliberately split: a caller must be able
to tell "the connection never came up" from "the host never unlocked the
keyboard" from "we transmitted an AID and do not know what happened".
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import Field

from mainframe_gateway.models.base import ApiModel


class ErrorCode(StrEnum):
    """Stable, documented error codes. Values are part of the public API."""

    # --- request validation -------------------------------------------------
    INVALID_REQUEST = "INVALID_REQUEST"
    INVALID_COORDINATES = "INVALID_COORDINATES"
    UNSUPPORTED_ACTION = "UNSUPPORTED_ACTION"
    UNSUPPORTED_KEY = "UNSUPPORTED_KEY"
    PAYLOAD_TOO_LARGE = "PAYLOAD_TOO_LARGE"

    # --- identity and authorization -----------------------------------------
    UNAUTHENTICATED = "UNAUTHENTICATED"
    TOKEN_INVALID = "TOKEN_INVALID"  # noqa: S105 - an error code, not a secret
    TOKEN_EXPIRED = "TOKEN_EXPIRED"  # noqa: S105 - an error code, not a secret
    INSUFFICIENT_SCOPE = "INSUFFICIENT_SCOPE"
    FORBIDDEN = "FORBIDDEN"
    TARGET_NOT_AUTHORIZED = "TARGET_NOT_AUTHORIZED"
    ACTION_NOT_AUTHORIZED = "ACTION_NOT_AUTHORIZED"
    APPROVAL_REQUIRED = "APPROVAL_REQUIRED"
    QUOTA_EXCEEDED = "QUOTA_EXCEEDED"

    # --- destination and network --------------------------------------------
    TARGET_UNKNOWN = "TARGET_UNKNOWN"
    TARGET_RESOLUTION_FAILED = "TARGET_RESOLUTION_FAILED"
    TARGET_ADDRESS_BLOCKED = "TARGET_ADDRESS_BLOCKED"
    TLS_REQUIRED = "TLS_REQUIRED"
    TLS_HANDSHAKE_FAILED = "TLS_HANDSHAKE_FAILED"

    # --- session ------------------------------------------------------------
    SESSION_NOT_FOUND = "SESSION_NOT_FOUND"
    SESSION_NOT_READY = "SESSION_NOT_READY"
    SESSION_LOST = "SESSION_LOST"
    SESSION_EXPIRED = "SESSION_EXPIRED"
    SESSION_CLOSED = "SESSION_CLOSED"
    SESSION_BUSY = "SESSION_BUSY"
    RECONCILIATION_REQUIRED = "RECONCILIATION_REQUIRED"
    SCREEN_VERSION_CONFLICT = "SCREEN_VERSION_CONFLICT"

    # --- terminal and host --------------------------------------------------
    CONNECT_TIMEOUT = "CONNECT_TIMEOUT"
    CONNECT_REFUSED = "CONNECT_REFUSED"
    NEGOTIATION_FAILED = "NEGOTIATION_FAILED"
    DEVICE_TYPE_REJECTED = "DEVICE_TYPE_REJECTED"
    GEOMETRY_UNSUPPORTED = "GEOMETRY_UNSUPPORTED"
    KEYLOCK_TIMEOUT = "KEYLOCK_TIMEOUT"
    SCREEN_TIMEOUT = "SCREEN_TIMEOUT"
    ACTION_TIMEOUT = "ACTION_TIMEOUT"
    ACTION_REJECTED = "ACTION_REJECTED"
    KEYBOARD_LOCKED = "KEYBOARD_LOCKED"
    FIELD_NOT_FOUND = "FIELD_NOT_FOUND"
    FIELD_PROTECTED = "FIELD_PROTECTED"
    TEXT_NOT_FOUND = "TEXT_NOT_FOUND"
    ENCODING_FAILED = "ENCODING_FAILED"
    HOST_DISCONNECTED = "HOST_DISCONNECTED"
    APPLICATION_CONDITION_FAILED = "APPLICATION_CONDITION_FAILED"

    # --- worker and infrastructure ------------------------------------------
    WORKER_TERMINATED = "WORKER_TERMINATED"
    WORKER_UNAVAILABLE = "WORKER_UNAVAILABLE"
    WORKER_PROTOCOL_ERROR = "WORKER_PROTOCOL_ERROR"
    OVERLOADED = "OVERLOADED"
    DEPENDENCY_UNAVAILABLE = "DEPENDENCY_UNAVAILABLE"
    NOT_IMPLEMENTED = "NOT_IMPLEMENTED"
    INTERNAL_ERROR = "INTERNAL_ERROR"

    # --- the one that matters most ------------------------------------------
    UNKNOWN_OUTCOME = "UNKNOWN_OUTCOME"
    """The request may or may not have reached the host application.

    Returned when an AID key was transmitted and the gateway could not observe
    the result. It is never safe to retry a mutating action after this, and the
    gateway will not do so on a caller's behalf.
    """


#: Codes that mean "the host may already have acted". A client must treat
#: these as neither success nor failure, and must not retry a mutating action.
AMBIGUOUS_CODES: frozenset[ErrorCode] = frozenset(
    {
        ErrorCode.UNKNOWN_OUTCOME,
        ErrorCode.ACTION_TIMEOUT,
        ErrorCode.WORKER_TERMINATED,
        ErrorCode.HOST_DISCONNECTED,
    }
)

#: Codes for which an identical retry is known to be safe: nothing was
#: transmitted to the host, or the operation only reads.
SAFE_TO_RETRY_CODES: frozenset[ErrorCode] = frozenset(
    {
        ErrorCode.SESSION_BUSY,
        ErrorCode.OVERLOADED,
        ErrorCode.DEPENDENCY_UNAVAILABLE,
    }
)


class ErrorResponse(ApiModel):
    """The single error body shape used by every endpoint."""

    code: ErrorCode
    message: str = Field(
        description="Human-readable, safe to log, never contains screen data or credentials."
    )
    detail: str | None = None
    session_id: str | None = None
    action_id: str | None = None
    correlation_id: str | None = None
    retry_safe: bool = Field(
        default=False,
        description="True only when an identical retry cannot cause a second host-side effect.",
    )
    ambiguous: bool = Field(
        default=False,
        description="True when the host may already have acted. Do not retry mutating actions.",
    )


class GatewayError(Exception):
    """Base for every error the gateway raises deliberately.

    Carrying the code on the exception is what lets one exception handler
    produce a correct, typed HTTP response without a chain of isinstance
    checks that could fall through to a generic 500.
    """

    http_status: int = 500

    def __init__(
        self,
        code: ErrorCode,
        message: str,
        *,
        http_status: int | None = None,
        detail: str | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.detail = detail
        if http_status is not None:
            self.http_status = http_status

    @property
    def ambiguous(self) -> bool:
        return self.code in AMBIGUOUS_CODES

    @property
    def retry_safe(self) -> bool:
        return self.code in SAFE_TO_RETRY_CODES

    def to_response(self) -> ErrorResponse:
        return ErrorResponse(
            code=self.code,
            message=self.message,
            detail=self.detail,
            retry_safe=self.retry_safe,
            ambiguous=self.ambiguous,
        )


class AuthenticationError(GatewayError):
    http_status = 401


class AuthorizationError(GatewayError):
    http_status = 403


class NotFoundError(GatewayError):
    http_status = 404


class ConflictError(GatewayError):
    http_status = 409


class ValidationError(GatewayError):
    http_status = 400


class QuotaError(GatewayError):
    http_status = 429


class TerminalError(GatewayError):
    http_status = 502


class AmbiguousOutcomeError(GatewayError):
    """The host may have acted. Deliberately not a 5xx retry hint."""

    http_status = 409

    def __init__(self, message: str, *, detail: str | None = None) -> None:
        super().__init__(ErrorCode.UNKNOWN_OUTCOME, message, detail=detail)
