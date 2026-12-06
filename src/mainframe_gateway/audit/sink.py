"""Audit records: who asked for what, what was decided, what happened.

Every record carries an actor, a tenant, an action id, a target reference, a
timestamp, the policy decision and the outcome. None carries screen contents,
a credential or a token -- the redaction is in the construction, not in a
filter someone has to remember to apply, because a filter that can be
forgotten is not a control.
"""

from __future__ import annotations

import datetime as _dt
import json
import sys
import threading
from dataclasses import asdict, dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Protocol, TextIO


class AuditEvent(StrEnum):
    SESSION_CREATED = "session.created"
    SESSION_CLOSED = "session.closed"
    SESSION_LOST = "session.lost"
    SESSION_EXPIRED = "session.expired"
    DESTINATION_AUTHORIZED = "destination.authorized"
    DESTINATION_DENIED = "destination.denied"
    ACTION_AUTHORIZED = "action.authorized"
    ACTION_DENIED = "action.denied"
    ACTION_EXECUTED = "action.executed"
    ACTION_UNKNOWN_OUTCOME = "action.unknown_outcome"
    APPROVAL_USED = "approval.used"
    POLICY_DENIAL = "policy.denial"
    ADMIN_CHANGE = "admin.change"


@dataclass(slots=True)
class AuditRecord:
    event: AuditEvent
    actor: str
    tenant: str
    outcome: str
    timestamp: str = field(default_factory=lambda: _dt.datetime.now(_dt.UTC).isoformat())
    session_id: str | None = None
    action_id: str | None = None
    action: str | None = None
    target_ref: str | None = None
    policy_version: str | None = None
    policy_decision: str | None = None
    error_code: str | None = None
    detail: str | None = None
    correlation_id: str | None = None

    def to_json(self) -> str:
        return json.dumps({k: v for k, v in asdict(self).items() if v is not None})


class AuditSink(Protocol):
    def emit(self, record: AuditRecord) -> None: ...


class StreamAuditSink:
    """Writes one JSON object per line, with a lock so lines stay whole."""

    def __init__(self, stream: TextIO | None = None) -> None:
        self._stream = stream or sys.stdout
        self._lock = threading.Lock()

    def emit(self, record: AuditRecord) -> None:
        line = record.to_json()
        with self._lock:
            self._stream.write(line + "\n")
            self._stream.flush()


class FileAuditSink(StreamAuditSink):
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        super().__init__(path.open("a", encoding="utf-8"))


class NullAuditSink:
    """Discards records. Refused in production by configuration validation."""

    def emit(self, record: AuditRecord) -> None:
        del record


def build_sink(kind: str, path: Path | None) -> AuditSink:
    match kind:
        case "file":
            if path is None:
                raise ValueError("audit_sink=file requires audit_file")
            return FileAuditSink(path)
        case "none":
            return NullAuditSink()
        case _:
            return StreamAuditSink()
