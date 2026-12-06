"""The action engine. Runs inside the worker, next to the terminal.

This is where the gateway's central honesty rule is implemented, so it is
worth stating plainly: the engine reports what it observed, and when it
observed nothing after transmitting, it says so.

The screen version is maintained here because here is the only place that can
see an authoritative change. It increments when the buffer's fingerprint
changes or the keyboard lock changes -- both observable facts about the host's
behaviour -- and never because an API call happened. A caller that reads
version 4, acts with ``expectedScreenVersion=4`` and gets a conflict has
learned something true.
"""

from __future__ import annotations

import dataclasses
import time
from dataclasses import dataclass, field
from typing import Any

from mainframe_gateway.models.actions import (
    ActionType,
    ClearFieldParams,
    ConditionOperator,
    DisconnectParams,
    ExtractParams,
    FillFieldParams,
    GetFieldsParams,
    GetPropertiesParams,
    Occurrence,
    PressKeyParams,
    ReadScreenParams,
    ResetTerminalParams,
    SearchMode,
    SearchParams,
    SendTextParams,
    SetCursorParams,
    WaitForConditionParams,
    WaitForScreenChangeParams,
    WaitForTextParams,
    WaitForUnlockParams,
)
from mainframe_gateway.models.errors import ErrorCode, ValidationError
from mainframe_gateway.models.keys import is_submitting
from mainframe_gateway.models.screens import (
    ConnectionState,
    KeyboardState,
    ScreenSnapshot,
)
from mainframe_gateway.terminal.adapters.base import (
    AmbiguousTransmission,
    ConnectionLost,
    RawScreen,
    TerminalAdapter,
    WaitOutcome,
)
from mainframe_gateway.terminal.readiness import predicates as _readiness
from mainframe_gateway.terminal.screens import search as _search
from mainframe_gateway.terminal.screens.snapshot import (
    build_snapshot,
    fingerprint,
    redact_hidden_fields,
)


class AmbiguousOutcome(Exception):
    """Raised when something was transmitted and the result was not observed."""

    def __init__(self, message: str, *, transmitted: bool = True) -> None:
        super().__init__(message)
        self.message = message
        self.transmitted = transmitted


@dataclass(slots=True)
class ActionOutcome:
    """What the engine saw. Three facts, not one."""

    code: ErrorCode | None
    transport_connected: bool
    terminal_ready: bool
    application_verified: bool | None
    transmitted: bool
    duration_ms: int
    data: dict[str, Any] = field(default_factory=dict)
    screen: ScreenSnapshot | None = None
    screen_version: int = 0
    message: str | None = None

    @property
    def succeeded(self) -> bool:
        return self.code is None


class ActionEngine:
    """Executes one session's actions, serially, against one adapter."""

    def __init__(self, adapter: TerminalAdapter, *, poll_interval_ms: int = 50) -> None:
        self._adapter = adapter
        self._poll_interval_ms = max(poll_interval_ms, 10)
        self._screen_version = 0
        self._last_fingerprint: str | None = None
        self._last_keyboard: KeyboardState = KeyboardState.UNKNOWN
        self._pending_ambiguity: str | None = None

    # ------------------------------------------------------------ screen state

    @property
    def screen_version(self) -> int:
        return self._screen_version

    @property
    def pending_ambiguity(self) -> str | None:
        """Set once an AID was transmitted and its result was never observed."""
        return self._pending_ambiguity

    def observe(self, *, include_fields: bool = False) -> RawScreen:
        """Read the screen, redact it, and advance the version if the host changed it.

        The two version triggers are the whole rule, and both are host
        behaviour: the character buffer is different, or the keyboard lock
        moved. Reading twice with nothing happening in between leaves the
        version alone, which is what makes it usable as an
        optimistic-concurrency token.

        **Redaction happens here, once.** Everything downstream -- search,
        extraction, readiness predicates, the public snapshot, the fingerprint
        and the screen version -- works from the buffer this returns, so there
        is no code path that can return the contents of a non-display field by
        forgetting to redact. The unredacted buffer exists only inside this
        method. Redacting with a fixed-width character also means every
        coordinate still means what it meant.
        """
        screen = _redact(self._adapter.read_screen(include_fields=include_fields))
        digest = fingerprint(screen)
        changed = digest != self._last_fingerprint or screen.keyboard is not self._last_keyboard
        if changed:
            self._screen_version += 1
            self._last_fingerprint = digest
            self._last_keyboard = screen.keyboard
        return screen

    def prime(self) -> RawScreen:
        """First observation of a new session: version becomes 1."""
        return self.observe(include_fields=True)

    # --------------------------------------------------------------- execution

    def execute(
        self,
        params: Any,
        *,
        timeout_ms: int,
        include_screen: bool = False,
        include_rendering: bool = False,
    ) -> ActionOutcome:
        """Execute one validated action and report what was observed."""
        started = time.monotonic()
        deadline = _readiness.Deadline.after_ms(timeout_ms)
        transmitted = False

        try:
            data, application_verified, transmitted = self._dispatch(params, deadline)
        except AmbiguousTransmission as exc:
            self._pending_ambiguity = str(exc)
            return self._outcome(
                ErrorCode.UNKNOWN_OUTCOME,
                started,
                transmitted=True,
                message=str(exc),
                include_screen=False,
            )
        except AmbiguousOutcome as exc:
            self._pending_ambiguity = exc.message
            return self._outcome(
                ErrorCode.UNKNOWN_OUTCOME,
                started,
                transmitted=exc.transmitted,
                message=exc.message,
                include_screen=False,
            )
        except ConnectionLost as exc:
            return self._outcome(
                ErrorCode.HOST_DISCONNECTED,
                started,
                transmitted=transmitted,
                message=str(exc),
                include_screen=False,
            )
        except ValidationError:
            raise
        except TimeoutError as exc:
            # A wait that knows why it gave up says so: KEYLOCK_TIMEOUT and
            # SCREEN_TIMEOUT are different problems with different fixes, and
            # collapsing both into ACTION_TIMEOUT loses the distinction the
            # caller needs.
            return self._outcome(
                getattr(exc, "code", ErrorCode.ACTION_TIMEOUT),
                started,
                transmitted=transmitted,
                message=str(exc),
                include_screen=False,
            )

        outcome = self._outcome(
            None,
            started,
            transmitted=transmitted,
            include_screen=include_screen,
            include_rendering=include_rendering,
        )
        outcome.data = data
        outcome.application_verified = application_verified
        return outcome

    def _outcome(
        self,
        code: ErrorCode | None,
        started: float,
        *,
        transmitted: bool,
        message: str | None = None,
        include_screen: bool = False,
        include_rendering: bool = False,
    ) -> ActionOutcome:
        status = self._adapter.get_connection_state()
        keyboard = KeyboardState.UNKNOWN
        snapshot: ScreenSnapshot | None = None
        if status.state is ConnectionState.CONNECTED:
            try:
                screen = self.observe()
                keyboard = screen.keyboard
                if include_screen:
                    snapshot = build_snapshot(
                        screen,
                        screen_version=self._screen_version,
                        include_rendering=include_rendering,
                    )
            except ConnectionLost:
                status = self._adapter.get_connection_state()

        return ActionOutcome(
            code=code,
            transport_connected=status.state is ConnectionState.CONNECTED,
            terminal_ready=keyboard is KeyboardState.UNLOCKED,
            application_verified=None,
            transmitted=transmitted,
            duration_ms=int((time.monotonic() - started) * 1000),
            screen=snapshot,
            screen_version=self._screen_version,
            message=message,
        )

    # ---------------------------------------------------------------- dispatch

    def _dispatch(
        self, params: Any, deadline: _readiness.Deadline
    ) -> tuple[dict[str, Any], bool | None, bool]:
        """Run one action. Returns (data, application_verified, transmitted)."""
        match params:
            case ReadScreenParams():
                screen = self.observe(include_fields=params.include_fields)
                snapshot = build_snapshot(
                    screen,
                    screen_version=self._screen_version,
                    include_fields=params.include_fields,
                    include_rendering=params.include_rendering,
                )
                return (
                    {"screen": snapshot.model_dump(by_alias=True, mode="json")},
                    None,
                    False,
                )

            case GetPropertiesParams():
                properties = self._adapter.get_terminal_properties()
                return (
                    {"properties": properties.model_dump(by_alias=True, mode="json")},
                    None,
                    False,
                )

            case GetFieldsParams():
                fields = self._adapter.read_fields(editable_only=params.editable_only)
                return (
                    {"fields": [f.model_dump(by_alias=True, mode="json") for f in fields]},
                    None,
                    False,
                )

            case SearchParams():
                screen = self.observe()
                hits = _search.search(
                    screen.buffer,
                    screen.geometry,
                    params.text,
                    mode=params.mode,
                    occurrence=params.occurrence,
                    region=params.region,
                    wildcard=params.wildcard,
                )
                return (
                    {
                        "found": bool(hits),
                        "hits": [{"row": h.row, "column": h.column, "text": h.text} for h in hits],
                    },
                    None,
                    False,
                )

            case ExtractParams():
                return {"text": self._extract(params)}, None, False

            case SendTextParams():
                self._adapter.send_text(params.text, insert=params.insert)
                # Nothing was transmitted: this edited the local buffer only.
                # Saying so is the difference between "typed" and "submitted".
                return {"transmitted": False}, None, False

            case SetCursorParams():
                self._adapter.set_cursor(params.row, params.column)
                return {}, None, False

            case FillFieldParams():
                return self._fill_field(params), None, False

            case ClearFieldParams():
                return self._clear_field(params), None, False

            case PressKeyParams():
                return self._press_key(params, deadline)

            case WaitForUnlockParams():
                result = self._adapter.wait_for_unlock(timeout_ms=deadline.remaining_ms)
                if result.outcome is WaitOutcome.TIMED_OUT:
                    raise _keylock_timeout(result.detail)
                if result.outcome is WaitOutcome.CONNECTION_LOST:
                    raise ConnectionLost(result.detail or "connection lost while waiting")
                self.observe()
                return {"predicatesSatisfied": ["keyboardUnlocked"]}, None, False

            case WaitForTextParams():
                satisfied = self._wait_for(
                    [
                        _readiness.build(
                            _text_predicate(params),
                            current_version=self._screen_version,
                        )
                    ],
                    deadline=deadline,
                    require_all=True,
                )
                # An application-level condition the caller supplied, evaluated
                # and held: the same claim waitForCondition makes with one
                # text predicate, which is what this is.
                return {"found": True, "predicatesSatisfied": satisfied}, True, False

            case WaitForScreenChangeParams():
                base = (
                    params.from_screen_version
                    if params.from_screen_version is not None
                    else self._screen_version
                )
                satisfied = self._wait_for(
                    [_readiness._ScreenChanged(from_version=base)],
                    deadline=deadline,
                    require_all=True,
                )
                # Deliberately None, unlike the two neighbours: "the host wrote
                # something" is an observation about the terminal, not an
                # assertion about the application's state that held. A caller
                # who wants the stronger claim says what it expects to see.
                return {"predicatesSatisfied": satisfied}, None, False

            case WaitForConditionParams():
                built = [
                    _readiness.build(p, current_version=self._screen_version)
                    for p in params.predicates
                ]
                satisfied = self._wait_for(
                    built,
                    deadline=deadline,
                    require_all=params.operator is ConditionOperator.ALL,
                )
                # An explicit application condition was evaluated and held.
                return {"predicatesSatisfied": satisfied}, True, False

            case DisconnectParams():
                self._adapter.disconnect()
                return {}, None, False

            case ResetTerminalParams():
                self._adapter.reset_terminal()
                self.observe()
                return {}, None, False

        raise ValidationError(
            ErrorCode.UNSUPPORTED_ACTION, f"no handler for {type(params).__name__}"
        )

    # ----------------------------------------------------------------- helpers

    def _press_key(
        self, params: PressKeyParams, deadline: _readiness.Deadline
    ) -> tuple[dict[str, Any], bool | None, bool]:
        """Press a key, and be careful about what happens next.

        Once ``press_key`` returns True the AID is on the wire. From that
        moment every failure is ambiguous: a lost connection, a deadline, a
        dead worker. None of them is evidence the host did not act, so none of
        them is reported as a failure, and the session is marked for
        reconciliation.
        """
        transmitted = self._adapter.press_key(params.key)
        if not transmitted:
            return {"transmitted": False, "key": params.key.value}, None, False

        if not is_submitting(params.key):  # pragma: no cover - mapping invariant
            return {"transmitted": True, "key": params.key.value}, None, True

        result = self._adapter.wait_for_unlock(timeout_ms=deadline.remaining_ms)
        if result.outcome is WaitOutcome.SATISFIED:
            self.observe()
            return (
                {"transmitted": True, "key": params.key.value},
                None,
                True,
            )

        # Transmitted, and the result was not observed. This is the whole
        # reason UNKNOWN_OUTCOME exists.
        detail = result.detail or "no host response observed"
        raise AmbiguousOutcome(
            f"{params.key.value} was transmitted to the host and no response was observed "
            f"({detail}); the host may have acted. This will not be retried automatically.",
            transmitted=True,
        )

    def _wait_for(
        self,
        built: list[_readiness.Predicate],
        *,
        deadline: _readiness.Deadline,
        require_all: bool,
    ) -> list[str]:
        """Poll predicates against fresh observations until the deadline."""
        while True:
            status = self._adapter.get_connection_state()
            screen: RawScreen | None = None
            if status.state is ConnectionState.CONNECTED:
                screen = self.observe(include_fields=True)
            observation = _readiness.Observation(
                screen=screen,
                connection=status.state,
                screen_version=self._screen_version,
            )
            ok, satisfied = _readiness.evaluate(built, observation, require_all=require_all)
            if ok:
                return satisfied
            if status.state in (ConnectionState.LOST, ConnectionState.DISCONNECTED):
                raise ConnectionLost("connection ended while waiting for a condition")
            if deadline.expired:
                wanted = ", ".join(p.name for p in built)
                raise _screen_timeout(
                    f"waited for [{wanted}] and only [{', '.join(satisfied) or 'none'}] held"
                )
            self._adapter.wait_for_data(
                timeout_ms=min(self._poll_interval_ms, max(deadline.remaining_ms, 1))
            )

    def _extract(self, params: ExtractParams) -> str:
        sources = [
            params.region is not None,
            params.to_end_of_line is not None,
            params.anchor is not None,
            params.field_at is not None,
        ]
        if sum(sources) != 1:
            raise ValidationError(
                ErrorCode.INVALID_REQUEST,
                "extract takes exactly one of region, toEndOfLine, anchor or fieldAt",
            )

        screen = self.observe(include_fields=params.field_at is not None)
        if params.region is not None:
            text = _search.extract_region(
                screen.buffer,
                screen.geometry,
                params.region.row,
                params.region.column,
                params.region.length,
            )
        elif params.to_end_of_line is not None:
            text = _search.extract_to_end_of_line(
                screen.buffer,
                screen.geometry,
                params.to_end_of_line.row,
                params.to_end_of_line.column,
            )
        elif params.anchor is not None:
            text, _row, _column = _search.extract_after_anchor(
                screen.buffer,
                screen.geometry,
                params.anchor,
                offset_columns=params.anchor_offset_columns,
                length=params.anchor_length,
            )
        else:
            assert params.field_at is not None  # noqa: S101 - checked above
            text = self._extract_field(screen, params.field_at.row, params.field_at.column)

        return text.rstrip() if params.trim else text

    def _extract_field(self, screen: RawScreen, row: int, column: int) -> str:
        for fld in screen.fields:
            if fld.row == row and fld.column == column:
                if fld.hidden:
                    raise ValidationError(
                        ErrorCode.FORBIDDEN,
                        f"field at row {row} column {column} is non-display; "
                        "its contents are never returned",
                    )
                return _search.extract_region(
                    screen.buffer, screen.geometry, row, column, max(fld.length, 1)
                )
        raise ValidationError(
            ErrorCode.FIELD_NOT_FOUND, f"no field starts at row {row} column {column}"
        )

    def _locate_field(
        self, row: int, column: int, *, expected_fingerprint: str | None = None
    ) -> Any:
        """Find the field the caller named, checking the screen first.

        The fingerprint is checked *before* the field is looked for, and the
        order matters. A screen that moved under the caller usually has no
        field at the old coordinates either, so checking existence first would
        report FIELD_NOT_FOUND -- which reads as "try another coordinate" when
        the truth is "you are looking at a screen that no longer exists".
        """
        screen = self.observe(include_fields=True)

        if expected_fingerprint is not None:
            # ``screen`` came from observe(), so this is a digest of the same
            # redacted bytes the caller was given. Comparing against the
            # unredacted buffer would make the check fail for every screen
            # with anything typed into a password field.
            actual = fingerprint(screen)
            if actual != expected_fingerprint:
                raise ValidationError(
                    ErrorCode.SCREEN_VERSION_CONFLICT,
                    "the screen changed since it was read; the field was not written to",
                )

        for fld in screen.fields:
            if fld.row == row and fld.column == column:
                return screen, fld
        raise ValidationError(
            ErrorCode.FIELD_NOT_FOUND, f"no field starts at row {row} column {column}"
        )

    def _fill_field(self, params: FillFieldParams) -> dict[str, Any]:
        """Write to one field, after checking it is the field the caller meant.

        Checked in order: the screen is the one the caller measured, the field
        exists, it is not protected, the value fits, and the value is one the
        field accepts. The fingerprint check is what stops a value going into
        a field on a screen that changed since the read.
        """
        _screen, fld = self._locate_field(
            params.row,
            params.column,
            expected_fingerprint=params.expected_field_fingerprint,
        )

        if fld.protected:
            raise ValidationError(
                ErrorCode.FIELD_PROTECTED,
                f"field at row {params.row} column {params.column} is protected",
            )
        if fld.length and len(params.value) > fld.length:
            raise ValidationError(
                ErrorCode.INVALID_REQUEST,
                f"value is {len(params.value)} characters; the field holds {fld.length}",
            )
        if fld.numeric and not all(c.isdigit() or c in "+-. " for c in params.value):
            raise ValidationError(
                ErrorCode.INVALID_REQUEST,
                f"field at row {params.row} column {params.column} is numeric",
            )

        self._adapter.set_cursor(params.row, params.column)
        if params.clear_first and fld.length:
            self._adapter.send_text(" " * fld.length)
            self._adapter.set_cursor(params.row, params.column)
        self._adapter.send_text(params.value)
        return {"transmitted": False, "written": len(params.value)}

    def _clear_field(self, params: ClearFieldParams) -> dict[str, Any]:
        _screen, fld = self._locate_field(params.row, params.column)
        if fld.protected:
            raise ValidationError(
                ErrorCode.FIELD_PROTECTED,
                f"field at row {params.row} column {params.column} is protected",
            )
        self._adapter.set_cursor(params.row, params.column)
        if fld.length:
            self._adapter.send_text(" " * fld.length)
            self._adapter.set_cursor(params.row, params.column)
        return {"transmitted": False}


def _redact(screen: RawScreen) -> RawScreen:
    """Return the same screen with every non-display field masked.

    Called at the single point where a raw read enters the engine. The
    replacement is fixed-width, so the geometry, every field extent and every
    coordinate are unchanged.
    """
    buffer, masked = redact_hidden_fields(screen)
    if not masked:
        return screen
    return dataclasses.replace(screen, buffer=buffer)


def _text_predicate(params: WaitForTextParams) -> Any:
    from mainframe_gateway.models.actions import WaitPredicate, WaitPredicateKind

    return WaitPredicate(
        kind=WaitPredicateKind.TEXT_PRESENT,
        text=params.text,
        mode=params.mode,
        region=params.region,
    )


class _TypedTimeout(TimeoutError):
    def __init__(self, code: ErrorCode, message: str) -> None:
        super().__init__(message)
        self.code = code


def _keylock_timeout(detail: str | None) -> TimeoutError:
    return _TypedTimeout(
        ErrorCode.KEYLOCK_TIMEOUT,
        detail or "keyboard did not unlock before the deadline",
    )


def _screen_timeout(detail: str) -> TimeoutError:
    return _TypedTimeout(ErrorCode.SCREEN_TIMEOUT, detail)


__all__ = [
    "ActionEngine",
    "ActionOutcome",
    "ActionType",
    "AmbiguousOutcome",
    "Occurrence",
    "SearchMode",
]
