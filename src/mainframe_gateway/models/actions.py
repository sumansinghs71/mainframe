"""The action model: strictly typed terminal operations.

Two design points carry most of the safety of this file.

**Text and keys are different types.** ``sendText`` takes a string and
transmits nothing; ``pressKey`` takes a value from a closed enumeration and
may hand control to the host. There is no code path in which a string becomes
a keypress, so a caller cannot smuggle ``[Enter]`` into a text field and
commit a transaction. The optional mnemonic parser lives behind a
configuration flag, in one module, and is off by default.

**Outcome is not a boolean.** ``ExecutionResult`` reports transport, terminal
readiness and application verification as three separate facts, because
"the bytes left the socket" and "the business operation happened" are
different claims and only the first is ever observable from here.
"""

from __future__ import annotations

import datetime as _dt
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import Field

from mainframe_gateway.models.base import ApiModel
from mainframe_gateway.models.errors import ErrorCode
from mainframe_gateway.models.keys import TerminalKey
from mainframe_gateway.models.screens import (
    CursorPosition,
    ScreenSnapshot,
    TerminalProperties,
)


class ActionType(StrEnum):
    """Every action the gateway knows. Extensions register new values."""

    # read
    READ_SCREEN = "readScreen"
    GET_PROPERTIES = "getProperties"
    GET_FIELDS = "getFields"
    SEARCH = "search"
    EXTRACT = "extract"
    # terminal input
    SEND_TEXT = "sendText"
    PRESS_KEY = "pressKey"
    SET_CURSOR = "setCursor"
    FILL_FIELD = "fillField"
    CLEAR_FIELD = "clearField"
    # waiting
    WAIT_FOR_UNLOCK = "waitForUnlock"
    WAIT_FOR_TEXT = "waitForText"
    WAIT_FOR_SCREEN_CHANGE = "waitForScreenChange"
    WAIT_FOR_CONDITION = "waitForCondition"
    # administrative
    DISCONNECT = "disconnect"
    RESET_TERMINAL = "resetTerminal"


#: Actions that only observe. Safe to retry, and permitted in
#: RECONCILIATION_REQUIRED, because reading is how a caller reconciles.
READ_ONLY_ACTIONS: frozenset[ActionType] = frozenset(
    {
        ActionType.READ_SCREEN,
        ActionType.GET_PROPERTIES,
        ActionType.GET_FIELDS,
        ActionType.SEARCH,
        ActionType.EXTRACT,
        ActionType.WAIT_FOR_UNLOCK,
        ActionType.WAIT_FOR_TEXT,
        ActionType.WAIT_FOR_SCREEN_CHANGE,
        ActionType.WAIT_FOR_CONDITION,
    }
)

#: Actions that change the local terminal buffer but transmit nothing. A
#: failure here cannot have had a host-side effect.
LOCAL_MUTATING_ACTIONS: frozenset[ActionType] = frozenset(
    {
        ActionType.SEND_TEXT,
        ActionType.SET_CURSOR,
        ActionType.FILL_FIELD,
        ActionType.CLEAR_FIELD,
    }
)

#: Actions that may transmit to the host. Only these can produce
#: UNKNOWN_OUTCOME, and only these are forbidden after one.
HOST_MUTATING_ACTIONS: frozenset[ActionType] = frozenset(
    {
        ActionType.PRESS_KEY,
        ActionType.DISCONNECT,
        ActionType.RESET_TERMINAL,
    }
)


class ActionState(StrEnum):
    """Lifecycle of one submitted action."""

    RECEIVED = "RECEIVED"
    VALIDATED = "VALIDATED"
    REJECTED = "REJECTED"
    QUEUED = "QUEUED"
    EXECUTING = "EXECUTING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    TIMED_OUT = "TIMED_OUT"
    UNKNOWN_OUTCOME = "UNKNOWN_OUTCOME"


class Outcome(StrEnum):
    """What the gateway observed. ``UNKNOWN`` is a first-class answer."""

    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    TIMED_OUT = "TIMED_OUT"
    REJECTED = "REJECTED"
    UNKNOWN = "UNKNOWN"


class SearchMode(StrEnum):
    EXACT = "exact"
    CASE_INSENSITIVE = "caseInsensitive"
    WILDCARD = "wildcard"
    REGEX = "regex"


class Occurrence(StrEnum):
    FIRST = "first"
    LAST = "last"


class Region(ApiModel):
    """A one-based, single-row region of the screen."""

    row: int = Field(ge=1)
    column: int = Field(ge=1)
    length: int = Field(ge=1, le=682)


class SearchRegion(ApiModel):
    """A one-based rectangular region to constrain a search."""

    top_row: int = Field(ge=1)
    left_column: int = Field(ge=1)
    bottom_row: int = Field(ge=1)
    right_column: int = Field(ge=1)


# --------------------------------------------------------------------------
# Action parameter models. One per action: a discriminated union means an
# unknown parameter or a parameter belonging to a different action is a
# validation error, not something quietly ignored.
# --------------------------------------------------------------------------


class ReadScreenParams(ApiModel):
    action: Literal[ActionType.READ_SCREEN] = ActionType.READ_SCREEN
    include_fields: bool = False
    include_rendering: bool = False


class GetPropertiesParams(ApiModel):
    action: Literal[ActionType.GET_PROPERTIES] = ActionType.GET_PROPERTIES


class GetFieldsParams(ApiModel):
    action: Literal[ActionType.GET_FIELDS] = ActionType.GET_FIELDS
    editable_only: bool = False


class SearchParams(ApiModel):
    action: Literal[ActionType.SEARCH] = ActionType.SEARCH
    text: str = Field(min_length=1, max_length=256)
    mode: SearchMode = SearchMode.EXACT
    occurrence: Occurrence = Occurrence.FIRST
    region: SearchRegion | None = None
    wildcard: str = Field(default="?", min_length=1, max_length=1)


class ExtractParams(ApiModel):
    """Extraction by absolute region, to end of line, or relative to an anchor.

    Exactly one of ``region``, ``to_end_of_line`` or ``anchor`` selects the
    source. Mixing them is a validation error rather than a precedence rule
    nobody remembers.
    """

    action: Literal[ActionType.EXTRACT] = ActionType.EXTRACT
    region: Region | None = None
    to_end_of_line: CursorPosition | None = None
    anchor: str | None = Field(default=None, max_length=256)
    anchor_offset_columns: int = 0
    anchor_length: int | None = Field(default=None, ge=1, le=682)
    field_at: CursorPosition | None = None
    trim: bool = True


class SendTextParams(ApiModel):
    """Type literal characters at the cursor.

    ``text`` is data. No part of it is interpreted as a key, a mnemonic or a
    control sequence unless the mnemonic parser is explicitly enabled in
    configuration, and even then only through the separate ``mnemonics``
    field, never through ``text``.
    """

    action: Literal[ActionType.SEND_TEXT] = ActionType.SEND_TEXT
    text: str = Field(max_length=4096)
    insert: bool = False


class PressKeyParams(ApiModel):
    """Press one key from the allowlisted enumeration."""

    action: Literal[ActionType.PRESS_KEY] = ActionType.PRESS_KEY
    key: TerminalKey


class SetCursorParams(ApiModel):
    action: Literal[ActionType.SET_CURSOR] = ActionType.SET_CURSOR
    row: int = Field(ge=1)
    column: int = Field(ge=1)


class FillFieldParams(ApiModel):
    """Replace the contents of one input field.

    ``expected_field_fingerprint`` is how a caller says "the field I measured
    is the field you are about to write to". Without it, a screen that changed
    between the read and the write is written to anyway.
    """

    action: Literal[ActionType.FILL_FIELD] = ActionType.FILL_FIELD
    row: int = Field(ge=1)
    column: int = Field(ge=1)
    value: str = Field(max_length=4096)
    expected_field_fingerprint: str | None = None
    clear_first: bool = True


class ClearFieldParams(ApiModel):
    action: Literal[ActionType.CLEAR_FIELD] = ActionType.CLEAR_FIELD
    row: int = Field(ge=1)
    column: int = Field(ge=1)


class WaitForUnlockParams(ApiModel):
    action: Literal[ActionType.WAIT_FOR_UNLOCK] = ActionType.WAIT_FOR_UNLOCK


class WaitForTextParams(ApiModel):
    action: Literal[ActionType.WAIT_FOR_TEXT] = ActionType.WAIT_FOR_TEXT
    text: str = Field(min_length=1, max_length=256)
    mode: SearchMode = SearchMode.EXACT
    region: SearchRegion | None = None


class WaitForScreenChangeParams(ApiModel):
    action: Literal[ActionType.WAIT_FOR_SCREEN_CHANGE] = ActionType.WAIT_FOR_SCREEN_CHANGE
    from_screen_version: int | None = Field(
        default=None,
        description="Wait until the version exceeds this. Defaults to the version at submission.",
    )


class ConditionOperator(StrEnum):
    ALL = "all"
    ANY = "any"


class WaitPredicateKind(StrEnum):
    CONNECTED = "connected"
    KEYBOARD_UNLOCKED = "keyboardUnlocked"
    SCREEN_CHANGED = "screenChanged"
    TEXT_PRESENT = "textPresent"
    TEXT_ABSENT = "textAbsent"
    SCREEN_FINGERPRINT = "screenFingerprint"
    FIELD_AVAILABLE = "fieldAvailable"


class WaitPredicate(ApiModel):
    """One readiness predicate.

    Note what is absent: there is no "screen has been unchanged for N
    milliseconds" predicate. Stabilization by quiet period is the classic
    3270 automation bug -- a host that pauses mid-write looks settled -- so
    readiness here is always a positive assertion about an observable.
    """

    kind: WaitPredicateKind
    text: str | None = Field(default=None, max_length=256)
    mode: SearchMode = SearchMode.EXACT
    region: SearchRegion | None = None
    fingerprint: str | None = None
    row: int | None = Field(default=None, ge=1)
    column: int | None = Field(default=None, ge=1)
    from_screen_version: int | None = None


class WaitForConditionParams(ApiModel):
    action: Literal[ActionType.WAIT_FOR_CONDITION] = ActionType.WAIT_FOR_CONDITION
    operator: ConditionOperator = ConditionOperator.ALL
    predicates: list[WaitPredicate] = Field(min_length=1, max_length=8)


class DisconnectParams(ApiModel):
    action: Literal[ActionType.DISCONNECT] = ActionType.DISCONNECT


class ResetTerminalParams(ApiModel):
    action: Literal[ActionType.RESET_TERMINAL] = ActionType.RESET_TERMINAL


ActionParams = Annotated[
    ReadScreenParams
    | GetPropertiesParams
    | GetFieldsParams
    | SearchParams
    | ExtractParams
    | SendTextParams
    | PressKeyParams
    | SetCursorParams
    | FillFieldParams
    | ClearFieldParams
    | WaitForUnlockParams
    | WaitForTextParams
    | WaitForScreenChangeParams
    | WaitForConditionParams
    | DisconnectParams
    | ResetTerminalParams,
    Field(discriminator="action"),
]


class ActionRequest(ApiModel):
    """Request body for ``POST /v1/mainframe/sessions/{sessionId}/actions``.

    The action name lives in exactly one place -- ``params.action`` -- and is
    the discriminator for the parameter union. There is no second copy at the
    top level to disagree with it, and ``extra="forbid"`` means a caller that
    sends one is told so rather than having it ignored. ``ActionRequest.action``
    is a read-only convenience that reads through to ``params``.
    """

    params: ActionParams
    timeout_ms: int = Field(default=10_000, ge=100, le=300_000)
    include_screen: bool = False
    include_rendering: bool = False
    expected_screen_version: int | None = Field(
        default=None,
        ge=0,
        description="Reject with SCREEN_VERSION_CONFLICT if the screen has moved on. "
        "Required for sensitive actions by policy.",
    )
    idempotency_key: str | None = Field(default=None, max_length=128)

    @property
    def action(self) -> ActionType:
        return self.params.action


class ExecutionResult(ApiModel):
    """Three separate facts, never collapsed into one boolean.

    ``application_verified`` is ``None`` unless an application-level condition
    was actually evaluated. It is never inferred from a successful transmit.
    """

    outcome: Outcome
    transport_connected: bool
    terminal_ready: bool
    application_verified: bool | None = None
    error_code: ErrorCode | None = None
    message: str | None = None
    transmitted: bool = Field(
        default=False,
        description="True if an AID reached the socket. With outcome UNKNOWN this is "
        "the ambiguity.",
    )
    duration_ms: int = Field(ge=0)


class SearchHit(ApiModel):
    row: int = Field(ge=1)
    column: int = Field(ge=1)
    text: str


class ActionData(ApiModel):
    """Action-specific results. Every field is optional by construction."""

    text: str | None = None
    found: bool | None = None
    hits: list[SearchHit] | None = None
    fields: list[dict[str, object]] | None = None
    properties: TerminalProperties | None = None
    predicates_satisfied: list[str] | None = None


class ActionResponse(ApiModel):
    """Response body for an action.

    ``execution``, ``data`` and ``screen`` are separate top-level objects so a
    caller cannot read a value out of ``data`` without having passed the
    outcome in ``execution``.
    """

    action_id: str
    session_id: str
    action: ActionType
    state: ActionState
    execution: ExecutionResult
    data: ActionData | None = None
    screen: ScreenSnapshot | None = None
    screen_version: int = Field(ge=0)
    submitted_at: _dt.datetime
    completed_at: _dt.datetime | None = None
    idempotent_replay: bool = Field(
        default=False,
        description="True when this response was replayed from a previous identical request.",
    )
