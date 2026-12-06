"""Session lifecycle model and the session request/response bodies.

The lifecycle is deliberately explicit about two things the industry tends to
conflate:

* ``LOST`` is not ``FAILED`` and not ``CLOSED``. A lost session had a live host
  connection that is now gone; its metadata record may survive a gateway
  restart, but the host connection never does. There is no transparent
  reconnection, because a 3270 application's state lives on the host side of a
  connection that no longer exists.
* ``RECONCILIATION_REQUIRED`` exists because an ambiguous submission is a real
  state, not an error to be swallowed. A session in it still holds its
  connection but refuses further sensitive actions until a caller has
  established what the host actually did.
"""

from __future__ import annotations

import datetime as _dt
from enum import StrEnum

from pydantic import Field, field_validator, model_validator

from mainframe_gateway.models.base import ApiModel
from mainframe_gateway.models.screens import ScreenSnapshot, TerminalProperties


class SessionState(StrEnum):
    """Persistent lifecycle state of a session.

    Worker-local execution detail (which action is mid-flight) is *not* in
    here: making every transient wait a database write is how a state store
    becomes the bottleneck. ``EXECUTING`` and ``WAITING`` are recorded, but
    only on transition, and only in the owning worker's in-memory view in
    Mode A.
    """

    CREATED = "CREATED"
    CONNECTING = "CONNECTING"
    CONNECTED = "CONNECTED"
    READY = "READY"
    EXECUTING = "EXECUTING"
    WAITING = "WAITING"
    RECONCILIATION_REQUIRED = "RECONCILIATION_REQUIRED"
    CLOSING = "CLOSING"
    CLOSED = "CLOSED"
    LOST = "LOST"
    FAILED = "FAILED"
    EXPIRED = "EXPIRED"


#: States in which the session is finished and will never execute again.
TERMINAL_STATES: frozenset[SessionState] = frozenset(
    {
        SessionState.CLOSED,
        SessionState.LOST,
        SessionState.FAILED,
        SessionState.EXPIRED,
    }
)

#: States in which an action may be accepted. ``RECONCILIATION_REQUIRED`` is
#: here because read-only and reconciliation actions are exactly what a caller
#: needs in order to get out of it; the action policy, not the lifecycle,
#: refuses the mutating ones.
EXECUTABLE_STATES: frozenset[SessionState] = frozenset(
    {
        SessionState.READY,
        SessionState.EXECUTING,
        SessionState.WAITING,
        SessionState.RECONCILIATION_REQUIRED,
    }
)

#: The legal transitions. Anything absent is a bug, and the registry refuses
#: it rather than recording an impossible history.
LEGAL_TRANSITIONS: dict[SessionState, frozenset[SessionState]] = {
    SessionState.CREATED: frozenset(
        {SessionState.CONNECTING, SessionState.FAILED, SessionState.CLOSED}
    ),
    SessionState.CONNECTING: frozenset(
        {
            SessionState.CONNECTED,
            SessionState.FAILED,
            SessionState.LOST,
            SessionState.CLOSING,
            SessionState.EXPIRED,
        }
    ),
    SessionState.CONNECTED: frozenset(
        {
            SessionState.READY,
            SessionState.LOST,
            SessionState.FAILED,
            SessionState.CLOSING,
            SessionState.EXPIRED,
        }
    ),
    SessionState.READY: frozenset(
        {
            SessionState.EXECUTING,
            SessionState.WAITING,
            SessionState.RECONCILIATION_REQUIRED,
            SessionState.CLOSING,
            SessionState.LOST,
            SessionState.EXPIRED,
            SessionState.FAILED,
        }
    ),
    SessionState.EXECUTING: frozenset(
        {
            SessionState.READY,
            SessionState.WAITING,
            SessionState.RECONCILIATION_REQUIRED,
            SessionState.LOST,
            SessionState.FAILED,
            SessionState.CLOSING,
            SessionState.EXPIRED,
        }
    ),
    SessionState.WAITING: frozenset(
        {
            SessionState.READY,
            SessionState.EXECUTING,
            SessionState.RECONCILIATION_REQUIRED,
            SessionState.LOST,
            SessionState.FAILED,
            SessionState.CLOSING,
            SessionState.EXPIRED,
        }
    ),
    SessionState.RECONCILIATION_REQUIRED: frozenset(
        {
            SessionState.READY,
            SessionState.EXECUTING,
            SessionState.CLOSING,
            SessionState.LOST,
            SessionState.EXPIRED,
            SessionState.FAILED,
        }
    ),
    SessionState.CLOSING: frozenset({SessionState.CLOSED, SessionState.LOST, SessionState.FAILED}),
    SessionState.CLOSED: frozenset(),
    SessionState.LOST: frozenset(),
    SessionState.FAILED: frozenset(),
    SessionState.EXPIRED: frozenset(),
}


def is_legal_transition(current: SessionState, target: SessionState) -> bool:
    """Whether ``current -> target`` is a documented transition."""
    return target in LEGAL_TRANSITIONS[current]


class TlsMode(StrEnum):
    """How a destination must be reached.

    There is no "opportunistic" or "try TLS then fall back" value, because
    falling back from TLS to plaintext on a failure is how a mainframe session
    ends up in clear text on somebody's network.
    """

    REQUIRED = "required"
    REQUIRED_NO_VERIFY = "required-no-verify"
    PLAINTEXT = "plaintext"


class TerminalSpec(ApiModel):
    """Terminal characteristics requested by the caller."""

    device_type: str = Field(
        default="IBM-3278-2-E",
        description="Requested device type. The negotiated type is reported separately.",
    )
    code_page: str | None = Field(
        default=None,
        description="EBCDIC code page, e.g. cp037 or cp1047. Defaults to configuration.",
    )
    lu_name: str | None = Field(default=None, max_length=17)

    @field_validator("device_type")
    @classmethod
    def _plausible_device_type(cls, value: str) -> str:
        if not value or len(value) > 32 or not all(c.isalnum() or c in "-" for c in value):
            raise ValueError("device type must be alphanumeric with hyphens, 1-32 characters")
        return value.upper()


class SessionOptions(ApiModel):
    """Per-session bounds. Every one is clamped to a configured maximum."""

    connect_timeout_ms: int = Field(default=15_000, ge=100, le=120_000)
    idle_timeout_seconds: int = Field(default=600, ge=10, le=43_200)
    capture_initial_screen: bool = Field(
        default=True,
        description="Capture the first screen during creation. Requires the screen:read scope.",
    )


class RawTargetDescriptor(ApiModel):
    """A caller-supplied destination.

    Accepted only for integrations explicitly authorized for it, and disabled
    by default in production. Knowing a hostname is not authorization: even
    when this is enabled the descriptor is still matched against destination
    policy, and the policy is enforced against the resolved address.
    """

    host: str = Field(min_length=1, max_length=253)
    port: int = Field(ge=1, le=65_535)
    tls: TlsMode
    device_type: str | None = None


class CreateSessionRequest(ApiModel):
    """Request body for ``POST /v1/mainframe/sessions``."""

    target_id: str | None = Field(
        default=None, description="An approved destination identifier. The normal path."
    )
    target: RawTargetDescriptor | None = Field(
        default=None, description="Raw descriptor. Disabled by default in production."
    )
    client_session_id: str | None = Field(
        default=None,
        max_length=128,
        description="Caller correlation id. NOT the session id, and not authoritative.",
    )
    terminal: TerminalSpec = Field(default_factory=TerminalSpec)
    options: SessionOptions = Field(default_factory=SessionOptions)

    @model_validator(mode="after")
    def _exactly_one_destination(self) -> CreateSessionRequest:
        if (self.target_id is None) == (self.target is None):
            raise ValueError("provide exactly one of targetId or target")
        return self


class AuthenticationStatus(ApiModel):
    """Two separate facts that are routinely confused for one.

    ``gateway_authenticated`` says the caller proved its identity to *this*
    service. ``host_authenticated`` says a user is logged on to the *host
    application*. A connected socket is not a host login, and a gateway JWT is
    not a TSO password.
    """

    gateway_authenticated: bool
    gateway_principal: str
    gateway_tenant: str
    host_authenticated: bool = Field(
        default=False,
        description="False until a configured host-authentication provider reports a "
        "verified logon.",
    )
    host_authentication_method: str | None = None


class SessionResource(ApiModel):
    """Response body for session create, get and close."""

    session_id: str = Field(description="Opaque, server-generated. Not a credential.")
    client_session_id: str | None = None
    state: SessionState
    target_id: str
    environment: str = Field(
        description="Destination environment classification, e.g. lab or production."
    )
    authentication: AuthenticationStatus
    terminal: TerminalProperties | None = None
    screen_version: int = Field(default=0, ge=0)
    created_at: _dt.datetime
    expires_at: _dt.datetime
    idle_expires_at: _dt.datetime | None = None
    policy_version: str
    permitted_actions: list[str]
    screen: ScreenSnapshot | None = None
    reconciliation_reason: str | None = Field(
        default=None,
        description="Set when state is RECONCILIATION_REQUIRED: what was transmitted "
        "but not observed.",
    )
    failure_reason: str | None = Field(
        default=None,
        description=(
            "Why the session reached LOST or FAILED. Reported because the state alone "
            "is "
            "not actionable: a dead worker, an expired lease and a host that hung up "
            "all "
            "read as LOST, and they call for different responses."
        ),
    )
