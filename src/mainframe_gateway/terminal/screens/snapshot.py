"""Turning a raw buffer into a snapshot a caller may see.

Two things happen here that are not formatting.

**Redaction.** A 3270 non-display field is a password field. Its contents are
in the buffer, and they must not leave the worker. They are replaced before
the snapshot is built, so there is no window in which an unredacted snapshot
exists in a serializable object that something might log.

**Fingerprinting.** The fingerprint is a digest of the *untrimmed* buffer plus
the geometry. Trimmed rows would make two different screens -- one with
trailing data beyond a trim point -- fingerprint the same. The fingerprint is
what lets a caller say "the screen I measured" and what an approval binds to.
"""

from __future__ import annotations

import hashlib

from mainframe_gateway.models.screens import (
    CellRendering,
    CursorPosition,
    ScreenSnapshot,
)
from mainframe_gateway.terminal.adapters.base import RawScreen

#: What a redacted cell becomes. A fixed-width replacement keeps every
#: coordinate downstream meaning what it meant.
REDACTION_CHARACTER = "*"


def fingerprint(screen: RawScreen) -> str:
    """Stable digest of a screen's content and shape."""
    digest = hashlib.sha256()
    digest.update(f"{screen.geometry.rows}x{screen.geometry.columns}:".encode())
    digest.update(screen.buffer.encode("utf-8", errors="replace"))
    return digest.hexdigest()[:32]


def redact_hidden_fields(screen: RawScreen) -> tuple[str, int]:
    """Mask every non-display field in the buffer.

    Returns the new buffer and how many regions were masked, so the count can
    be reported without reporting the contents.
    """
    if not screen.fields:
        return screen.buffer, 0

    buffer = list(screen.buffer)
    size = len(buffer)
    masked = 0
    for fld in screen.fields:
        if not fld.hidden or fld.length <= 0:
            continue
        start = screen.geometry.address(fld.row, fld.column)
        for offset in range(fld.length):
            index = (start + offset) % size
            if buffer[index] not in (" ", "\x00"):
                buffer[index] = REDACTION_CHARACTER
        masked += 1
    return "".join(buffer), masked


def build_snapshot(
    screen: RawScreen,
    *,
    screen_version: int,
    include_fields: bool = False,
    include_rendering: bool = False,
    include_fingerprint: bool = True,
    trim_rows: bool = True,
) -> ScreenSnapshot:
    """Build the public snapshot from a raw read."""
    buffer, masked = redact_hidden_fields(screen)
    redacted = RawScreen(
        buffer=buffer,
        geometry=screen.geometry,
        cursor_address=screen.cursor_address,
        keyboard=screen.keyboard,
        connection=screen.connection,
        captured_at=screen.captured_at,
        fields=screen.fields,
        rendering=screen.rendering,
    )
    cursor_row, cursor_column = screen.geometry.position(screen.cursor_address)

    rendering: list[CellRendering] | None = None
    if include_rendering and screen.rendering:
        rendering = [
            CellRendering(row=row, column=column, foreground=fg, background=bg, highlighting=eh)
            for row, column, fg, bg, eh in screen.rendering
        ]

    return ScreenSnapshot(
        screen_version=screen_version,
        connection_state=screen.connection,
        keyboard=screen.keyboard,
        geometry=screen.geometry,
        cursor=CursorPosition(row=cursor_row, column=cursor_column),
        rows=redacted.rows(trim=trim_rows),
        captured_at=screen.captured_at,
        fingerprint=fingerprint(redacted) if include_fingerprint else None,
        fields=list(screen.fields) if include_fields else None,
        rendering=rendering,
        redacted_regions=masked,
    )
