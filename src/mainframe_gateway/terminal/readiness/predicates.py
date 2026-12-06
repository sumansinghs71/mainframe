"""Readiness predicates, and the one that is deliberately missing.

There is no "the screen has not changed for N milliseconds" predicate here.
It is the standard way 3270 automation decides a screen has settled, and it is
wrong in both directions: a host that pauses between two writes looks settled
and is not, and a host that repaints a clock field never looks settled and is.

Every predicate below is a positive assertion about something observable: the
connection exists, the keyboard is unlocked, the version has moved past a
known point, text is present or absent, the screen's identity matches a
fingerprint the caller measured, or a specific field is available for input.
Combining them with bounded AND/OR against a monotonic deadline covers what a
quiet period was being used to approximate, and says what it is waiting for.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Protocol

from mainframe_gateway.models.actions import WaitPredicate, WaitPredicateKind
from mainframe_gateway.models.errors import ErrorCode, ValidationError
from mainframe_gateway.models.screens import ConnectionState, KeyboardState
from mainframe_gateway.terminal.adapters.base import RawScreen
from mainframe_gateway.terminal.screens import search as _search
from mainframe_gateway.terminal.screens.snapshot import fingerprint


@dataclass(frozen=True, slots=True)
class Observation:
    """Everything a predicate may look at. Nothing else is in scope."""

    screen: RawScreen | None
    connection: ConnectionState
    screen_version: int


class Predicate(Protocol):
    # A read-only property, not a settable attribute: the implementations are
    # frozen dataclasses, and a Protocol asking for a settable `name` is one
    # none of them satisfies.
    @property
    def name(self) -> str: ...

    def satisfied(self, observation: Observation) -> bool: ...


@dataclass(frozen=True, slots=True)
class _Connected:
    name: str = "connected"

    def satisfied(self, observation: Observation) -> bool:
        return observation.connection is ConnectionState.CONNECTED


@dataclass(frozen=True, slots=True)
class _KeyboardUnlocked:
    name: str = "keyboardUnlocked"

    def satisfied(self, observation: Observation) -> bool:
        return (
            observation.screen is not None and observation.screen.keyboard is KeyboardState.UNLOCKED
        )


@dataclass(frozen=True, slots=True)
class _ScreenChanged:
    from_version: int
    name: str = "screenChanged"

    def satisfied(self, observation: Observation) -> bool:
        return observation.screen_version > self.from_version


@dataclass(frozen=True, slots=True)
class _TextPresent:
    text: str
    mode: object
    region: object
    expect_present: bool
    name: str = "textPresent"

    def satisfied(self, observation: Observation) -> bool:
        if observation.screen is None:
            return False
        hits = _search.search(
            observation.screen.buffer,
            observation.screen.geometry,
            self.text,
            mode=self.mode,  # type: ignore[arg-type]
            region=self.region,  # type: ignore[arg-type]
        )
        return bool(hits) is self.expect_present


@dataclass(frozen=True, slots=True)
class _Fingerprint:
    expected: str
    name: str = "screenFingerprint"

    def satisfied(self, observation: Observation) -> bool:
        if observation.screen is None:
            return False
        return fingerprint(observation.screen) == self.expected


@dataclass(frozen=True, slots=True)
class _FieldAvailable:
    row: int
    column: int
    name: str = "fieldAvailable"

    def satisfied(self, observation: Observation) -> bool:
        screen = observation.screen
        if screen is None or not screen.fields:
            return False
        for fld in screen.fields:
            if fld.row == self.row and fld.column == self.column:
                return not fld.protected
        return False


def build(predicate: WaitPredicate, *, current_version: int) -> Predicate:
    """Turn a request predicate into an evaluable one, validating as we go."""
    kind = predicate.kind
    match kind:
        case WaitPredicateKind.CONNECTED:
            return _Connected()
        case WaitPredicateKind.KEYBOARD_UNLOCKED:
            return _KeyboardUnlocked()
        case WaitPredicateKind.SCREEN_CHANGED:
            base = (
                predicate.from_screen_version
                if predicate.from_screen_version is not None
                else current_version
            )
            return _ScreenChanged(from_version=base)
        case WaitPredicateKind.TEXT_PRESENT | WaitPredicateKind.TEXT_ABSENT:
            if not predicate.text:
                raise ValidationError(
                    ErrorCode.INVALID_REQUEST, f"{kind.value} predicate requires text"
                )
            return _TextPresent(
                text=predicate.text,
                mode=predicate.mode,
                region=predicate.region,
                expect_present=kind is WaitPredicateKind.TEXT_PRESENT,
            )
        case WaitPredicateKind.SCREEN_FINGERPRINT:
            if not predicate.fingerprint:
                raise ValidationError(
                    ErrorCode.INVALID_REQUEST,
                    "screenFingerprint predicate requires a fingerprint",
                )
            return _Fingerprint(expected=predicate.fingerprint)
        case WaitPredicateKind.FIELD_AVAILABLE:
            if predicate.row is None or predicate.column is None:
                raise ValidationError(
                    ErrorCode.INVALID_REQUEST,
                    "fieldAvailable predicate requires row and column",
                )
            return _FieldAvailable(row=predicate.row, column=predicate.column)
    raise ValidationError(ErrorCode.INVALID_REQUEST, f"unknown predicate {kind}")


@dataclass(slots=True)
class Deadline:
    """A monotonic deadline. Wall-clock arithmetic is not used anywhere."""

    expires_at: float

    @classmethod
    def after_ms(cls, timeout_ms: int) -> Deadline:
        return cls(expires_at=time.monotonic() + timeout_ms / 1000.0)

    @property
    def expired(self) -> bool:
        return time.monotonic() >= self.expires_at

    @property
    def remaining_ms(self) -> int:
        return max(0, int((self.expires_at - time.monotonic()) * 1000))


def evaluate(
    predicates: list[Predicate], observation: Observation, *, require_all: bool
) -> tuple[bool, list[str]]:
    """Evaluate a bounded set of predicates, reporting which were satisfied."""
    satisfied = [p.name for p in predicates if p.satisfied(observation)]
    if require_all:
        return len(satisfied) == len(predicates), satisfied
    return bool(satisfied), satisfied
