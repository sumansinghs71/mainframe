"""Screen snapshots, geometry and coordinates.

**Public coordinates are one-based**, row then column, which is what every
3270 tool and every mainframe operator uses. Internally the buffer is a flat
zero-based address space of ``rows * cols`` cells, and the conversion happens
in exactly one place so it cannot drift.

The buffer is fixed-width. ``rows`` in a snapshot may be returned
right-trimmed for readability, but ``extract`` and every coordinate operation
work against the untrimmed buffer. A row that looks 12 characters long still
has 80 columns of addressable space.
"""

from __future__ import annotations

import datetime as _dt
from enum import StrEnum

from pydantic import Field, model_validator

from mainframe_gateway.models.base import ApiModel, StrictApiModel
from mainframe_gateway.models.errors import ErrorCode, ValidationError


class ConnectionState(StrEnum):
    """Transport-level state of the terminal connection.

    This is *not* application login state. A terminal can be CONNECTED to a
    host that has shown nothing but a VTAM "unable to establish session"
    message, and a terminal can be CONNECTED with no user logged on at all.
    """

    DISCONNECTED = "DISCONNECTED"
    CONNECTING = "CONNECTING"
    CONNECTED = "CONNECTED"
    LOST = "LOST"


class KeyboardState(StrEnum):
    """Whether the terminal will accept input."""

    UNLOCKED = "UNLOCKED"
    LOCKED = "LOCKED"
    UNKNOWN = "UNKNOWN"


class Geometry(StrictApiModel):
    """Negotiated screen dimensions."""

    rows: int = Field(ge=1, le=204)
    columns: int = Field(ge=1, le=682)

    @property
    def buffer_size(self) -> int:
        return self.rows * self.columns

    def validate_position(self, row: int, column: int) -> None:
        """Raise if a one-based position is outside this geometry."""
        if not (1 <= row <= self.rows) or not (1 <= column <= self.columns):
            raise ValidationError(
                ErrorCode.INVALID_COORDINATES,
                f"position row={row} column={column} is outside the negotiated "
                f"{self.rows}x{self.columns} screen",
            )

    def validate_region(self, row: int, column: int, length: int) -> None:
        """Raise if a one-based region of ``length`` cells does not fit.

        A region is bounded to a single row deliberately: a caller that wants
        a rectangle asks for one row at a time, so a length typo cannot
        silently harvest the rest of the screen.
        """
        self.validate_position(row, column)
        if length < 1:
            raise ValidationError(
                ErrorCode.INVALID_COORDINATES, f"length must be positive, got {length}"
            )
        if column - 1 + length > self.columns:
            raise ValidationError(
                ErrorCode.INVALID_COORDINATES,
                f"region row={row} column={column} length={length} runs past column "
                f"{self.columns}; regions do not wrap to the next row",
            )

    def address(self, row: int, column: int) -> int:
        """Convert a one-based position to a zero-based buffer address."""
        self.validate_position(row, column)
        return (row - 1) * self.columns + (column - 1)

    def position(self, address: int) -> tuple[int, int]:
        """Convert a zero-based buffer address to a one-based position."""
        if not 0 <= address < self.buffer_size:
            raise ValidationError(
                ErrorCode.INVALID_COORDINATES,
                f"buffer address {address} is outside 0..{self.buffer_size - 1}",
            )
        return address // self.columns + 1, address % self.columns + 1


class CursorPosition(StrictApiModel):
    """One-based cursor position."""

    row: int = Field(ge=1)
    column: int = Field(ge=1)


class FieldAttributes(StrictApiModel):
    """A 3270 field as the terminal reports it, with one-based coordinates."""

    row: int = Field(ge=1)
    column: int = Field(ge=1)
    length: int = Field(ge=0, description="Addressable data length, excluding the attribute byte.")
    protected: bool
    numeric: bool
    intensified: bool
    hidden: bool = Field(
        description="Non-displayable: a password field. Its contents are never returned."
    )
    modified: bool
    detectable: bool
    attribute_byte: int = Field(ge=0, le=255)


class CellRendering(StrictApiModel):
    """Optional per-cell presentation data, requested explicitly."""

    row: int = Field(ge=1)
    column: int = Field(ge=1)
    foreground: int | None = None
    background: int | None = None
    highlighting: int | None = None


class ScreenSnapshot(StrictApiModel):
    """One observation of the terminal, at one instant.

    ``screen_version`` is the gateway's monotonic counter for this session. It
    increments only on an authoritative observable change -- host data arriving
    or the keyboard lock changing -- never because a caller made an API call.
    A caller holding version N can therefore pass ``expectedScreenVersion=N``
    and be certain it is acting on the screen it last read.
    """

    screen_version: int = Field(ge=0)
    connection_state: ConnectionState
    keyboard: KeyboardState
    geometry: Geometry
    cursor: CursorPosition
    rows: list[str] = Field(
        description="One entry per row, right-trimmed. Coordinates still address the full width."
    )
    captured_at: _dt.datetime
    fingerprint: str | None = Field(
        default=None,
        description="Stable digest of the untrimmed buffer. Equal fingerprints mean "
        "identical screens.",
    )
    fields: list[FieldAttributes] | None = None
    rendering: list[CellRendering] | None = None
    redacted_regions: int = Field(
        default=0,
        ge=0,
        description="Number of regions masked before the snapshot left the worker.",
    )

    @model_validator(mode="after")
    def _rows_match_geometry(self) -> ScreenSnapshot:
        if len(self.rows) != self.geometry.rows:
            raise ValueError(
                f"snapshot has {len(self.rows)} rows but geometry says {self.geometry.rows}"
            )
        for index, row in enumerate(self.rows, start=1):
            if len(row) > self.geometry.columns:
                raise ValueError(
                    f"row {index} is {len(row)} characters, wider than the "
                    f"{self.geometry.columns}-column screen"
                )
        return self


class TerminalProperties(ApiModel):
    """What the terminal actually negotiated, as opposed to what was asked for."""

    device_type: str
    requested_device_type: str
    tn3270e: bool = Field(
        # Pinned, not generated. The camelCase generator turns this name into
        # "tn3270E", which is not a name anybody would choose for a public
        # field and not one that can be changed later without breaking callers.
        alias="tn3270e",
        description="True when TN3270E was negotiated, not merely requested.",
    )
    geometry: Geometry
    alternate_geometry: Geometry
    code_page: str
    secure: bool
    certificate_verified: bool
    hostname_verified: bool
    lu_name: str | None = None
