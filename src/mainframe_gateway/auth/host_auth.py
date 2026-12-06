"""Host authentication: a separate identity from the gateway's.

The gateway knowing who a caller is tells a mainframe nothing. A TSO logon
screen wants a userid and a password; a CICS sign-on wants its own; neither
has ever heard of a JWT. Conflating the two is how a gateway ends up typing a
bearer token into a password field, so the two identities are separate types
in separate modules and the API reports them as separate booleans.

What is here is the extension point and the honest default. No credential
provider is implemented, because implementing one means choosing where
mainframe passwords live, and that is a decision for a deployment rather than
a library. The default provider reports ``NOT_CONFIGURED`` and the session's
``hostAuthenticated`` stays false, which is the truth.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol, runtime_checkable

from mainframe_gateway.auth.identity import Principal


class HostAuthOutcome(StrEnum):
    NOT_CONFIGURED = "NOT_CONFIGURED"
    """No provider is configured. The session has a connection and no logon."""

    AUTHENTICATED = "AUTHENTICATED"
    """A provider reports a verified application logon."""

    CHALLENGE_REQUIRED = "CHALLENGE_REQUIRED"
    """The host wants something interactive: MFA, a new password, a prompt."""

    FAILED = "FAILED"


@dataclass(frozen=True, slots=True)
class HostAuthResult:
    outcome: HostAuthOutcome
    method: str | None = None
    detail: str | None = None
    challenge: str | None = None

    @property
    def authenticated(self) -> bool:
        return self.outcome is HostAuthOutcome.AUTHENTICATED


@runtime_checkable
class HostAuthProvider(Protocol):
    """How a deployment supplies and verifies a mainframe logon.

    An implementation receives the verified gateway principal and the target
    id so it can look up a credential, and returns what it observed. It is
    never given the caller's bearer token: forwarding an incoming token into
    terminal fields is only acceptable for a trusted host integration that
    explicitly requires it, and that is a different provider, written
    deliberately, not an accident of a shared argument.
    """

    name: str

    def authenticate(self, *, principal: Principal, target_id: str) -> HostAuthResult: ...


class UnconfiguredHostAuth:
    """The default. Says so, rather than pretending."""

    name = "none"

    def authenticate(self, *, principal: Principal, target_id: str) -> HostAuthResult:
        del principal, target_id
        return HostAuthResult(
            outcome=HostAuthOutcome.NOT_CONFIGURED,
            detail=(
                "no host-authentication provider is configured; the session has a "
                "terminal "
                "connection and no application logon. Drive the host's own sign-on "
                "screens "
                "through actions, or configure a provider."
            ),
        )
