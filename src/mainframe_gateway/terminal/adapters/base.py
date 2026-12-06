"""The terminal adapter boundary.

Nothing above this line touches the terminal library. The API layer, the
session manager and the action engine speak only the vocabulary in this
module, which is why a second adapter (a different library, or a different
protocol entirely) can be added without touching any of them.

The adapter is **synchronous and single-threaded by contract**. It runs inside
one worker process, owns one connection, and is never shared. That is not a
simplification: the TNZ ``Tnz`` object drives its own asyncio event loop with
``run_until_complete`` and raises ``TnzError("Already waiting")`` if two
callers wait on it at once, so a shared adapter would be a correctness bug
rather than a performance question.
"""

from __future__ import annotations

import datetime as _dt
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Protocol, runtime_checkable

from mainframe_gateway.models.keys import TerminalKey
from mainframe_gateway.models.screens import (
    ConnectionState,
    FieldAttributes,
    Geometry,
    KeyboardState,
    TerminalProperties,
)


class TlsRequirement(StrEnum):
    """How the adapter must treat transport security.

    There is no value meaning "try TLS, fall back to plaintext". The absence
    is deliberate: the adapter always passes an explicit choice to the
    library, because the library's own default is to assume port 992 and TLS
    when left unset, and in one path to disable certificate verification while
    doing so.
    """

    REQUIRED = "required"
    """TLS, with certificate **and hostname** verification, both enforced.

    Enforced means the adapter refuses the connection when the handshake did
    not actually verify both. The terminal library defaults to
    ``check_hostname = False`` whatever it is asked for, so "verifycert=True"
    alone buys certificate verification and nothing else -- any certificate
    a trusted CA ever signed, for any name, would be accepted. See
    ``docs/tn3270/TNZ_API.md``.
    """

    REQUIRED_NO_VERIFY = "required-no-verify"
    """TLS without verification. Refused outside a lab-classified target."""

    PLAINTEXT = "plaintext"
    """No TLS. Only for a lab-classified target on a controlled network."""


@dataclass(frozen=True, slots=True)
class ConnectionSpec:
    """Everything the adapter needs to open one terminal connection.

    This is produced by destination policy, never by a caller. ``address`` is
    the already-resolved, already-checked IP literal, and ``host`` is the name
    the policy approved; they are kept apart so the name used for TLS
    hostname verification and the address checked against the network policy
    cannot diverge.

    **Which of the two the socket connects to depends on ``tls``**, and the
    reason is worth stating because it looks like a weakening:

    * ``plaintext`` connects to ``address``. There is nothing else defending
      the destination, so the resolved-and-checked literal is used and a
      second DNS answer cannot redirect it.
    * ``required`` connects to ``host``. Hostname verification needs a name
      to verify, and the terminal library gives the same string to the socket
      and to the TLS handshake. Resolving again is the weaker-looking half of
      a strictly stronger control: an attacker who can move the DNS answer
      still has to present a certificate a trusted CA issued for this exact
      name, and the policy's address check has already run over every address
      the name resolved to. Plain IP pinning without hostname verification
      stops neither a CA-signed impostor nor a compromised intermediary.

    ``trust_store`` is a CA bundle to verify the host's certificate against,
    for the ordinary case of a mainframe behind an internal CA. ``None`` means
    the platform's own trust store.
    """

    host: str
    address: str
    port: int
    tls: TlsRequirement
    device_type: str
    code_page: str
    geometry: Geometry
    use_tn3270e: bool = True
    lu_name: str | None = None
    trust_store: str | None = None


@dataclass(slots=True)
class ConnectionStatus:
    """What the adapter can say about the transport, and nothing more."""

    state: ConnectionState
    secure: bool = False
    certificate_verified: bool = False
    hostname_verified: bool = False
    peer: tuple[str, str] | None = None
    lost_reason: str | None = None


@dataclass(slots=True)
class RawScreen:
    """The untrimmed buffer, exactly as read, plus the observables around it.

    ``buffer`` is always ``geometry.rows * geometry.columns`` characters. Rows
    are split from it on the way out; nothing inside the adapter works from
    trimmed text, because a trailing-space-sensitive extraction against
    trimmed rows is a silent off-by-many.
    """

    buffer: str
    geometry: Geometry
    cursor_address: int
    keyboard: KeyboardState
    connection: ConnectionState
    captured_at: _dt.datetime
    fields: list[FieldAttributes] = field(default_factory=list)
    rendering: list[tuple[int, int, int, int, int]] = field(default_factory=list)

    def __post_init__(self) -> None:
        expected = self.geometry.buffer_size
        if len(self.buffer) != expected:
            raise ValueError(
                f"screen buffer is {len(self.buffer)} characters but geometry "
                f"{self.geometry.rows}x{self.geometry.columns} needs exactly {expected}; "
                "a short buffer is never padded or substituted with blanks"
            )

    def rows(self, *, trim: bool = True) -> list[str]:
        cols = self.geometry.columns
        out = [self.buffer[i : i + cols] for i in range(0, len(self.buffer), cols)]
        return [row.rstrip() for row in out] if trim else out

    def at(self, row: int, column: int, length: int) -> str:
        """One-based region read from the untrimmed buffer."""
        self.geometry.validate_region(row, column, length)
        start = self.geometry.address(row, column)
        return self.buffer[start : start + length]


class WaitOutcome(StrEnum):
    """Why a bounded wait returned."""

    SATISFIED = "satisfied"
    TIMED_OUT = "timed_out"
    CONNECTION_LOST = "connection_lost"
    CANCELLED = "cancelled"


@dataclass(slots=True)
class WaitResult:
    outcome: WaitOutcome
    screen_changed: bool
    elapsed_ms: int
    detail: str | None = None

    @property
    def satisfied(self) -> bool:
        return self.outcome is WaitOutcome.SATISFIED


class TerminalAdapterError(Exception):
    """Base class for adapter failures. Mapped to typed API errors above."""


class ConnectionFailed(TerminalAdapterError):
    """The connection could not be established within its deadline."""


class DeviceTypeRejected(TerminalAdapterError):
    """The host refused the requested device type during negotiation."""


class GeometryUnsupported(TerminalAdapterError):
    """The negotiated geometry is not one this deployment will work with.

    Raised rather than accommodated. A buffer sized from an unvalidated
    negotiated geometry is how coordinate arithmetic walks off the end of an
    array.
    """


class ConnectionLost(TerminalAdapterError):
    """The host connection is gone. Not recoverable in place."""


class TlsFailure(TerminalAdapterError):
    """TLS did not deliver what the target requires.

    Separate from ``ConnectionFailed`` because the failure is not the
    transport. A caller that sees a connection error may reasonably retry; a
    caller that sees this one must not, and must never be offered a weaker
    mode instead. It is also the difference between "the mainframe is busy"
    and "something is presenting a certificate it should not have", which are
    not the same page of a runbook.
    """


class TlsHandshakeFailed(TlsFailure):
    """The handshake itself failed: a bad chain, or a name that did not match.

    The library performs the handshake inside an asyncio callback, so the
    ``ssl.SSLError`` never reaches the call site and arrives as the reason the
    session was lost. Recognised from the exception object in that triple,
    not from its text, and raised here rather than letting it be reported as
    a connection timeout -- which it was, until a real certificate was
    presented to a real handshake and the error code was read back.
    """


class TlsRequirementNotMet(TlsFailure):
    """TLS connected, but did not verify what the requirement demanded.

    Distinct from ``TlsHandshakeFailed``: the socket opened and the handshake
    completed. What is missing is a verification the caller was promised. With
    ``check_hostname`` set this should now be unreachable, and it stays as the
    check that notices if it ever is not.
    """


class KeyboardLocked(TerminalAdapterError):
    """The terminal will not accept input right now."""


class EncodingFailed(TerminalAdapterError):
    """Text could not be converted to the session code page.

    Raised, never worked around: silently dropping or substituting a character
    changes the data a caller believes it typed.
    """


class AmbiguousTransmission(TerminalAdapterError):
    """An AID left the socket and the result was not observed.

    The one failure mode a caller must handle differently from every other:
    the host may have acted. Carries ``transmitted=True`` so the layer above
    can refuse to retry.
    """

    transmitted = True


@runtime_checkable
class TerminalAdapter(Protocol):
    """The whole terminal surface available to the rest of the gateway."""

    # --- connection ---------------------------------------------------------
    def connect(self, spec: ConnectionSpec, *, timeout_ms: int) -> ConnectionStatus: ...

    def disconnect(self) -> None: ...

    def get_connection_state(self) -> ConnectionStatus: ...

    def get_terminal_properties(self) -> TerminalProperties: ...

    # --- reading ------------------------------------------------------------
    def read_screen(
        self, *, include_fields: bool = False, include_rendering: bool = False
    ) -> RawScreen: ...

    def read_fields(self, *, editable_only: bool = False) -> list[FieldAttributes]: ...

    # --- input --------------------------------------------------------------
    def send_text(self, text: str, *, insert: bool = False) -> None: ...

    def press_key(self, key: TerminalKey) -> bool:
        """Press one key. Returns True if an AID was transmitted to the host."""
        ...

    def set_cursor(self, row: int, column: int) -> None: ...

    # --- waiting ------------------------------------------------------------
    def wait_for_unlock(self, *, timeout_ms: int) -> WaitResult: ...

    def wait_for_data(self, *, timeout_ms: int) -> WaitResult:
        """Block until the host writes, the deadline passes, or the session is lost."""
        ...

    # --- administrative -----------------------------------------------------
    def reset_terminal(self) -> None: ...

    @property
    def supported_device_types(self) -> tuple[str, ...]:
        """Device types this adapter will *request*.

        What the host grants is a separate fact, reported by
        ``get_terminal_properties``.
        """
        ...
