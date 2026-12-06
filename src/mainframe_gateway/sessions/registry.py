"""Session ownership records, and the state machine over them.

What is in a record is chosen by one question: what must survive a request,
and what must not be written on every poll? Lifecycle state, ownership,
tenancy, policy version and the deadlines survive. The screen version and
which action is mid-flight do not go through here on every tick -- making a
transient wait a write is how a session store becomes the slowest part of a
terminal gateway.

Two mechanisms matter more than the storage:

**Ownership leases.** A record names the worker that owns it and holds a lease
that the owner renews. An expired lease means the owner is presumed dead, and
a session whose owner is dead is ``LOST`` -- not reassigned. There is nothing
to reassign: the host connection lived in that process.

**Fencing tokens.** Each ownership grant carries a monotonically increasing
token. A command that arrives carrying an older token than the record holds is
refused, which is what makes a stale route harmless instead of a cross-session
write.

This is the Mode A implementation: in-memory, single process, and honest about
it. It is behind :class:`SessionStore` so Mode B can put the same records in
PostgreSQL without the layers above noticing.
"""

from __future__ import annotations

import datetime as _dt
import secrets
import threading
from dataclasses import dataclass, field, replace
from typing import Protocol

from mainframe_gateway.models.errors import (
    ConflictError,
    ErrorCode,
    NotFoundError,
    QuotaError,
)
from mainframe_gateway.models.sessions import (
    TERMINAL_STATES,
    SessionState,
    is_legal_transition,
)


def new_session_id() -> str:
    """An opaque, server-generated session id.

    256 bits of randomness, because the id is also what makes enumeration
    pointless. It is still not a credential: every request re-authorizes
    against the token's identity, and a correct id belonging to another tenant
    gets the same answer as an id that does not exist.
    """
    return f"ses_{secrets.token_urlsafe(32)}"


@dataclass(frozen=True, slots=True)
class SessionRecord:
    """The durable facts about one session."""

    session_id: str
    client_session_id: str | None
    tenant: str
    principal: str
    target_id: str
    environment: str
    policy_version: str
    permitted_actions: tuple[str, ...]
    state: SessionState
    created_at: _dt.datetime
    expires_at: _dt.datetime
    idle_timeout_seconds: int
    last_activity_at: _dt.datetime
    owner_id: str | None = None
    fence_token: int = 0
    lease_expires_at: _dt.datetime | None = None
    screen_version: int = 0
    reconciliation_reason: str | None = None
    failure_reason: str | None = None
    host_authenticated: bool = False
    host_authentication_method: str | None = None

    @property
    def idle_expires_at(self) -> _dt.datetime:
        return self.last_activity_at + _dt.timedelta(seconds=self.idle_timeout_seconds)

    @property
    def finished(self) -> bool:
        return self.state in TERMINAL_STATES

    def owned_by(self, owner_id: str, fence_token: int) -> bool:
        return self.owner_id == owner_id and self.fence_token == fence_token


class SessionStore(Protocol):
    """The storage boundary. Mode A and Mode B implement this."""

    def create(self, record: SessionRecord) -> SessionRecord: ...
    def get(self, session_id: str) -> SessionRecord | None: ...
    def update(self, record: SessionRecord) -> SessionRecord: ...
    def delete(self, session_id: str) -> None: ...
    def list_for_tenant(self, tenant: str) -> list[SessionRecord]: ...
    def all_records(self) -> list[SessionRecord]: ...


@dataclass(slots=True)
class _Quota:
    total: int
    per_tenant: int


class InMemorySessionStore:
    """Mode A storage. Not durable, and the health endpoint says so."""

    def __init__(self) -> None:
        self._records: dict[str, SessionRecord] = {}
        self._by_client: dict[tuple[str, str], str] = {}
        self._lock = threading.RLock()

    def create(self, record: SessionRecord) -> SessionRecord:
        with self._lock:
            if record.session_id in self._records:
                raise ConflictError(
                    ErrorCode.INVALID_REQUEST, "a session with that id already exists"
                )
            self._records[record.session_id] = record
            if record.client_session_id:
                self._by_client[(record.tenant, record.client_session_id)] = record.session_id
            return record

    def get(self, session_id: str) -> SessionRecord | None:
        with self._lock:
            return self._records.get(session_id)

    def find_by_client_id(self, tenant: str, client_session_id: str) -> SessionRecord | None:
        """Used by idempotent creation. The client id is scoped to a tenant.

        Scoping matters: a client correlation id is caller-chosen, so an
        unscoped lookup would let one tenant find another tenant's session by
        guessing a common string.
        """
        with self._lock:
            session_id = self._by_client.get((tenant, client_session_id))
            return self._records.get(session_id) if session_id else None

    def update(self, record: SessionRecord) -> SessionRecord:
        with self._lock:
            if record.session_id not in self._records:
                raise NotFoundError(ErrorCode.SESSION_NOT_FOUND, "session no longer exists")
            self._records[record.session_id] = record
            return record

    def delete(self, session_id: str) -> None:
        with self._lock:
            record = self._records.pop(session_id, None)
            if record and record.client_session_id:
                self._by_client.pop((record.tenant, record.client_session_id), None)

    def list_for_tenant(self, tenant: str) -> list[SessionRecord]:
        with self._lock:
            return [r for r in self._records.values() if r.tenant == tenant]

    def all_records(self) -> list[SessionRecord]:
        with self._lock:
            return list(self._records.values())

    def count_active(self) -> int:
        with self._lock:
            return sum(1 for r in self._records.values() if not r.finished)


class SessionRegistry:
    """Quotas, transitions, leases and expiry, over a store."""

    def __init__(
        self,
        store: InMemorySessionStore,
        *,
        max_total: int,
        max_per_tenant: int,
        lease_seconds: int,
    ) -> None:
        self._store = store
        self._quota = _Quota(total=max_total, per_tenant=max_per_tenant)
        self._lease_seconds = lease_seconds
        self._fence = 0
        self._lock = threading.RLock()

    @property
    def store(self) -> InMemorySessionStore:
        return self._store

    # ----------------------------------------------------------------- quotas

    def reserve(self, tenant: str, *, target_max_sessions: int, target_id: str) -> None:
        """Check every quota before anything is allocated.

        Reserved before the session id exists, so a refusal costs nothing and
        there is nothing to roll back.
        """
        with self._lock:
            if self._store.count_active() >= self._quota.total:
                raise QuotaError(
                    ErrorCode.QUOTA_EXCEEDED,
                    f"this gateway is at its limit of {self._quota.total} concurrent sessions",
                )
            tenant_sessions = [r for r in self._store.list_for_tenant(tenant) if not r.finished]
            if len(tenant_sessions) >= self._quota.per_tenant:
                raise QuotaError(
                    ErrorCode.QUOTA_EXCEEDED,
                    f"tenant {tenant} is at its limit of {self._quota.per_tenant} "
                    "concurrent sessions",
                )
            on_target = [r for r in tenant_sessions if r.target_id == target_id]
            if len(on_target) >= target_max_sessions:
                raise QuotaError(
                    ErrorCode.QUOTA_EXCEEDED,
                    f"target {target_id} allows {target_max_sessions} concurrent sessions "
                    "for this tenant",
                )

    # ------------------------------------------------------------- ownership

    def grant_ownership(self, session_id: str, owner_id: str) -> SessionRecord:
        """Assign an owner and a new fence token."""
        with self._lock:
            record = self.require(session_id)
            self._fence += 1
            now = _dt.datetime.now(_dt.UTC)
            updated = replace(
                record,
                owner_id=owner_id,
                fence_token=self._fence,
                lease_expires_at=now + _dt.timedelta(seconds=self._lease_seconds),
            )
            return self._store.update(updated)

    def renew_lease(self, session_id: str, owner_id: str, fence_token: int) -> SessionRecord:
        """Renew, but only for the current owner.

        A worker that was fenced out cannot keep its session alive by
        continuing to send heartbeats.
        """
        with self._lock:
            record = self.require(session_id)
            if not record.owned_by(owner_id, fence_token):
                raise ConflictError(
                    ErrorCode.WORKER_TERMINATED,
                    "this worker no longer owns the session; its lease was not renewed",
                )
            now = _dt.datetime.now(_dt.UTC)
            return self._store.update(
                replace(
                    record,
                    lease_expires_at=now + _dt.timedelta(seconds=self._lease_seconds),
                    last_activity_at=now,
                )
            )

    def check_owner(self, record: SessionRecord, owner_id: str, fence_token: int) -> None:
        if not record.owned_by(owner_id, fence_token):
            raise ConflictError(
                ErrorCode.WORKER_TERMINATED,
                f"session {record.session_id} is owned by another worker; this command "
                "was routed to a stale owner and will not be executed",
            )

    # ----------------------------------------------------------- transitions

    def transition(
        self,
        session_id: str,
        target: SessionState,
        *,
        reason: str | None = None,
        screen_version: int | None = None,
    ) -> SessionRecord:
        """Move a session's state, refusing transitions that are not documented."""
        with self._lock:
            record = self.require(session_id)
            if record.state is target:
                return record
            if not is_legal_transition(record.state, target):
                raise ConflictError(
                    ErrorCode.INVALID_REQUEST,
                    f"session {session_id} cannot move from {record.state.value} to "
                    f"{target.value}; that transition is not in the lifecycle",
                )
            fields: dict[str, object] = {
                "state": target,
                "last_activity_at": _dt.datetime.now(_dt.UTC),
            }
            if screen_version is not None:
                fields["screen_version"] = screen_version
            if target is SessionState.RECONCILIATION_REQUIRED:
                fields["reconciliation_reason"] = reason
            elif target in (SessionState.FAILED, SessionState.LOST):
                fields["failure_reason"] = reason
            return self._store.update(replace(record, **fields))  # type: ignore[arg-type]

    def touch(self, session_id: str, *, screen_version: int | None = None) -> SessionRecord:
        with self._lock:
            record = self.require(session_id)
            fields: dict[str, object] = {"last_activity_at": _dt.datetime.now(_dt.UTC)}
            if screen_version is not None:
                fields["screen_version"] = screen_version
            return self._store.update(replace(record, **fields))  # type: ignore[arg-type]

    # ------------------------------------------------------------- retrieval

    def require(self, session_id: str) -> SessionRecord:
        record = self._store.get(session_id)
        if record is None:
            raise NotFoundError(ErrorCode.SESSION_NOT_FOUND, f"no session {session_id}")
        return record

    def require_for(self, session_id: str, *, tenant: str, principal: str) -> SessionRecord:
        """Fetch a session for a caller, or claim it does not exist.

        A session belonging to another tenant produces ``SESSION_NOT_FOUND``,
        not ``FORBIDDEN``. "Forbidden" would confirm the id is real, which is
        a cross-tenant information leak even without the contents.
        """
        record = self._store.get(session_id)
        if record is None or record.tenant != tenant:
            raise NotFoundError(ErrorCode.SESSION_NOT_FOUND, f"no session {session_id}")
        if record.principal != principal:
            # Same tenant, different principal. Policy may allow this; by
            # default it does not, and the answer is still "not found".
            raise NotFoundError(ErrorCode.SESSION_NOT_FOUND, f"no session {session_id}")
        return record

    # ----------------------------------------------------------------- sweeps

    def expired(self, now: _dt.datetime | None = None) -> list[SessionRecord]:
        """Sessions past their absolute lifetime or idle deadline."""
        moment = now or _dt.datetime.now(_dt.UTC)
        out: list[SessionRecord] = []
        for record in self._store.all_records():
            if record.finished:
                continue
            if moment >= record.expires_at or moment >= record.idle_expires_at:
                out.append(record)
        return out

    def lease_expired(self, now: _dt.datetime | None = None) -> list[SessionRecord]:
        """Sessions whose owner has stopped renewing. Presumed lost."""
        moment = now or _dt.datetime.now(_dt.UTC)
        return [
            r
            for r in self._store.all_records()
            if not r.finished
            and r.lease_expires_at is not None
            and moment >= r.lease_expires_at
        ]

    def counts_by_state(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for record in self._store.all_records():
            counts[record.state.value] = counts.get(record.state.value, 0) + 1
        return counts
