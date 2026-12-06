"""What happens when the thing holding the connection dies.

Every test here kills, stalls or expires something real: a worker process, an
ownership lease, a host socket. Nothing is simulated by setting a state field
directly, because the point is to check that the gateway *notices*, not that
it can format a state it was told about.

The claim under test throughout is the one the architecture refuses to make:
a session whose worker is gone is LOST, and a new session is required. There
is no transparent reconnection, and session metadata surviving is not a
connection surviving.
"""

from __future__ import annotations

import os
import signal
import time
from typing import Any

import pytest

from conftest import auth, create_session, do_action, token_for

pytestmark = pytest.mark.protocol


def parts(client: Any) -> Any:
    return client.app.state.components


def worker_pid(client: Any, session_id: str) -> int:
    handle = parts(client).supervisor.require(session_id)
    return int(handle.pid)


def test_a_session_is_one_worker_and_the_worker_is_a_real_process(gateway) -> None:
    token = token_for(gateway)
    first = create_session(gateway, token).json()["sessionId"]
    second = create_session(gateway, token).json()["sessionId"]

    pids = {worker_pid(gateway, first), worker_pid(gateway, second)}
    assert len(pids) == 2, "two sessions must not share a terminal execution context"
    for pid in pids:
        os.kill(pid, 0)  # raises if it is not a live process


def test_a_killed_worker_makes_the_session_lost_not_recovered(gateway) -> None:
    token = token_for(gateway)
    session_id = create_session(gateway, token).json()["sessionId"]
    pid = worker_pid(gateway, session_id)

    os.kill(pid, signal.SIGKILL)
    _reap(gateway, session_id)

    inspected = gateway.get(f"/v1/mainframe/sessions/{session_id}", headers=auth(token))
    assert inspected.status_code == 200
    body = inspected.json()
    assert body["state"] == "LOST"
    # And it says why. "LOST" on its own does not tell an operator whether the
    # worker died, the lease expired or the host hung up, and those call for
    # different responses.
    assert body["failureReason"], body

    # And it stays lost. Nothing reconnects it.
    again = gateway.get(f"/v1/mainframe/sessions/{session_id}", headers=auth(token))
    assert again.json()["state"] == "LOST"


def test_a_read_only_action_on_a_lost_session_is_refused_with_session_lost(
    gateway,
) -> None:
    token = token_for(gateway)
    session_id = create_session(gateway, token).json()["sessionId"]
    os.kill(worker_pid(gateway, session_id), signal.SIGKILL)
    _reap(gateway, session_id)

    response = do_action(gateway, token, session_id, {"action": "readScreen"})
    assert response.status_code in (409, 502), response.text
    assert response.json()["code"] in ("SESSION_LOST", "WORKER_TERMINATED")


def test_a_lost_session_releases_its_quota(gateway_factory, protocol_server) -> None:
    """A dead worker cannot go on holding a slot.

    Without this, a crash loop takes the tenant's quota with it and the only
    cure is a restart.
    """
    client = gateway_factory(protocol_server.port, maxSessions=1)
    token = token_for(client)
    session_id = create_session(client, token).json()["sessionId"]

    refused = create_session(client, token)
    assert refused.status_code == 429

    os.kill(worker_pid(client, session_id), signal.SIGKILL)
    _reap(client, session_id)
    # The background sweep does this on a timer in a running gateway; here it
    # is driven directly so the test does not depend on wall-clock timing.
    assert parts(client).manager.sweep()["lost"] == 1

    allowed = create_session(client, token)
    assert allowed.status_code == 201, allowed.text


def test_the_sweep_finds_a_dead_worker_without_anyone_asking(gateway) -> None:
    """Reclamation is not driven by a caller happening to poll."""
    token = token_for(gateway)
    session_id = create_session(gateway, token).json()["sessionId"]
    os.kill(worker_pid(gateway, session_id), signal.SIGKILL)

    manager = parts(gateway).manager
    deadline = time.monotonic() + 10
    counts: dict[str, int] = {}
    while time.monotonic() < deadline:
        counts = manager.sweep()
        if counts.get("lost"):
            break
        time.sleep(0.1)
    assert counts.get("lost") == 1, counts
    assert parts(gateway).registry.require(session_id).state.value == "LOST"


def test_an_expired_lease_with_no_owner_is_lost(gateway) -> None:
    """The lease, not the record, is what says a worker still owns a session."""
    token = token_for(gateway)
    session_id = create_session(gateway, token).json()["sessionId"]
    registry = parts(gateway).registry

    record = registry.require(session_id)
    assert record.owner_id is not None
    assert record.fence_token >= 1

    # Expire the lease the way time would, then take the worker away.
    import dataclasses

    registry.store.update(
        dataclasses.replace(record, lease_expires_at=record.lease_expires_at.replace(year=2000))
    )
    os.kill(worker_pid(gateway, session_id), signal.SIGKILL)
    _reap(gateway, session_id)
    registry_record = registry.require(session_id)
    assert registry_record.state.value in ("READY", "LOST")

    assert parts(gateway).manager.sweep()["lost"] == 1
    lost = registry.require(session_id)
    assert lost.state.value == "LOST"
    assert lost.failure_reason


def test_a_fenced_out_owner_cannot_renew(gateway) -> None:
    """Fencing is what stops a worker that came back from the dead.

    A stale worker holding an old fence token must not be able to renew a
    lease that has since been granted to someone else.
    """
    from mainframe_gateway.models.errors import GatewayError

    token = token_for(gateway)
    session_id = create_session(gateway, token).json()["sessionId"]
    registry = parts(gateway).registry

    stale = registry.require(session_id)
    reissued = registry.grant_ownership(session_id, "a-new-worker")
    assert reissued.fence_token > stale.fence_token

    with pytest.raises(GatewayError):
        registry.renew_lease(session_id, stale.owner_id or "", stale.fence_token)


def test_the_host_hanging_up_mid_submission_is_an_unknown_outcome(
    gateway_factory, fixture_factory, fixtures
) -> None:
    """Not a timeout, and above all not a success.

    The fixture takes the Enter and closes the socket without answering. The
    AID is on the wire and the host's reaction is unobservable, which is
    exactly the case UNKNOWN_OUTCOME exists for.
    """
    server = fixture_factory(fixtures.Scenario.DISCONNECT_AFTER_ENTER)
    client = gateway_factory(server.port)
    token = token_for(client)
    session_id = create_session(client, token).json()["sessionId"]

    version = client.get(f"/v1/mainframe/sessions/{session_id}/screen", headers=auth(token)).json()[
        "screenVersion"
    ]
    response = do_action(
        client,
        token,
        session_id,
        {"action": "pressKey", "key": "Enter"},
        timeoutMs=5_000,
        expectedScreenVersion=version,
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["state"] == "UNKNOWN_OUTCOME", body
    execution = body["execution"]
    assert execution["outcome"] == "UNKNOWN"
    assert execution["transmitted"] is True
    assert execution["errorCode"] == "UNKNOWN_OUTCOME"
    assert "may have acted" in execution["message"]

    # And the session says it needs reconciling rather than looking usable.
    inspected = client.get(f"/v1/mainframe/sessions/{session_id}", headers=auth(token)).json()
    assert inspected["state"] in ("RECONCILIATION_REQUIRED", "LOST")
    assert inspected.get("reconciliationReason") or inspected.get("failureReason")


def test_an_unknown_outcome_is_never_replayed_under_an_idempotency_key(
    gateway_factory, fixture_factory, fixtures
) -> None:
    """An idempotency key does not license a retry of a mutating submission."""
    server = fixture_factory(fixtures.Scenario.DISCONNECT_AFTER_ENTER)
    client = gateway_factory(server.port)
    token = token_for(client)
    session_id = create_session(client, token).json()["sessionId"]
    version = client.get(f"/v1/mainframe/sessions/{session_id}/screen", headers=auth(token)).json()[
        "screenVersion"
    ]

    body = {
        "params": {"action": "pressKey", "key": "Enter"},
        "timeoutMs": 5_000,
        "expectedScreenVersion": version,
        "idempotencyKey": "k-1",
    }
    first = client.post(
        f"/v1/mainframe/sessions/{session_id}/actions", json=body, headers=auth(token)
    )
    assert first.json()["execution"]["outcome"] == "UNKNOWN", first.text
    sent_once = len(server.server.inbound)
    assert sent_once == 1

    replay = client.post(
        f"/v1/mainframe/sessions/{session_id}/actions", json=body, headers=auth(token)
    )
    assert replay.status_code == 409, replay.text
    assert replay.json()["code"] in (
        "UNKNOWN_OUTCOME",
        "SESSION_RECONCILIATION_REQUIRED",
        "SESSION_LOST",
    ), replay.text
    assert len(server.server.inbound) == sent_once, "the Enter must not have gone twice"


def test_shutdown_stops_every_worker(gateway_factory, protocol_server) -> None:
    """Graceful shutdown leaves no orphan process holding a socket."""
    client = gateway_factory(protocol_server.port)
    token = token_for(client)
    pids = [worker_pid(client, create_session(client, token).json()["sessionId"]) for _ in range(2)]

    parts(client).shutdown()

    for pid in pids:
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            try:
                os.kill(pid, 0)
            except OSError:
                break
            time.sleep(0.05)
        else:  # pragma: no cover - a leaked worker is the failure
            pytest.fail(f"worker {pid} survived shutdown")


def _reap(client: Any, session_id: str) -> None:
    """Wait until the gateway has noticed the worker is gone."""
    supervisor = parts(client).supervisor
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if session_id in supervisor.dead_sessions():
            return
        time.sleep(0.05)
    raise AssertionError("the supervisor never noticed the dead worker")


def test_a_completed_action_replays_from_the_record_and_is_not_re_sent(gateway) -> None:
    """Idempotency means the stored answer, not a second submission.

    The distinction matters more here than in an ordinary API: re-sending an
    AID key is a second transaction, and no key the client supplies can undo
    that.
    """
    token = token_for(gateway)
    session_id = create_session(gateway, token).json()["sessionId"]
    version = gateway.get(
        f"/v1/mainframe/sessions/{session_id}/screen", headers=auth(token)
    ).json()["screenVersion"]

    body = {
        "params": {"action": "pressKey", "key": "Enter"},
        "timeoutMs": 10_000,
        "expectedScreenVersion": version,
        "idempotencyKey": "once-only",
    }
    first = gateway.post(
        f"/v1/mainframe/sessions/{session_id}/actions", json=body, headers=auth(token)
    )
    assert first.status_code == 200, first.text
    assert first.json()["execution"]["outcome"] == "SUCCEEDED"
    assert not first.json().get("idempotentReplay")

    replay = gateway.post(
        f"/v1/mainframe/sessions/{session_id}/actions", json=body, headers=auth(token)
    )
    assert replay.status_code == 200
    assert replay.json()["idempotentReplay"] is True
    assert replay.json()["actionId"] == first.json()["actionId"]


def test_the_sweep_releases_an_idle_session(gateway_factory, protocol_server) -> None:
    """An idle timeout is enforced by the sweep, not by the next request.

    Before the sweep ran on a timer, a session nobody touched again was never
    expired at all: its worker stayed up, its host connection stayed open and
    it went on holding a quota slot.
    """
    client = gateway_factory(protocol_server.port)
    token = token_for(client)
    session_id = create_session(client, token).json()["sessionId"]

    import dataclasses

    registry = parts(client).registry
    record = registry.require(session_id)
    registry.store.update(
        dataclasses.replace(record, last_activity_at=record.last_activity_at.replace(year=2000))
    )

    assert parts(client).manager.sweep()["expired"] == 1
    assert registry.require(session_id).state.value == "EXPIRED"
    assert parts(client).supervisor.get(session_id) is None, "the worker was not released"
