"""The session lifecycle, and the transitions it refuses."""

from __future__ import annotations

import datetime as _dt

import pytest

from mainframe_gateway.models.errors import ConflictError, NotFoundError, QuotaError
from mainframe_gateway.models.sessions import (
    EXECUTABLE_STATES,
    LEGAL_TRANSITIONS,
    TERMINAL_STATES,
    SessionState,
    is_legal_transition,
)
from mainframe_gateway.sessions.registry import (
    InMemorySessionStore,
    SessionRecord,
    SessionRegistry,
    new_session_id,
)


def make_record(**overrides: object) -> SessionRecord:
    now = _dt.datetime.now(_dt.UTC)
    defaults: dict[str, object] = {
        "session_id": new_session_id(),
        "client_session_id": None,
        "tenant": "t1",
        "principal": "p1",
        "target_id": "lab",
        "environment": "lab",
        "policy_version": "v1",
        "permitted_actions": ("readScreen",),
        "state": SessionState.CREATED,
        "created_at": now,
        "expires_at": now + _dt.timedelta(hours=1),
        "idle_timeout_seconds": 600,
        "last_activity_at": now,
    }
    defaults.update(overrides)
    return SessionRecord(**defaults)  # type: ignore[arg-type]


def registry(**kwargs: int) -> tuple[SessionRegistry, InMemorySessionStore]:
    store = InMemorySessionStore()
    return (
        SessionRegistry(
            store,
            max_total=kwargs.get("max_total", 10),
            max_per_tenant=kwargs.get("max_per_tenant", 5),
            lease_seconds=kwargs.get("lease_seconds", 30),
        ),
        store,
    )


def test_every_state_has_a_transition_entry() -> None:
    assert set(LEGAL_TRANSITIONS) == set(SessionState)


def test_terminal_states_have_no_exits() -> None:
    """Closed, lost, failed and expired are final.

    A lost session must not be able to become ready again: there is nothing to
    become ready, because the host connection lived in a process that is gone.
    """
    for state in TERMINAL_STATES:
        assert LEGAL_TRANSITIONS[state] == frozenset()


def test_lost_is_not_reachable_from_closed() -> None:
    assert not is_legal_transition(SessionState.CLOSED, SessionState.LOST)
    assert not is_legal_transition(SessionState.CLOSED, SessionState.READY)


def test_reconciliation_is_reachable_from_executing_and_exits_only_forward() -> None:
    assert is_legal_transition(SessionState.EXECUTING, SessionState.RECONCILIATION_REQUIRED)
    exits = LEGAL_TRANSITIONS[SessionState.RECONCILIATION_REQUIRED]
    assert SessionState.READY in exits
    assert SessionState.CLOSING in exits


def test_reconciliation_is_executable_so_a_caller_can_get_out_of_it() -> None:
    """Reading is how a caller reconciles, so the state permits actions.

    The action policy, not the lifecycle, is what refuses the mutating ones.
    """
    assert SessionState.RECONCILIATION_REQUIRED in EXECUTABLE_STATES


def test_illegal_transition_is_refused_with_a_conflict() -> None:
    reg, store = registry()
    record = store.create(make_record())
    with pytest.raises(ConflictError):
        reg.transition(record.session_id, SessionState.READY)


def test_session_ids_are_opaque_and_unique() -> None:
    ids = {new_session_id() for _ in range(2000)}
    assert len(ids) == 2000
    for value in list(ids)[:20]:
        assert value.startswith("ses_")
        assert len(value) > 40


def test_quota_is_checked_before_anything_is_allocated() -> None:
    reg, store = registry(max_per_tenant=1)
    store.create(make_record(state=SessionState.READY))
    with pytest.raises(QuotaError):
        reg.reserve("t1", target_max_sessions=10, target_id="lab")


def test_finished_sessions_do_not_count_against_quota() -> None:
    reg, store = registry(max_per_tenant=1)
    store.create(make_record(state=SessionState.CLOSED))
    reg.reserve("t1", target_max_sessions=10, target_id="lab")


def test_per_target_quota_is_separate_from_per_tenant() -> None:
    reg, store = registry(max_per_tenant=5)
    for _ in range(2):
        store.create(make_record(state=SessionState.READY, target_id="lab"))
    with pytest.raises(QuotaError) as caught:
        reg.reserve("t1", target_max_sessions=2, target_id="lab")
    assert "target lab" in caught.value.message


def test_another_tenants_session_is_reported_as_not_found() -> None:
    """Not 403. Confirming the id exists is itself a cross-tenant leak."""
    reg, store = registry()
    record = store.create(make_record(tenant="t1", principal="p1"))
    with pytest.raises(NotFoundError):
        reg.require_for(record.session_id, tenant="t2", principal="p1")
    with pytest.raises(NotFoundError):
        reg.require_for(record.session_id, tenant="t1", principal="p2")
    assert reg.require_for(record.session_id, tenant="t1", principal="p1").session_id == (
        record.session_id
    )


def test_fencing_token_increases_and_old_owners_are_refused() -> None:
    reg, store = registry()
    record = store.create(make_record())
    first = reg.grant_ownership(record.session_id, "worker-a")
    second = reg.grant_ownership(record.session_id, "worker-b")
    assert second.fence_token > first.fence_token

    with pytest.raises(ConflictError):
        reg.renew_lease(record.session_id, "worker-a", first.fence_token)
    reg.renew_lease(record.session_id, "worker-b", second.fence_token)


def test_expired_lease_is_detected() -> None:
    reg, store = registry(lease_seconds=30)
    record = store.create(make_record(state=SessionState.READY))
    reg.grant_ownership(record.session_id, "worker-a")
    future = _dt.datetime.now(_dt.UTC) + _dt.timedelta(seconds=31)
    assert [r.session_id for r in reg.lease_expired(future)] == [record.session_id]


def test_absolute_lifetime_and_idle_timeout_both_expire() -> None:
    reg, store = registry()
    now = _dt.datetime.now(_dt.UTC)
    short_life = store.create(
        make_record(state=SessionState.READY, expires_at=now - _dt.timedelta(seconds=1))
    )
    idle = store.create(
        make_record(
            state=SessionState.READY,
            idle_timeout_seconds=10,
            last_activity_at=now - _dt.timedelta(seconds=11),
        )
    )
    expired = {r.session_id for r in reg.expired(now)}
    assert short_life.session_id in expired
    assert idle.session_id in expired


def test_client_session_id_lookup_is_scoped_to_a_tenant() -> None:
    """A caller-chosen correlation id must not cross tenants.

    Two tenants can both pick "nightly-batch", and one must not find the
    other's session by guessing a common string.
    """
    _reg, store = registry()
    mine = store.create(make_record(tenant="t1", client_session_id="nightly-batch"))
    store.create(make_record(tenant="t2", client_session_id="nightly-batch"))
    found = store.find_by_client_id("t1", "nightly-batch")
    assert found is not None
    assert found.session_id == mine.session_id
    assert store.find_by_client_id("t3", "nightly-batch") is None
